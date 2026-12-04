# app/ontology/rdf_model_builder.py
"""
Builds an rdflib Graph from BIM domain DTOs, following the ontology mapping:

bim_datasets -> leco:BIMDataset, leco:Building
bim_storeys  -> leco:Storey
bim_spaces   -> leco:Space

BIMDataset instances are also typed leco:Dataset (its superclass), since
Fuseki runs without inference.

Building/Storey/Space instances are typed as both leco: and bot: classes
(leco:Building/Storey/Space are rdfs:subClassOf bot:Building/Storey/Space).

Buildings are not stored in Postgres: one Building is derived per BIM
dataset, labelled with the filename (extension stripped). Every storey of
the dataset is assigned to it, i.e. one building per IFC file is assumed.

Relations:
    BIMDataset leco:describesBuilding Building
    Building bot:hasStorey Storey           (spatial containment)
    Storey bot:hasSpace Space               (spatial containment)
    BIMDataset leco:containsSpace Space     (file membership, not spatial)
    BIMDataset leco:containsStorey Storey   (file membership, not spatial)

leco:hasElevation = bim_storeys.elevation, in IFC project length units
(no conversion). leco:hasLevel / leco:hasFloorHeight are not emitted:
IFC provides no reliable source for them.

URIs: storeys/spaces from IFC GlobalId (stable across re-parses);
dataset and building from the bim_dataset id.

Simulation (EnergyPlus ESO) mapping, build_simulation():

simulation_datasets  -> leco:EnergyModelDataset (+ leco:Dataset) and one
                        leco:SimulationRun
simulation_variables -> leco:Observation (+ sosa:Observation), one per variable
variable_name        -> leco:ObservableProperty (+ sosa:ObservableProperty),
                        created dynamically, one per distinct name

    EnergyModelDataset leco:simulatesBuilding Building (only when linked to a BIM dataset)
    SimulationRun leco:usesEnergyModelDataset EnergyModelDataset
    SimulationRun leco:simulates              <ObservableProperty concept>
    Observation   leco:madeBySimulationRun    SimulationRun (exactly one; no sosa:madeBySensor)
    Observation   sosa:observedProperty       <ObservableProperty concept>
    Observation   sosa:hasFeatureOfInterest   Space (when the zone matched a BIM space)
    Observation   leco:timeSeriesRef          API URL returning its timeseries
                                              (GET /simulations/{id}/timeseries)
    Concept       rdfs:label                  the EnergyPlus variable name
    Concept       leco:hasUnit                the variable's unit (EnergyPlus ESO: always SI)

Concept URI = variable name split on any non-alphanumeric character, each
word capitalised, joined: "Zone Mean Air Temperature" -> leco:ZoneMeanAirTemperature,
"Electricity:Facility" -> leco:ElectricityFacility. Subscript/superscript digits
count as digits and a decimal point between digits becomes "_":
"CO₂ Concentration" -> leco:CO2Concentration, "PM2.5" -> leco:PM2_5. The same name always gives
the same URI, so every simulation graph that uses a concept writes identical
definition triples; concepts are not stored in a shared graph.

Timeseries values stay in Postgres. Observation URIs are keyed by
simulation_dataset id + ESO variable id, so they are stable across reprocessing.

Sensor mapping, build_sensor():

sensors           -> leco:Sensor (+ sosa:Sensor)
observation_types -> leco:Observation (+ sosa:Observation), one per type the
                     sensor has recorded values for (one Observation per time series)
type label        -> leco:ObservableProperty (+ sosa:ObservableProperty),
                     same concept naming rule as simulations

    Sensor      leco:hasSensorId            sensors.external_id (the provider's id)
    Sensor      sosa:observes               <ObservableProperty concept>
    Observation sosa:madeBySensor           Sensor (exactly one)
    Observation sosa:observedProperty       <ObservableProperty concept>
    Observation sosa:hasFeatureOfInterest   ModularComponent or Building the sensor is linked to
                                            (a sensor has at most one link; none -> omitted)
    Observation leco:timeSeriesRef          API URL returning the time range of its series
                                            (GET /sensors/{id}/timeseries/bounds)

Type labels are stripped of HTML markup (the HAM catalog has some) before they
become concept URIs/labels.

Modular component mapping, build_component():

modular_components -> leco:{component_class} (FacadeElement / InteriorWall /
                      FloorCovering), leco:ModularComponent and bot:Element

    Building bot:containsElement ModularComponent (only when the component is
                                                   placed in a BIM building)

The DPP (modular_components.dpp: dimensions, materials, lifecycle, carbon) is
not mapped yet: it is a draft JSON expected to move to its own table.
"""

import logging
import re
from pathlib import PurePath

from rdflib import Graph, Literal, Namespace, RDF, RDFS, URIRef
from rdflib.namespace import DCTERMS, XSD

from app.core.config import settings
from app.ontology.dto import BimDatasetDTO, ModularComponentDTO, SensorDTO, SimulationDatasetDTO

logger = logging.getLogger("uvicorn.error")

BOT = Namespace("https://w3id.org/bot#")
SOSA = Namespace("http://www.w3.org/ns/sosa/")


class RdfModelBuilder:
    def __init__(self, namespace: str | None = None, api_base_url: str | None = None) -> None:
        self._leco = Namespace(namespace or settings.LECO_NAMESPACE)
        self._api_base_url = (api_base_url or settings.API_PUBLIC_BASE_URL).rstrip("/")

    def build(self, bim: BimDatasetDTO) -> Graph:
        graph = Graph()
        graph.bind("leco", self._leco)
        graph.bind("bot", BOT)
        graph.bind("dct", DCTERMS)
        graph.bind("xsd", XSD)
        graph.bind("rdfs", RDFS)

        dataset_uri = self._dataset_uri(bim.bim_dataset_id)
        self._add_dataset_triples(
            graph, dataset_uri, self._leco.BIMDataset, bim.bim_dataset_id, bim
        )

        building_uri = self._building_uri(bim.bim_dataset_id)
        self._add_building_triples(graph, building_uri, bim)
        graph.add((dataset_uri, self._leco.describesBuilding, building_uri))

        storey_uri_by_id: dict = {}
        for storey in bim.storeys:
            storey_uri = self._storey_uri(storey.global_id)
            storey_uri_by_id[storey.id] = storey_uri
            self._add_storey_triples(graph, storey_uri, storey)
            graph.add((dataset_uri, self._leco.containsStorey, storey_uri))
            graph.add((building_uri, BOT.hasStorey, storey_uri))

        for space in bim.spaces:
            space_uri = self._space_uri(space.global_id)
            self._add_space_triples(graph, space_uri, space)
            graph.add((dataset_uri, self._leco.containsSpace, space_uri))

            parent_storey_uri = storey_uri_by_id.get(space.storey_id)
            if parent_storey_uri is not None:
                graph.add((parent_storey_uri, BOT.hasSpace, space_uri))

        return graph

    def build_simulation(self, sim: SimulationDatasetDTO) -> Graph:
        graph = Graph()
        graph.bind("leco", self._leco)
        graph.bind("sosa", SOSA)
        graph.bind("dct", DCTERMS)
        graph.bind("xsd", XSD)
        graph.bind("rdfs", RDFS)

        dataset_uri = self._energy_model_dataset_uri(sim.simulation_dataset_id)
        self._add_dataset_triples(
            graph, dataset_uri, self._leco.EnergyModelDataset, sim.simulation_dataset_id, sim
        )
        if sim.bim_dataset_id:
            graph.add(
                (dataset_uri, self._leco.simulatesBuilding, self._building_uri(sim.bim_dataset_id))
            )

        run_uri = self._simulation_run_uri(sim.simulation_dataset_id)
        graph.add((run_uri, RDF.type, self._leco.SimulationRun))
        graph.add((run_uri, self._leco.usesEnergyModelDataset, dataset_uri))

        for variable in sim.variables:
            concept_uri = self._observable_property_uri(variable.variable_name)
            self._add_observable_property_triples(graph, concept_uri, variable.variable_name, variable.unit)
            graph.add((run_uri, self._leco.simulates, concept_uri))

            observation_uri = self._observation_uri(sim.simulation_dataset_id, variable.variable_id)
            self._add_observation_triples(
                graph, observation_uri, sim.simulation_dataset_id, variable, concept_uri, run_uri
            )

        return graph

    def build_sensor(self, sensor: SensorDTO) -> Graph:
        graph = Graph()
        graph.bind("leco", self._leco)
        graph.bind("sosa", SOSA)
        graph.bind("xsd", XSD)
        graph.bind("rdfs", RDFS)

        sensor_uri = self._sensor_uri(sensor.id)
        self._add_sensor_triples(graph, sensor_uri, sensor)

        # The database allows at most one of the two links (ck_sensors_single_link).
        if sensor.modular_component_id:
            feature_uri = self._component_uri(sensor.modular_component_id)
        elif sensor.bim_dataset_id:
            feature_uri = self._building_uri(sensor.bim_dataset_id)
        else:
            feature_uri = None

        for observation_type in sensor.observation_types:
            name = _strip_html(observation_type.label)
            if not _concept_name(name):
                # No letters/digits left for the concept URI, which would be the
                # leco: namespace itself; the type is left out.
                logger.warning(
                    "Sensor %s: observation type %s has no usable label (%r); not mapped",
                    sensor.id,
                    observation_type.id,
                    observation_type.label,
                )
                continue
            concept_uri = self._observable_property_uri(name)
            self._add_observable_property_triples(graph, concept_uri, name, observation_type.unit)
            graph.add((sensor_uri, SOSA.observes, concept_uri))

            observation_uri = self._sensor_observation_uri(sensor.id, observation_type.id)
            graph.add((observation_uri, RDF.type, self._leco.Observation))
            graph.add((observation_uri, RDF.type, SOSA.Observation))
            graph.add((observation_uri, RDFS.label, Literal(f"{name} ({sensor.name})")))
            graph.add((observation_uri, SOSA.madeBySensor, sensor_uri))
            graph.add((observation_uri, SOSA.observedProperty, concept_uri))
            if feature_uri is not None:
                graph.add((observation_uri, SOSA.hasFeatureOfInterest, feature_uri))
            graph.add(
                (
                    observation_uri,
                    self._leco.timeSeriesRef,
                    Literal(
                        self._sensor_timeseries_ref(sensor.id, observation_type.id), datatype=XSD.anyURI
                    ),
                )
            )

        return graph

    def build_component(self, component: ModularComponentDTO) -> Graph:
        graph = Graph()
        graph.bind("leco", self._leco)
        graph.bind("bot", BOT)
        graph.bind("rdfs", RDFS)

        component_uri = self._component_uri(component.id)
        # The subclass, its superclass and the BOT class: Fuseki has no inference.
        graph.add((component_uri, RDF.type, self._leco[component.component_class]))
        graph.add((component_uri, RDF.type, self._leco.ModularComponent))
        graph.add((component_uri, RDF.type, BOT.Element))
        graph.add((component_uri, self._leco.hasIdentifier, Literal(str(component.id))))
        graph.add((component_uri, RDFS.label, Literal(component.name)))

        if component.bim_dataset_id:
            graph.add((self._building_uri(component.bim_dataset_id), BOT.containsElement, component_uri))

        return graph

    def _add_dataset_triples(
        self, graph: Graph, dataset_uri: URIRef, dataset_class: URIRef, identifier, dataset
    ) -> None:
        graph.add((dataset_uri, RDF.type, dataset_class))
        graph.add((dataset_uri, RDF.type, self._leco.Dataset))
        graph.add((dataset_uri, self._leco.hasIdentifier, Literal(str(identifier))))
        if dataset.format:
            graph.add((dataset_uri, self._leco.hasFileFormat, Literal(dataset.format)))
        if dataset.status:
            graph.add((dataset_uri, self._leco.hasStatus, Literal(dataset.status)))
        if dataset.created_at is not None:
            graph.add(
                (dataset_uri, self._leco.hasUploadDate, Literal(dataset.created_at, datatype=XSD.dateTime))
            )
        if dataset.filename:
            graph.add((dataset_uri, DCTERMS.title, Literal(dataset.filename)))
        if dataset.size_bytes is not None:
            graph.add(
                (dataset_uri, self._leco.hasSize, Literal(dataset.size_bytes, datatype=XSD.decimal))
            )

    def _add_observable_property_triples(
        self, graph: Graph, concept_uri: URIRef, name: str, unit: str | None
    ) -> None:
        # Derived only from name + unit, so every graph writes identical triples.
        graph.add((concept_uri, RDF.type, self._leco.ObservableProperty))
        graph.add((concept_uri, RDF.type, SOSA.ObservableProperty))
        graph.add((concept_uri, RDFS.label, Literal(name)))
        if unit:
            graph.add((concept_uri, self._leco.hasUnit, Literal(unit)))

    def _add_sensor_triples(self, graph: Graph, sensor_uri: URIRef, sensor: SensorDTO) -> None:
        graph.add((sensor_uri, RDF.type, self._leco.Sensor))
        graph.add((sensor_uri, RDF.type, SOSA.Sensor))
        graph.add((sensor_uri, self._leco.hasIdentifier, Literal(str(sensor.id))))
        graph.add((sensor_uri, self._leco.hasSensorId, Literal(sensor.external_id)))
        graph.add((sensor_uri, RDFS.label, Literal(sensor.name)))

    def _add_observation_triples(
        self,
        graph: Graph,
        observation_uri: URIRef,
        simulation_dataset_id,
        variable,
        concept_uri: URIRef,
        run_uri: URIRef,
    ) -> None:
        graph.add((observation_uri, RDF.type, self._leco.Observation))
        graph.add((observation_uri, RDF.type, SOSA.Observation))
        graph.add((observation_uri, self._leco.hasIdentifier, Literal(str(variable.id))))
        label = f"{variable.variable_name} ({variable.key})" if variable.key else variable.variable_name
        graph.add((observation_uri, RDFS.label, Literal(label)))
        graph.add((observation_uri, self._leco.madeBySimulationRun, run_uri))
        graph.add((observation_uri, SOSA.observedProperty, concept_uri))
        if variable.space_global_id:
            graph.add(
                (observation_uri, SOSA.hasFeatureOfInterest, self._space_uri(variable.space_global_id))
            )
        graph.add(
            (
                observation_uri,
                self._leco.timeSeriesRef,
                Literal(self._timeseries_ref(simulation_dataset_id, variable.id), datatype=XSD.anyURI),
            )
        )

    def _add_building_triples(self, graph: Graph, building_uri: URIRef, bim: BimDatasetDTO) -> None:
        # TODO: building information (IfcBuilding) exists in the BIM file but is
        # not yet stored in the DB, so the Building is derived from the dataset
        # filename. Marked for future work.
        graph.add((building_uri, RDF.type, self._leco.Building))
        graph.add((building_uri, RDF.type, BOT.Building))
        if bim.filename:
            graph.add((building_uri, RDFS.label, Literal(PurePath(bim.filename).stem)))

    def _add_storey_triples(self, graph: Graph, storey_uri: URIRef, storey) -> None:
        graph.add((storey_uri, RDF.type, self._leco.Storey))
        graph.add((storey_uri, RDF.type, BOT.Storey))
        graph.add((storey_uri, self._leco.hasIdentifier, Literal(str(storey.id))))
        graph.add((storey_uri, self._leco.hasGlobalId, Literal(storey.global_id)))
        if storey.name:
            graph.add((storey_uri, RDFS.label, Literal(storey.name)))
        if storey.elevation is not None:
            graph.add(
                (storey_uri, self._leco.hasElevation, Literal(storey.elevation, datatype=XSD.decimal))
            )

    def _add_space_triples(self, graph: Graph, space_uri: URIRef, space) -> None:
        graph.add((space_uri, RDF.type, self._leco.Space))
        graph.add((space_uri, RDF.type, BOT.Space))
        graph.add((space_uri, self._leco.hasIdentifier, Literal(str(space.id))))
        graph.add((space_uri, self._leco.hasGlobalId, Literal(space.global_id)))
        if space.name:
            graph.add((space_uri, RDFS.label, Literal(space.name)))
        if space.area is not None:
            graph.add((space_uri, self._leco.hasArea, Literal(space.area, datatype=XSD.decimal)))
        if space.volume is not None:
            graph.add((space_uri, self._leco.hasVolume, Literal(space.volume, datatype=XSD.decimal)))

    def _dataset_uri(self, bim_dataset_id) -> URIRef:
        return URIRef(f"{self._leco}bim-dataset-{bim_dataset_id}")

    def _building_uri(self, bim_dataset_id) -> URIRef:
        return URIRef(f"{self._leco}building-{bim_dataset_id}")

    def _storey_uri(self, global_id: str) -> URIRef:
        return URIRef(f"{self._leco}storey-{global_id}")

    def _space_uri(self, global_id: str) -> URIRef:
        return URIRef(f"{self._leco}space-{global_id}")

    def _energy_model_dataset_uri(self, simulation_dataset_id) -> URIRef:
        return URIRef(f"{self._leco}energy-model-dataset-{simulation_dataset_id}")

    def _simulation_run_uri(self, simulation_dataset_id) -> URIRef:
        return URIRef(f"{self._leco}simulation-run-{simulation_dataset_id}")

    def _observation_uri(self, simulation_dataset_id, eso_variable_id: str) -> URIRef:
        return URIRef(f"{self._leco}simulation-observation-{simulation_dataset_id}-{eso_variable_id}")

    def _observable_property_uri(self, variable_name: str) -> URIRef:
        # Used for EnergyPlus variable names and sensor type labels. Names that
        # differ only in separators (e.g. "A:B" / "A B") share a URI.
        return self._leco[_concept_name(variable_name)]

    def _timeseries_ref(self, simulation_dataset_id, simulation_variable_id) -> str:
        # app/api/simulations.py: list_simulation_timeseries
        return (
            f"{self._api_base_url}/simulations/{simulation_dataset_id}/timeseries"
            f"?variable_id={simulation_variable_id}"
        )

    def _component_uri(self, component_id) -> URIRef:
        return URIRef(f"{self._leco}component-{component_id}")

    def _sensor_uri(self, sensor_id) -> URIRef:
        return URIRef(f"{self._leco}sensor-{sensor_id}")

    def _sensor_observation_uri(self, sensor_id, observation_type_id) -> URIRef:
        return URIRef(f"{self._leco}sensor-observation-{sensor_id}-{observation_type_id}")

    def _sensor_timeseries_ref(self, sensor_id, observation_type_id) -> str:
        # app/api/sensors.py: get_sensor_timestamp_bounds. The readings endpoint
        # (list_sensor_timeseries) requires start/end, which a static reference
        # cannot carry, so this points to the series' time range; a client then
        # calls /timeseries with the same observation_type_id and that range.
        return (
            f"{self._api_base_url}/sensors/{sensor_id}/timeseries/bounds"
            f"?observation_type_id={observation_type_id}"
        )


# Subscript/superscript digits read as digits: "CO₂" -> "CO2".
_DIGITS = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹", "01234567890123456789")
# Runs of non-alphanumeric characters, except a decimal point between digits.
_NAME_SEPARATORS = re.compile(r"(?:[^0-9A-Za-z.]|(?<!\d)\.|\.(?!\d))+")


def _concept_name(name: str) -> str:
    # "Zone Mean Air Temperature" -> "ZoneMeanAirTemperature", "PM2.5 count" -> "PM2_5Count"
    words = _NAME_SEPARATORS.split(name.translate(_DIGITS))
    return "".join(word[0].upper() + word[1:] for word in words if word).replace(".", "_")


def _strip_html(text: str) -> str:
    # e.g. "Window Open Detection<i class='hi hi-beta'></i>" -> "Window Open Detection"
    return re.sub(r"<[^>]*>", "", text).strip()
