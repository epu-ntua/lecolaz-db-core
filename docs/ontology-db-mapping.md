# Postgres → Ontology mapping

How rows in the Le'Colaz Postgres database become RDF in Fuseki, and which
ontology terms are not populated yet.

- **Ontology:** `resources/ontology/le_colaz_ontology_schema.ttl` (v0.7), prefix `leco: <https://w3id.org/lecolaz/>`.
- **Code:** `backend/app/ontology/` — `service.py` reads Postgres, `rdf_model_builder.py` builds the triples (its docstring is the short version of this document).
- **State:** branch `ontology-sensor-sync`, December 2026. If this file and `rdf_model_builder.py` disagree, the code is right.

Other prefixes: `bot: <https://w3id.org/bot#>`, `sosa: <http://www.w3.org/ns/sosa/>`, `dct: <http://purl.org/dc/terms/>`, `rdfs:`, `xsd:`.

---

## 1. General rules

| Rule | Detail |
|---|---|
| One named graph per source row | `graph/bim/{bim_datasets.id}`, `graph/simulation/{simulation_datasets.id}`, `graph/sensor/{sensors.id}`, `graph/component/{modular_components.id}`; the schema itself in `graph/schema`. All under `LECO_NAMESPACE`. |
| Whole-graph replace | Each sync builds the full graph from Postgres and `PUT`s it (Graph Store Protocol). Re-sync is idempotent; there is no partial update. |
| No inference in Fuseki | Instances are given every class explicitly: subclass + superclass (`leco:BIMDataset` + `leco:Dataset`) and the leco: + bot:/sosa: class (`leco:Space` + `bot:Space`). |
| Values stay in Postgres | Time series (`simulation_timeseries`, `observation_values`) are never copied. An Observation carries only metadata and a `leco:timeSeriesRef` URL to the API. |
| `hasIdentifier` = Postgres primary key | Gives the way back from the graph to the DB row (UUID as string). Sensor Observations and Buildings have none (no single row behind them). |
| Absent value → no triple | Nullable columns that are NULL/empty produce no triple (no empty literals). |

### When graphs are written

| Source | Trigger |
|---|---|
| BIM | Automatically at the end of BIM processing (`bim_processing_service._trigger_ontology_sync`). Result recorded in `datasets.kg_synced / kg_synced_at / kg_error`. |
| Simulation | Automatically at the end of ESO processing (`simulation_processing_service._trigger_ontology_sync`). Same `kg_*` columns. |
| BIM + simulation retry | `POST /ontology/resync` re-syncs every processed dataset with `kg_synced = false`. |
| Sensors, components | `OntologyService.sync_all_sensors()` / `sync_all_components()` exist but are **not called from anywhere yet** (no endpoint or schedule). No `kg_*` tracking: they have no `datasets` row. |
| Schema | `POST /ontology/schema/reload` loads the TTL file into `graph/schema`. |

Graphs are never deleted: deleting a dataset, sensor or component in Postgres leaves its graph in Fuseki.

---

## 2. Classes (instances)

| Ontology class(es) | Postgres source | URI (`leco:` +) | Graph |
|---|---|---|---|
| `leco:BIMDataset`, `leco:Dataset` | `bim_datasets` (+ its `datasets` row via `dataset_id`) | `bim-dataset-{bim_datasets.id}` | bim |
| `leco:Building`, `bot:Building` | **derived**: one per `bim_datasets` row (IfcBuilding is not stored) | `building-{bim_datasets.id}` | bim |
| `leco:Storey`, `bot:Storey` | `bim_storeys` | `storey-{bim_storeys.global_id}` | bim |
| `leco:Space`, `bot:Space` | `bim_spaces` | `space-{bim_spaces.global_id}` | bim |
| `leco:EnergyModelDataset`, `leco:Dataset` | `simulation_datasets` (+ `datasets`) | `energy-model-dataset-{simulation_datasets.id}` | simulation |
| `leco:SimulationRun` | **derived**: one per `simulation_datasets` row | `simulation-run-{simulation_datasets.id}` | simulation |
| `leco:Observation`, `sosa:Observation` (simulation) | `simulation_variables`, one per row | `simulation-observation-{simulation_dataset_id}-{simulation_variables.variable_id}` | simulation |
| `leco:Sensor`, `sosa:Sensor` | `sensors`, registered only (see §5) | `sensor-{sensors.id}` | sensor |
| `leco:Observation`, `sosa:Observation` (sensor) | each distinct (`sensor_id`, `observation_type_id`) present in `observation_values` | `sensor-observation-{sensors.id}-{observation_types.id}` | sensor |
| `leco:ObservableProperty`, `sosa:ObservableProperty` | **dynamic**: each distinct `simulation_variables.variable_name` and `observation_types.label` | `{ConceptName}` (naming rule, §5) | the graph that uses it |
| `leco:{component_class}`, `leco:ModularComponent`, `bot:Element` | `modular_components` (`component_class` ∈ FacadeElement / InteriorWall / FloorCovering) | `component-{modular_components.id}` | component |

---

## 3. Data properties

| Property | Subject | Postgres source | Datatype / notes |
|---|---|---|---|
| `leco:hasIdentifier` | BIMDataset | `bim_datasets.id` | string |
| | EnergyModelDataset | `simulation_datasets.id` | string |
| | Storey | `bim_storeys.id` | string |
| | Space | `bim_spaces.id` | string |
| | Observation (simulation) | `simulation_variables.id` | string |
| | Sensor | `sensors.id` | string |
| | ModularComponent | `modular_components.id` | string |
| `leco:hasFileFormat` | BIMDataset | `bim_datasets.format` | string |
| | EnergyModelDataset | `simulation_datasets.format` | string (e.g. `eso`) |
| `leco:hasStatus` | BIMDataset, EnergyModelDataset | `datasets.status` | string (`raw`, `processed`, …) |
| `leco:hasUploadDate` | BIMDataset, EnergyModelDataset | `datasets.created_at` | `xsd:dateTime` |
| `leco:hasSize` | BIMDataset, EnergyModelDataset | `datasets.size_bytes` | `xsd:decimal` (schema range) |
| `dct:title` | BIMDataset, EnergyModelDataset | `datasets.filename` | string |
| `leco:hasGlobalId` | Storey | `bim_storeys.global_id` | string (IFC GlobalId) |
| | Space | `bim_spaces.global_id` | string |
| `leco:hasElevation` | Storey | `bim_storeys.elevation` | `xsd:decimal`, **as stored, no unit conversion** (§5) |
| `leco:hasArea` | Space | `bim_spaces.area` | `xsd:decimal`, as stored |
| `leco:hasVolume` | Space | `bim_spaces.volume` | `xsd:decimal`, as stored |
| `leco:hasSensorId` | Sensor | `sensors.external_id` | string (provider's id) |
| `leco:hasUnit` | ObservableProperty | `simulation_variables.unit` / `observation_types.unit` | string; omitted if empty |
| `leco:timeSeriesRef` | Observation (simulation) | `{API}/simulations/{simulation_datasets.id}/timeseries?variable_id={simulation_variables.id}` | `xsd:anyURI` |
| | Observation (sensor) | `{API}/sensors/{sensors.id}/timeseries/bounds?observation_type_id={observation_types.id}` | `xsd:anyURI` (§5) |
| `rdfs:label` | Building | file stem of `datasets.filename` (`haus.ifc` → `haus`) | |
| | Storey | `bim_storeys.name` | |
| | Space | `bim_spaces.name` | |
| | Observation (simulation) | `simulation_variables.variable_name`, plus ` ({key})` when `key` is set | |
| | Observation (sensor) | `"{type label} ({sensors.name})"` | |
| | ObservableProperty | `variable_name` / `observation_types.label` (HTML stripped) | original text, e.g. `CO₂`, not the URI form |
| | Sensor | `sensors.name` | |
| | ModularComponent | `modular_components.name` | |

`{API}` = setting `API_PUBLIC_BASE_URL` (default `http://localhost:8000`).

---

## 4. Object properties

| Property | Subject → Object | Postgres source |
|---|---|---|
| `leco:describesBuilding` | BIMDataset → Building | derived, same `bim_datasets.id` |
| `bot:hasStorey` | Building → Storey | every `bim_storeys` row of the dataset (`bim_storeys.bim_dataset_id`) |
| `bot:hasSpace` | Storey → Space | `bim_spaces.storey_id` (omitted when NULL) |
| `leco:containsStorey` | BIMDataset → Storey | `bim_storeys.bim_dataset_id` |
| `leco:containsSpace` | BIMDataset → Space | `bim_spaces.bim_dataset_id` |
| `leco:simulatesBuilding` | EnergyModelDataset → Building | `simulation_datasets.bim_dataset_id` (omitted when NULL) |
| `leco:usesEnergyModelDataset` | SimulationRun → EnergyModelDataset | derived, 1:1 |
| `leco:simulates` | SimulationRun → ObservableProperty | each distinct `variable_name` of the simulation |
| `leco:madeBySimulationRun` | Observation (sim) → SimulationRun | derived, exactly one |
| `sosa:madeBySensor` | Observation (sensor) → Sensor | `observation_values.sensor_id`, exactly one |
| `sosa:observedProperty` | Observation → ObservableProperty | `variable_name` / `observation_type_id` → label |
| `sosa:observes` | Sensor → ObservableProperty | every observation type the sensor has values for |
| `sosa:hasFeatureOfInterest` | Observation (sim) → Space | `simulation_variables.bim_space_id` → `bim_spaces.global_id`; only spaces of the simulation's linked BIM dataset; omitted otherwise |
| | Observation (sensor) → ModularComponent **or** Building | `sensors.modular_component_id` if set, else `sensors.bim_dataset_id` → `building-{id}`; neither → omitted |
| `bot:containsElement` | Building → ModularComponent | `modular_components.bim_dataset_id` (omitted when NULL) |

---

## 5. Assumptions and known limitations

**BIM**
- **One building per IFC file.** IfcBuilding is not stored in Postgres, so a Building is derived per BIM dataset and every storey is attached to it. A multi-building IFC would be described as one building. (TODO in `_add_building_triples`.)
- **No unit conversion.** `hasElevation`, `hasArea`, `hasVolume` are written in the IFC project units as stored by BIM parsing. The schema says metres for elevation; IFC files in millimetres would give wrong values.
- **`hasLevel` and `hasFloorHeight` are deliberately not emitted**: IFC has no reliable floor number, and ArchiCAD's NetHeight is floor-to-floor, not floor-to-ceiling.
- **URIs vs. graphs.** Storey/Space URIs come from the IFC GlobalId, but each upload gets a new `bim_datasets.id` and graph. Uploading the same building twice gives two graphs describing the same URIs, possibly with different values. Accepted for now (re-uploads not expected).
- The Building URI uses `bim_datasets.id`, not the `dataset_id` the UI shows; `dataset_id` is not in the graph.

**Simulations**
- One SimulationRun per simulation file; no run id (`hasRunId` removed: it would only repeat the primary key).
- Simulation Observations have no Sensor; they use `leco:madeBySimulationRun` instead.
- FeatureOfInterest is set only when ESO processing matched the zone to a BIM space (`bim_space_id`) and that space belongs to the BIM dataset the simulation is linked to.
- The Observation URI uses the ESO `variable_id` (file-local record id), while `hasIdentifier` and `timeSeriesRef` use the `simulation_variables.id` UUID. Both are stable for a given simulation dataset.
- Units are assumed SI (EnergyPlus output); no unit handling.

**Sensors**
- Only "registered" sensors are synced: `sensor_family` in (`ham`, `openmeteo`) and `external_id` not NULL (`SensorStore.get_registered_by_id`).
- **Observations exist only for observation types with at least one value** in `observation_values` for that sensor (one Observation per time series). A sensor without readings yields only the Sensor node.
- A sensor is linked to at most one component or one building (DB constraint `ck_sensors_single_link`); the code checks the component link first.
- FeatureOfInterest is the component, else the building. Space and PilotSite are not used: `sensors.space` is free text (no link to `bim_spaces`) and there is no pilot-site table. With such links, the order would be component → space → building → pilot site.
- Sensor `timeSeriesRef` points to the `/timeseries/bounds` endpoint, because `/timeseries` requires `start`/`end` that a static reference cannot carry; a client first gets the bounds, then calls `/timeseries`.

**ObservableProperty concepts (dynamic)**
- Created from the name, not from the schema's controlled concepts. Rule (`_concept_name` in `rdf_model_builder.py`): strip HTML (sensor labels); read subscript/superscript digits as digits; split on any non-alphanumeric character except a decimal point between digits, which becomes `_`; capitalise the first letter of each word; join. Examples: `Zone Mean Air Temperature` → `leco:ZoneMeanAirTemperature`, `Electricity:Facility` → `leco:ElectricityFacility`, `CO₂ Concentration` → `leco:CO2Concentration`, `PM2.5` → `leco:PM2_5`. `rdfs:label` keeps the original text (`CO₂ Concentration`).
- A sensor type whose label has no letters or digits left (after stripping HTML) is not mapped and a warning is logged; no such label exists in the current catalog.
- The definition (types, label, unit) is written into every graph that uses the concept; identical name + unit → identical triples.
- Types with the same name share one concept, across simulations and sensor families: HAM and Open-Meteo `Humidity`; HAM `Barometric Pressure` and Open-Meteo `Barometric pressure`. When the label spelling differs, the concept gets one `rdfs:label` per spelling in the union graph. If units differed, it would also get two `hasUnit` values; none differ in the current data.
- The catalog is mirrored as is: the 18 HAM types labelled `label` (generic inputs `GI*`, `u0`–`u9`) all map to `leco:Label`, and `UID`/`BUID` both map to `leco:UID`.
- Names differing only in separators (`A:B` vs `A B`) would collide; not seen in current data (141 sensor type labels, 44 simulation variable names checked).
- Concepts are not linked to the controlled concepts in the schema (`leco:IndoorAirTemperature`, …).

**Modular components**
- Core only: type, identifier, label, placement in a building. The DPP JSON (`modular_components.dpp`) is not mapped (draft, expected to move to its own table).
- Placement uses `bot:containsElement` from the Building; components have no Space in the DB, so `leco:containsComponent` is not used.

**General**
- `timeSeriesRef` values are API URLs, not TimescaleDB stream ids as the schema comment says.
- String literals are plain (no explicit `xsd:string`), equivalent in RDF 1.1.

---

## 6. Ontology terms not populated

### Classes

| Class | Reason / possible source |
|---|---|
| `leco:PilotSite` | No pilot-site table. `bim_datasets.category` (`archetype`/`pilot`) only flags a dataset. |
| `leco:Material`, `leco:Adhesive`, `leco:SnapFitJoint` | No tables; materials appear only inside the DPP JSON. |
| `leco:DigitalProductPassport`, `leco:LifecycleEvent` | DPP JSON not mapped yet (see §5). |
| `leco:DPPDataset` | DPPs are not uploaded as datasets. |
| `leco:WeatherDataset` | Weather files (EPW) are not stored. |
| `leco:PerformanceIndicator`, `leco:UseCase` | No DB source. The schema's individuals (ThermalPerformance, FacadeUseCase, …) exist only in `graph/schema`. |
| Controlled `leco:ObservableProperty` individuals (IndoorAirTemperature, RelativeHumidity, SurfaceTemperature, HeatFlux, EnergyConsumption, StructuralStrain, MoistureContent, AcousticPerformance) | Exist only in `graph/schema`; instance data uses dynamic concepts (§5). |

### Object properties

| Property | Reason / possible source |
|---|---|
| `leco:hasObservableProperty` | Decided not to emit: would only repeat what the Observations already say. |
| `leco:containsComponent` | Components have no Space in the DB. |
| `leco:extractedComponent` | Components are not extracted from IFC; placement is `bot:containsElement`. |
| `leco:hasMaterial`, `leco:hasJoint`, `leco:hasAdhesive`, `leco:usesMaterial` | No material / joint / adhesive data outside the DPP JSON. |
| `leco:hasDPP`, `leco:describesComponent`, `leco:containsPassport`, `leco:hasLifecycleEvent`, `leco:recordsLifecycleEvent` | DPP not mapped. |
| `leco:usesWeatherDataset` | No WeatherDataset. |
| `leco:relatedToPilot`, `leco:relatedToUseCase` | No PilotSite / UseCase data. |
| `leco:supportsIndicator`, `leco:relevantFor` | No indicator data. |

### Data properties

| Property | Reason / possible source |
|---|---|
| `leco:hasLevel`, `leco:hasFloorHeight` | Deliberately not emitted (§5). |
| `leco:hasRunId`, `leco:hasSourceId` | Removed: would repeat the primary key / a file-local ESO id. |
| `leco:hasLocation` | Domain is Building; no building location in the DB. (`sensors.location` is free text for a sensor, not mapped.) |
| `leco:hasCoordinates` | No PilotSite. |
| `leco:hasAccuracy` | No column for sensor accuracy. |
| `leco:hasComponentType` | Subclass (`component_class`) is enough. |
| `leco:hasVersion` | No version column for datasets/DPPs. |
| `leco:hasWidth`, `leco:hasHeight`, `leco:hasThickness`, `leco:hasCurrentLifecycleStage`, `leco:hasCarbonFootprint`, `leco:hasInstallationCycles`, `leco:hasMaxDisassemblyCycles`, `leco:hasCertificate` | Data is (or would be) in the DPP JSON; not mapped. |
| `leco:hasMaterialComposition`, `leco:hasDensity`, `leco:hasThermalConductivity`, `leco:hasRecycledContent`, `leco:hasEmbodiedCarbon` | No Material instances. |
| `leco:hasAdhesiveType`, `leco:hasAdhesiveStrength`, `leco:hasJointType`, `leco:hasJointStrength` | No Adhesive / SnapFitJoint instances. |
| `leco:hasEventDate`, `leco:hasEventLocation`, `leco:hasEventActor`, `leco:hasLifecycleStage`, `leco:hasBizStep` | No LifecycleEvent instances. |
| `leco:hasYear` | No WeatherDataset. |

---

## 7. Postgres data not in the graph

| Table | Columns not mapped |
|---|---|
| `datasets` | `type`, `subtype`, `object_key`, `content_type`, `source`, `metadata`, `updated_at`, `kg_synced*` (sync bookkeeping) |
| `bim_datasets` | `filename` (`datasets.filename` is used), `category`, `image_object_key`, `schema`, `stats`, `units`, `extra`, `created_at` |
| `bim_storeys` / `bim_spaces` | `created_at`; `bim_spaces.raw_name` |
| `simulation_datasets` | `filename`, `metadata`, `extra`, `created_at` |
| `simulation_variables` | `frequency`; `variable_id` only in the URI; `key` only in the label |
| `simulation_timeseries` | all (values; reached through `timeSeriesRef`) |
| `sensors` | `sensor_family`, `sensor_metadata`, `location`, `space`, `starting_date`, `created_at` |
| `observation_types` | `key`, `sensor_family`, `type_metadata`, `created_at`; types without values for a sensor |
| `observation_values` | all (values; used only to decide which Observations exist) |
| `modular_components` | `dpp`, `photo_object_key`, `qr_object_key`, `ifc_object_key`, `created_at` |
