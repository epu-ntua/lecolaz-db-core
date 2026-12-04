# tests/test_rdf_model_builder_schema.py
"""
Checks that RdfModelBuilder (BIM, simulation, sensor and component graphs) only emits leco:
terms declared in the ontology schema TTL
(resources/ontology/le_colaz_ontology_schema.ttl).

Run from backend/:  python -m unittest discover -s tests

The schema is read from LECO_SCHEMA_PATH, defaulting to its repo location.
If it is not found (e.g. in the backend container, where only backend/ is
mounted), the schema-declaration tests are skipped.
"""

import os
import unittest
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from rdflib import Graph, Literal, RDF, RDFS, URIRef
from rdflib.namespace import XSD

from app.ontology.dto import (
    BimDatasetDTO,
    ModularComponentDTO,
    SensorDTO,
    SensorObservationTypeDTO,
    SimulationDatasetDTO,
    SimulationVariableDTO,
    SpaceDTO,
    StoreyDTO,
)
from app.ontology.rdf_model_builder import BOT, SOSA, RdfModelBuilder

LECO = "https://w3id.org/lecolaz/"
SCHEMA_PATH = Path(
    os.getenv(
        "LECO_SCHEMA_PATH",
        Path(__file__).resolve().parents[2] / "resources" / "ontology" / "le_colaz_ontology_schema.ttl",
    )
)

# leco:hasLevel (floor number) is not derived from IFC yet; flip this only
# once the builder actually computes it.
HAS_LEVEL_ENABLED = False


def _sample_bim_dataset() -> BimDatasetDTO:
    ground = StoreyDTO(id=uuid.uuid4(), global_id="2eyxpyOx95m90jmsXLOuR0", name="Erdgeschoss", elevation=0.0)
    roof = StoreyDTO(id=uuid.uuid4(), global_id="273g3wqLzDtfYIl7qqkgcO", name="Dachgeschoss", elevation=2.7)
    unplaced = StoreyDTO(id=uuid.uuid4(), global_id="0UnplacedStorey0000000", name=None, elevation=None)
    return BimDatasetDTO(
        bim_dataset_id=uuid.uuid4(),
        dataset_id=uuid.uuid4(),
        filename="haus.ifc",
        format="ifc",
        status="processed",
        created_at=datetime(2026, 9, 29, tzinfo=timezone.utc),
        size_bytes=2570803,
        storeys=[ground, roof, unplaced],
        spaces=[
            SpaceDTO(id=uuid.uuid4(), global_id="0LT8gr_e9EsegH5uY_G9E9", name="Kitchen",
                     area=12.5, volume=33.75, storey_id=ground.id),
            SpaceDTO(id=uuid.uuid4(), global_id="347jFE2yX7IhCEIALmupEH", name="Attic",
                     area=None, volume=None, storey_id=roof.id),
            SpaceDTO(id=uuid.uuid4(), global_id="3$f2p7vYLB7eox67SA_zKE", name="Orphan",
                     area=None, volume=None, storey_id=None),
        ],
    )


class RdfModelBuilderSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.declared = None
        if SCHEMA_PATH.is_file():
            schema = Graph().parse(SCHEMA_PATH, format="turtle")
            cls.declared = {
                str(s) for s in schema.subjects() if isinstance(s, URIRef) and str(s).startswith(LECO)
            }
        cls.graph = RdfModelBuilder(namespace=LECO).build(_sample_bim_dataset())

    def _require_schema(self) -> None:
        if self.declared is None:
            self.skipTest(f"Schema not found at {SCHEMA_PATH}; set LECO_SCHEMA_PATH")

    def test_leco_predicates_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(p) for p in self.graph.predicates() if str(p).startswith(LECO)} - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: predicates: {undeclared}")

    def test_leco_classes_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(o) for o in self.graph.objects(None, RDF.type) if str(o).startswith(LECO)}
            - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: classes: {undeclared}")

    def test_has_level_values_are_integers(self) -> None:
        for _, _, value in self.graph.triples((None, URIRef(LECO + "hasLevel"), None)):
            self.assertIsInstance(value, Literal)
            self.assertEqual(value.datatype, XSD.integer, f"leco:hasLevel {value!r} is not xsd:integer")

    def test_has_level_not_emitted_while_disabled(self) -> None:
        if HAS_LEVEL_ENABLED:
            self.skipTest("leco:hasLevel heuristic enabled")
        emitted = list(self.graph.triples((None, URIRef(LECO + "hasLevel"), None)))
        self.assertEqual(emitted, [], "leco:hasLevel emitted while floor-number derivation is disabled")

    def test_bot_prefix_is_bound(self) -> None:
        self.assertIn(("bot", URIRef(str(BOT))), set(self.graph.namespaces()))

    def test_spatial_containment_uses_bot(self) -> None:
        self.assertEqual(len(list(self.graph.triples((None, BOT.hasSpace, None)))), 2)
        self.assertEqual(
            len(list(self.graph.triples((None, URIRef(LECO + "containsSpace"), None)))), 3
        )

    def test_dataset_contains_all_storeys(self) -> None:
        self.assertEqual(
            len(list(self.graph.triples((None, URIRef(LECO + "containsStorey"), None)))), 3
        )

    def test_bim_dataset_is_also_dataset(self) -> None:
        datasets = list(self.graph.subjects(RDF.type, URIRef(LECO + "BIMDataset")))
        self.assertEqual(len(datasets), 1)
        self.assertIn((datasets[0], RDF.type, URIRef(LECO + "Dataset")), self.graph)

    def test_building_derived_from_dataset(self) -> None:
        buildings = list(self.graph.subjects(RDF.type, URIRef(LECO + "Building")))
        self.assertEqual(len(buildings), 1)
        building = buildings[0]
        self.assertIn((building, RDF.type, BOT.Building), self.graph)
        self.assertEqual(self.graph.value(building, RDFS.label), Literal("haus"))
        self.assertEqual(
            len(list(self.graph.subjects(URIRef(LECO + "describesBuilding"), building))), 1
        )
        self.assertEqual(len(list(self.graph.objects(building, BOT.hasStorey))), 3)

    def test_elevation_is_decimal(self) -> None:
        values = list(self.graph.objects(None, URIRef(LECO + "hasElevation")))
        self.assertEqual(len(values), 2)
        for value in values:
            self.assertEqual(value.datatype, XSD.decimal)


def _sample_simulation_dataset() -> SimulationDatasetDTO:
    def variable(eso_id, name, unit, key, space_global_id):
        return SimulationVariableDTO(id=uuid.uuid4(), variable_id=eso_id, variable_name=name, unit=unit,
                                     frequency="Hourly", key=key, space_global_id=space_global_id)

    return SimulationDatasetDTO(
        simulation_dataset_id=uuid.uuid4(),
        dataset_id=uuid.uuid4(),
        filename="haus.eso",
        format="energyplus_eso",
        status="processed",
        created_at=datetime(2026, 9, 29, tzinfo=timezone.utc),
        size_bytes=917724,
        variables=[
            variable("600", "Zone Mean Air Temperature", "C",
                     "0LT8GR_E9ESEGH5UY_G9E9", "0LT8gr_e9EsegH5uY_G9E9"),
            variable("602", "Zone Mean Air Temperature", "C", "347JFE2YX7IHCEIALMUPEH", None),
            variable("601", "Zone Operative Temperature", "C",
                     "0LT8GR_E9ESEGH5UY_G9E9", "0LT8gr_e9EsegH5uY_G9E9"),
            variable("650", "Zone Air Relative Humidity", "%", "347JFE2YX7IHCEIALMUPEH", None),
            variable("700", "Zone Ideal Loads Supply Air Total Heating Energy", "J",
                     "0LT8GR_E9ESEGH5UY_G9E9 IDEAL LOADS AIR SYSTEM", "0LT8gr_e9EsegH5uY_G9E9"),
            variable("701", "Zone Ideal Loads Supply Air Total Cooling Energy", "J",
                     "0LT8GR_E9ESEGH5UY_G9E9 IDEAL LOADS AIR SYSTEM", "0LT8gr_e9EsegH5uY_G9E9"),
            variable("7", "Site Outdoor Air Drybulb Temperature", "C", "Environment", None),
            variable("900", "Zone People Occupant Count", "",
                     "0LT8GR_E9ESEGH5UY_G9E9", "0LT8gr_e9EsegH5uY_G9E9"),
            variable("13", "Electricity:Facility", "J", None, None),
            variable("14", "DistrictCooling:HVAC", "J", None, None),
        ],
    )


EXPECTED_CONCEPTS = {
    "ZoneMeanAirTemperature", "ZoneOperativeTemperature", "ZoneAirRelativeHumidity",
    "ZoneIdealLoadsSupplyAirTotalHeatingEnergy", "ZoneIdealLoadsSupplyAirTotalCoolingEnergy",
    "SiteOutdoorAirDrybulbTemperature", "ZonePeopleOccupantCount",
    "ElectricityFacility", "DistrictCoolingHVAC",
}


class SimulationRdfModelBuilderSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.declared = None
        if SCHEMA_PATH.is_file():
            schema = Graph().parse(SCHEMA_PATH, format="turtle")
            cls.declared = {
                str(s) for s in schema.subjects() if isinstance(s, URIRef) and str(s).startswith(LECO)
            }
        cls.sample = _sample_simulation_dataset()
        cls.graph = RdfModelBuilder(namespace=LECO, api_base_url="http://api.test/").build_simulation(
            cls.sample
        )

    def _require_schema(self) -> None:
        if self.declared is None:
            self.skipTest(f"Schema not found at {SCHEMA_PATH}; set LECO_SCHEMA_PATH")

    def test_leco_predicates_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(p) for p in self.graph.predicates() if str(p).startswith(LECO)} - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: predicates: {undeclared}")

    def test_leco_classes_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(o) for o in self.graph.objects(None, RDF.type) if str(o).startswith(LECO)}
            - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: classes: {undeclared}")

    def _concepts(self) -> set:
        return set(self.graph.objects(None, SOSA.observedProperty))

    def test_concept_uris_follow_naming_rule(self) -> None:
        self.assertEqual({str(c).replace(LECO, "") for c in self._concepts()}, EXPECTED_CONCEPTS)

    def test_used_concepts_are_defined_in_same_graph(self) -> None:
        for concept in self._concepts():
            self.assertIn((concept, RDF.type, URIRef(LECO + "ObservableProperty")), self.graph)
            self.assertIn((concept, RDF.type, SOSA.ObservableProperty), self.graph)
            self.assertEqual(len(list(self.graph.objects(concept, RDFS.label))), 1, concept)

    def test_repeated_name_defines_concept_once(self) -> None:
        concept = URIRef(LECO + "ZoneMeanAirTemperature")
        self.assertEqual(len(list(self.graph.subjects(SOSA.observedProperty, concept))), 2)
        self.assertEqual(list(self.graph.objects(concept, RDFS.label)), [Literal("Zone Mean Air Temperature")])
        self.assertEqual(list(self.graph.objects(concept, URIRef(LECO + "hasUnit"))), [Literal("C")])

    def test_concept_without_unit_has_no_has_unit(self) -> None:
        concept = URIRef(LECO + "ZonePeopleOccupantCount")
        self.assertEqual(list(self.graph.objects(concept, URIRef(LECO + "hasUnit"))), [])
        self.assertEqual(len(list(self.graph.subject_objects(URIRef(LECO + "hasUnit")))), 8)

    def test_run_simulates_every_concept(self) -> None:
        self.assertEqual(set(self.graph.objects(None, URIRef(LECO + "simulates"))), self._concepts())

    def test_energy_model_dataset_is_also_dataset(self) -> None:
        datasets = list(self.graph.subjects(RDF.type, URIRef(LECO + "EnergyModelDataset")))
        self.assertEqual(len(datasets), 1)
        self.assertIn((datasets[0], RDF.type, URIRef(LECO + "Dataset")), self.graph)

    def test_every_variable_becomes_observation(self) -> None:
        observations = set(self.graph.subjects(RDF.type, URIRef(LECO + "Observation")))
        self.assertEqual(len(observations), len(self.sample.variables))

    def test_feature_of_interest_only_for_matched_spaces(self) -> None:
        spaces = list(self.graph.objects(None, SOSA.hasFeatureOfInterest))
        self.assertEqual(len(spaces), 5)
        self.assertEqual({str(s) for s in spaces}, {LECO + "space-0LT8gr_e9EsegH5uY_G9E9"})

    def test_every_observation_has_timeseries_api_url(self) -> None:
        refs = list(self.graph.objects(None, URIRef(LECO + "timeSeriesRef")))
        self.assertEqual(len(refs), len(self.sample.variables))
        prefix = f"http://api.test/simulations/{self.sample.simulation_dataset_id}/timeseries?variable_id="
        variable_ids = {str(v.id) for v in self.sample.variables}
        for ref in refs:
            self.assertEqual(ref.datatype, XSD.anyURI)
            self.assertTrue(str(ref).startswith(prefix), str(ref))
            self.assertIn(str(ref)[len(prefix):], variable_ids)

    def test_unlinked_simulation_has_no_building(self) -> None:
        self.assertEqual(list(self.graph.objects(None, URIRef(LECO + "simulatesBuilding"))), [])

    def test_linked_simulation_simulates_the_bim_building(self) -> None:
        bim = _sample_bim_dataset()
        builder = RdfModelBuilder(namespace=LECO)
        sim_graph = builder.build_simulation(replace(self.sample, bim_dataset_id=bim.bim_dataset_id))
        bim_building = builder.build(bim).value(predicate=RDF.type, object=URIRef(LECO + "Building"))
        self.assertEqual(list(sim_graph.objects(None, URIRef(LECO + "simulatesBuilding"))), [bim_building])

    def test_no_run_id_or_source_id(self) -> None:
        for prop in ("hasRunId", "hasSourceId"):
            self.assertEqual(list(self.graph.triples((None, URIRef(LECO + prop), None))), [], prop)

    def test_every_observation_made_by_the_run(self) -> None:
        run = self.graph.value(predicate=RDF.type, object=URIRef(LECO + "SimulationRun"))
        made_by = URIRef(LECO + "madeBySimulationRun")
        for observation in self.graph.subjects(RDF.type, URIRef(LECO + "Observation")):
            self.assertEqual(list(self.graph.objects(observation, made_by)), [run], observation)
        self.assertEqual(list(self.graph.triples((None, SOSA.madeBySensor, None))), [])


def _sample_sensor(
    bim_dataset_id: uuid.UUID | None = None, modular_component_id: uuid.UUID | None = None
) -> SensorDTO:
    def observation_type(label, unit):
        return SensorObservationTypeDTO(id=uuid.uuid4(), label=label, unit=unit)

    return SensorDTO(
        id=uuid.uuid4(),
        external_id="44:17:93:16:cc:3e",
        name="Ham Plug",
        bim_dataset_id=bim_dataset_id,
        modular_component_id=modular_component_id,
        observation_types=[
            observation_type("Power", "W"),
            observation_type("Humidity", "%"),
            observation_type("Window Open Detection<i class='hi hi-beta'></i>", ""),
        ],
    )


class SensorRdfModelBuilderSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.declared = None
        if SCHEMA_PATH.is_file():
            schema = Graph().parse(SCHEMA_PATH, format="turtle")
            cls.declared = {
                str(s) for s in schema.subjects() if isinstance(s, URIRef) and str(s).startswith(LECO)
            }
        cls.builder = RdfModelBuilder(namespace=LECO, api_base_url="http://api.test/")
        cls.sample = _sample_sensor()
        cls.graph = cls.builder.build_sensor(cls.sample)

    def _require_schema(self) -> None:
        if self.declared is None:
            self.skipTest(f"Schema not found at {SCHEMA_PATH}; set LECO_SCHEMA_PATH")

    def _sensor(self) -> URIRef:
        return self.graph.value(predicate=RDF.type, object=URIRef(LECO + "Sensor"))

    def _observations(self) -> set:
        return set(self.graph.subjects(RDF.type, URIRef(LECO + "Observation")))

    def test_leco_predicates_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(p) for p in self.graph.predicates() if str(p).startswith(LECO)} - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: predicates: {undeclared}")

    def test_leco_classes_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(o) for o in self.graph.objects(None, RDF.type) if str(o).startswith(LECO)}
            - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: classes: {undeclared}")

    def test_sensor_identity(self) -> None:
        sensor = self._sensor()
        self.assertIn((sensor, RDF.type, SOSA.Sensor), self.graph)
        self.assertEqual(self.graph.value(sensor, URIRef(LECO + "hasSensorId")), Literal("44:17:93:16:cc:3e"))
        self.assertEqual(self.graph.value(sensor, URIRef(LECO + "hasIdentifier")), Literal(str(self.sample.id)))
        self.assertEqual(self.graph.value(sensor, RDFS.label), Literal("Ham Plug"))

    def test_one_observation_per_type_made_by_the_sensor(self) -> None:
        observations = self._observations()
        self.assertEqual(len(observations), len(self.sample.observation_types))
        for observation in observations:
            self.assertIn((observation, RDF.type, SOSA.Observation), self.graph)
            self.assertEqual(list(self.graph.objects(observation, SOSA.madeBySensor)), [self._sensor()])
            self.assertEqual(len(list(self.graph.objects(observation, SOSA.observedProperty))), 1)
        self.assertEqual(list(self.graph.triples((None, URIRef(LECO + "madeBySimulationRun"), None))), [])

    def test_sensor_observes_every_observed_property(self) -> None:
        observed = set(self.graph.objects(None, SOSA.observedProperty))
        self.assertEqual(set(self.graph.objects(self._sensor(), SOSA.observes)), observed)

    def test_concepts_follow_naming_rule_without_html(self) -> None:
        concepts = {str(c).replace(LECO, "") for c in self.graph.objects(None, SOSA.observedProperty)}
        self.assertEqual(concepts, {"Power", "Humidity", "WindowOpenDetection"})
        concept = URIRef(LECO + "WindowOpenDetection")
        self.assertEqual(list(self.graph.objects(concept, RDFS.label)), [Literal("Window Open Detection")])
        self.assertEqual(list(self.graph.objects(concept, URIRef(LECO + "hasUnit"))), [])
        self.assertEqual(list(self.graph.objects(URIRef(LECO + "Power"), URIRef(LECO + "hasUnit"))), [Literal("W")])

    def test_unlinked_sensor_has_no_feature_of_interest(self) -> None:
        self.assertEqual(list(self.graph.triples((None, SOSA.hasFeatureOfInterest, None))), [])

    def test_linked_sensor_observes_the_bim_building(self) -> None:
        bim = _sample_bim_dataset()
        graph = self.builder.build_sensor(_sample_sensor(bim_dataset_id=bim.bim_dataset_id))
        bim_building = self.builder.build(bim).value(predicate=RDF.type, object=URIRef(LECO + "Building"))
        features = list(graph.objects(None, SOSA.hasFeatureOfInterest))
        self.assertEqual(len(features), 3)
        self.assertEqual(set(features), {bim_building})

    def test_every_observation_has_timeseries_api_url(self) -> None:
        prefix = f"http://api.test/sensors/{self.sample.id}/timeseries/bounds?observation_type_id="
        type_ids = {str(t.id) for t in self.sample.observation_types}
        refs = list(self.graph.objects(None, URIRef(LECO + "timeSeriesRef")))
        self.assertEqual(len(refs), len(type_ids))
        for ref in refs:
            self.assertEqual(ref.datatype, XSD.anyURI)
            self.assertTrue(str(ref).startswith(prefix), str(ref))
            self.assertIn(str(ref)[len(prefix):], type_ids)

    def test_sensor_without_values_has_no_observations(self) -> None:
        graph = self.builder.build_sensor(replace(self.sample, observation_types=[]))
        self.assertEqual(list(graph.subjects(RDF.type, URIRef(LECO + "Observation"))), [])
        self.assertIsNotNone(graph.value(predicate=RDF.type, object=URIRef(LECO + "Sensor")))

    def test_sensor_on_component_observes_the_component(self) -> None:
        component = _sample_component()
        graph = self.builder.build_sensor(_sample_sensor(modular_component_id=component.id))
        component_uri = self.builder.build_component(component).value(
            predicate=RDF.type, object=URIRef(LECO + "ModularComponent")
        )
        features = list(graph.objects(None, SOSA.hasFeatureOfInterest))
        self.assertEqual(len(features), 3)
        self.assertEqual(set(features), {component_uri})

    def test_type_without_usable_label_is_left_out(self) -> None:
        unusable = SensorObservationTypeDTO(id=uuid.uuid4(), label="<i class='hi hi-beta'></i>", unit="")
        sample = replace(self.sample, observation_types=[*self.sample.observation_types, unusable])

        with self.assertLogs("uvicorn.error", level="WARNING"):
            graph = self.builder.build_sensor(sample)

        self.assertEqual(
            len(set(graph.subjects(RDF.type, URIRef(LECO + "Observation")))), len(self.sample.observation_types)
        )
        self.assertNotIn(URIRef(LECO), set(graph.all_nodes()))

    def test_concept_names_keep_digits_apart(self) -> None:
        expected = {
            "CO₂ Concentration": "CO2Concentration",
            "Equiv. CO₂ Concentration": "EquivCO2Concentration",
            "PM1.0": "PM1_0",
            "PM10.0 count": "PM10_0Count",
            "Electricity:Facility": "ElectricityFacility",
        }
        for name, local_name in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.builder._observable_property_uri(name), URIRef(LECO + local_name))

        co2 = SensorObservationTypeDTO(id=uuid.uuid4(), label="CO₂ Concentration", unit="ppm")
        graph = self.builder.build_sensor(replace(self.sample, observation_types=[co2]))
        self.assertEqual(
            graph.value(URIRef(LECO + "CO2Concentration"), RDFS.label), Literal("CO₂ Concentration")
        )


def _sample_component(bim_dataset_id: uuid.UUID | None = None) -> ModularComponentDTO:
    return ModularComponentDTO(
        id=uuid.UUID("de1f994c-18b9-43a9-9a74-7fe93847061a"),
        name="Facade cladding panel",
        component_class="FacadeElement",
        bim_dataset_id=bim_dataset_id,
    )


class ComponentRdfModelBuilderSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.declared = None
        if SCHEMA_PATH.is_file():
            schema = Graph().parse(SCHEMA_PATH, format="turtle")
            cls.declared = {
                str(s) for s in schema.subjects() if isinstance(s, URIRef) and str(s).startswith(LECO)
            }
        cls.builder = RdfModelBuilder(namespace=LECO)
        cls.bim = _sample_bim_dataset()
        cls.graph = cls.builder.build_component(_sample_component(bim_dataset_id=cls.bim.bim_dataset_id))

    def _require_schema(self) -> None:
        if self.declared is None:
            self.skipTest(f"Schema not found at {SCHEMA_PATH}; set LECO_SCHEMA_PATH")

    def _component(self) -> URIRef:
        return self.graph.value(predicate=RDF.type, object=URIRef(LECO + "ModularComponent"))

    def test_leco_predicates_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(p) for p in self.graph.predicates() if str(p).startswith(LECO)} - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: predicates: {undeclared}")

    def test_leco_classes_are_declared(self) -> None:
        self._require_schema()
        undeclared = sorted(
            {str(o) for o in self.graph.objects(None, RDF.type) if str(o).startswith(LECO)}
            - self.declared
        )
        self.assertEqual(undeclared, [], f"Undeclared leco: classes: {undeclared}")

    def test_typed_with_subclass_superclass_and_bot_element(self) -> None:
        component = self._component()
        self.assertEqual(
            set(self.graph.objects(component, RDF.type)),
            {URIRef(LECO + "FacadeElement"), URIRef(LECO + "ModularComponent"), BOT.Element},
        )

    def test_identity(self) -> None:
        component = self._component()
        self.assertEqual(
            self.graph.value(component, URIRef(LECO + "hasIdentifier")),
            Literal("de1f994c-18b9-43a9-9a74-7fe93847061a"),
        )
        self.assertEqual(self.graph.value(component, RDFS.label), Literal("Facade cladding panel"))

    def test_placed_component_is_contained_in_the_bim_building(self) -> None:
        bim_building = self.builder.build(self.bim).value(predicate=RDF.type, object=URIRef(LECO + "Building"))
        self.assertEqual(
            list(self.graph.subject_objects(BOT.containsElement)), [(bim_building, self._component())]
        )

    def test_unplaced_component_has_no_building(self) -> None:
        graph = self.builder.build_component(_sample_component())
        self.assertEqual(list(graph.triples((None, BOT.containsElement, None))), [])

    def test_dpp_is_not_mapped(self) -> None:
        for prop in ("hasWidth", "hasHeight", "hasThickness", "hasCurrentLifecycleStage", "hasDPP",
                     "hasMaterial", "hasComponentType"):
            self.assertEqual(list(self.graph.triples((None, URIRef(LECO + prop), None))), [], prop)


if __name__ == "__main__":
    unittest.main()
