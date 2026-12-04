# app/ontology/service.py
"""
OntologyService orchestrates the Postgres -> RDF -> Fuseki sync flow for BIM
datasets, simulation datasets, sensors and modular components:

    1. Read the persisted entities (bim_datasets/bim_storeys/bim_spaces,
       simulation_datasets/simulation_variables, sensors and the observation
       types they have values for, or modular_components).
    2. Build an rdflib Graph from them (RdfModelBuilder).
    3. Serialize to Turtle and validate it parses (TurtleSerializer).
    4. PUT it to Fuseki as the source's named graph (FusekiClient).
    5. Record success/failure on datasets.kg_synced* in its own transaction
       (BIM/simulation only: sensors and components have no datasets row).

RDF build/serialization and Fuseki failures are recorded on the dataset row
(if any) and returned as a failed SyncResult; DB errors and a missing source
(BimDatasetNotFoundError / SimulationDatasetNotFoundError / SensorNotFoundError /
ModularComponentNotFoundError) raise.

It also reloads the ontology schema from its file in the repo into Fuseki's
schema graph (reload_schema); failures there raise.
"""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from rdflib import Graph

from app.core.config import settings
from app.ontology.config import (
    build_component_graph_uri,
    build_graph_uri,
    build_schema_graph_uri,
    build_sensor_graph_uri,
    build_simulation_graph_uri,
)
from app.ontology.dto import (
    BimDatasetDTO,
    ModularComponentDTO,
    SensorDTO,
    SensorObservationTypeDTO,
    SimulationDatasetDTO,
    SimulationVariableDTO,
    SpaceDTO,
    StoreyDTO,
    SyncResult,
)
from app.ontology.exceptions import (
    BimDatasetNotFoundError,
    ModularComponentNotFoundError,
    OntologyServiceError,
    OntologyValidationError,
    SchemaFileError,
    SensorNotFoundError,
    SimulationDatasetNotFoundError,
)
from app.ontology.fuseki_client import FusekiClient
from app.ontology.rdf_model_builder import RdfModelBuilder
from app.ontology.turtle_serializer import TurtleSerializer
from app.storage.postgres.bim_space_store import BimSpaceStore
from app.storage.postgres.bim_store import BimStore
from app.storage.postgres.bim_storey_store import BimStoreyStore
from app.storage.postgres.dataset_store import DatasetStore
from app.storage.postgres.modular_component_store import ModularComponentStore
from app.storage.postgres.observation_value_store import ObservationValueStore
from app.storage.postgres.sensor_store import SensorStore
from app.storage.postgres.simulation_store import SimulationStore
from app.storage.postgres.simulation_variable_store import SimulationVariableStore

logger = logging.getLogger("uvicorn.error")

_COMPONENT_PAGE_SIZE = 100


class OntologyService:
    def __init__(
        self,
        *,
        rdf_model_builder: RdfModelBuilder | None = None,
        turtle_serializer: TurtleSerializer | None = None,
        fuseki_client: FusekiClient | None = None,
        bim_store: BimStore | None = None,
        bim_storey_store: BimStoreyStore | None = None,
        bim_space_store: BimSpaceStore | None = None,
        dataset_store: DatasetStore | None = None,
        simulation_store: SimulationStore | None = None,
        simulation_variable_store: SimulationVariableStore | None = None,
        sensor_store: SensorStore | None = None,
        observation_value_store: ObservationValueStore | None = None,
        modular_component_store: ModularComponentStore | None = None,
        schema_path: str | None = None,
    ) -> None:
        self._rdf_model_builder = rdf_model_builder or RdfModelBuilder()
        self._turtle_serializer = turtle_serializer or TurtleSerializer()
        self._fuseki_client = fuseki_client or FusekiClient()
        self._bim_store = bim_store or BimStore()
        self._bim_storey_store = bim_storey_store or BimStoreyStore()
        self._bim_space_store = bim_space_store or BimSpaceStore()
        self._dataset_store = dataset_store or DatasetStore()
        self._simulation_store = simulation_store or SimulationStore()
        self._simulation_variable_store = simulation_variable_store or SimulationVariableStore()
        self._sensor_store = sensor_store or SensorStore()
        self._observation_value_store = observation_value_store or ObservationValueStore()
        self._modular_component_store = modular_component_store or ModularComponentStore()
        self._schema_path = Path(schema_path or settings.LECO_SCHEMA_PATH)

    def sync_bim_dataset(self, *, bim_dataset_id: uuid.UUID) -> SyncResult:
        bim_data = self._load_bim_dataset(bim_dataset_id)
        return self._sync(
            source_id=bim_data.bim_dataset_id,
            dataset_id=bim_data.dataset_id,
            graph_uri=build_graph_uri(bim_data.bim_dataset_id),
            build_graph=lambda: self._rdf_model_builder.build(bim_data),
        )

    def sync_simulation_dataset(self, *, simulation_dataset_id: uuid.UUID) -> SyncResult:
        simulation_data = self._load_simulation_dataset(simulation_dataset_id)
        return self._sync(
            source_id=simulation_data.simulation_dataset_id,
            dataset_id=simulation_data.dataset_id,
            graph_uri=build_simulation_graph_uri(simulation_data.simulation_dataset_id),
            build_graph=lambda: self._rdf_model_builder.build_simulation(simulation_data),
        )

    def sync_sensor(self, *, sensor_id: uuid.UUID) -> SyncResult:
        sensor_data = self._load_sensor(sensor_id)
        return self._sync(
            source_id=sensor_data.id,
            dataset_id=None,
            graph_uri=build_sensor_graph_uri(sensor_data.id),
            build_graph=lambda: self._rdf_model_builder.build_sensor(sensor_data),
        )

    def resync_unsynced_datasets(self) -> dict:
        jobs = [
            (row, self.sync_bim_dataset, "bim_dataset_id")
            for row in self._bim_store.list_processed_kg_unsynced()
        ] + [
            (row, self.sync_simulation_dataset, "simulation_dataset_id")
            for row in self._simulation_store.list_processed_kg_unsynced()
        ]

        total = len(jobs)
        succeeded = 0
        failed = 0
        errors: list[dict] = []

        for row, sync, id_kwarg in jobs:
            try:
                result = sync(**{id_kwarg: uuid.UUID(row["id"])})
            except Exception as exc:
                logger.exception("Ontology resync failed to run for %s=%s", id_kwarg, row["id"])
                failed += 1
                errors.append({"dataset_id": row["dataset_id"], "error": str(exc)})
                continue

            if result.success:
                succeeded += 1
            else:
                failed += 1
                errors.append({"dataset_id": row["dataset_id"], "error": result.error})

        return {
            "total": total,
            "succeeded": succeeded,
            "failed": failed,
            "errors": errors,
        }

    def sync_all_sensors(self) -> dict:
        """Rebuilds the graph of every registered sensor.

        Sensors have no kg_synced state, and their graphs change when a type gets
        its first readings or a link changes, so all of them are rebuilt each time
        (PUT replaces the graph, so unchanged sensors end up identical). Graphs of
        sensors that are no longer registered are not deleted.
        """
        sensor_ids = [row["id"] for row in self._sensor_store.list_registered()]
        return self._sync_each(sensor_ids, self.sync_sensor, "sensor_id")

    def sync_component(self, *, component_id: uuid.UUID) -> SyncResult:
        component_data = self._load_component(component_id)
        return self._sync(
            source_id=component_data.id,
            dataset_id=None,
            graph_uri=build_component_graph_uri(component_data.id),
            build_graph=lambda: self._rdf_model_builder.build_component(component_data),
        )

    def sync_all_components(self) -> dict:
        """Rebuilds the graph of every modular component.

        Same approach as sync_all_sensors: components have no kg_synced state, so
        all of them are rebuilt each time. Graphs of deleted components are not deleted.
        """
        component_ids = [uuid.UUID(row["id"]) for row in self._list_all_components()]
        return self._sync_each(component_ids, self.sync_component, "component_id")

    def _sync_each(self, source_ids: list[uuid.UUID], sync: Callable[..., SyncResult], id_kwarg: str) -> dict:
        """Runs sync for every id; a failure is reported and does not stop the others."""
        succeeded = 0
        failed = 0
        errors: list[dict] = []

        for source_id in source_ids:
            try:
                result = sync(**{id_kwarg: source_id})
            except Exception as exc:
                logger.exception("Ontology sync failed to run for %s=%s", id_kwarg, source_id)
                failed += 1
                errors.append({id_kwarg: str(source_id), "error": str(exc)})
                continue

            if result.success:
                succeeded += 1
            else:
                failed += 1
                errors.append({id_kwarg: str(source_id), "error": result.error})

        return {
            "total": len(source_ids),
            "succeeded": succeeded,
            "failed": failed,
            "errors": errors,
        }

    def _list_all_components(self) -> list[dict]:
        # ModularComponentStore.list_components is paginated (API listing).
        components: list[dict] = []
        while True:
            page = self._modular_component_store.list_components(
                limit=_COMPONENT_PAGE_SIZE, offset=len(components)
            )
            components.extend(page)
            if len(page) < _COMPONENT_PAGE_SIZE:
                return components

    def reload_schema(self) -> dict:
        """Loads the schema file into the schema graph, replacing its triples."""
        graph_uri = build_schema_graph_uri()

        try:
            turtle = self._read_schema_file()
            triple_count = self._count_schema_triples(turtle)
            self._fuseki_client.put_graph(graph_uri=graph_uri, turtle=turtle)
        except OntologyServiceError as exc:
            logger.error(
                "Ontology schema reload failed for graph=%s file=%s: %s",
                graph_uri,
                self._schema_path,
                exc,
            )
            raise

        logger.info(
            "Ontology schema reloaded into graph=%s file=%s triples=%d",
            graph_uri,
            self._schema_path,
            triple_count,
        )
        return {"graph_uri": graph_uri, "triple_count": triple_count}

    def _read_schema_file(self) -> str:
        if not self._schema_path.is_file():
            raise SchemaFileError(f"Schema file not found: {self._schema_path}")
        # utf-8-sig drops a BOM that Windows editors may add; rdflib rejects it.
        turtle = self._schema_path.read_text(encoding="utf-8-sig")
        # An empty file is valid Turtle: PUT would silently wipe the schema graph.
        if not turtle.strip():
            raise SchemaFileError(f"Schema file is empty: {self._schema_path}")
        return turtle

    @staticmethod
    def _count_schema_triples(turtle: str) -> int:
        try:
            return len(Graph().parse(data=turtle, format="turtle"))
        except Exception as exc:
            raise OntologyValidationError(f"Schema file failed to parse: {exc}") from exc

    def _sync(
        self,
        *,
        source_id: uuid.UUID,
        dataset_id: uuid.UUID | None,
        graph_uri: str,
        build_graph: Callable[[], Graph],
    ) -> SyncResult:
        try:
            graph = build_graph()
            turtle = self._turtle_serializer.serialize(graph)
            self._fuseki_client.put_graph(graph_uri=graph_uri, turtle=turtle)
        except Exception as exc:
            error_message = str(exc)
            logger.error(
                "Ontology sync failed for source_id=%s dataset_id=%s graph=%s: %s",
                source_id,
                dataset_id,
                graph_uri,
                error_message,
            )
            # Sensors and components have no datasets row (dataset_id None), so there is no sync state to record.
            if dataset_id is not None:
                self._mark_sync_failed(dataset_id, error_message)
            return SyncResult(
                source_id=source_id,
                dataset_id=dataset_id,
                graph_uri=graph_uri,
                success=False,
                triple_count=0,
                synced_at=None,
                error=error_message,
            )

        synced_at = datetime.now(timezone.utc)
        if dataset_id is not None:
            self._mark_sync_succeeded(dataset_id, synced_at)
        logger.info(
            "Ontology sync succeeded for source_id=%s dataset_id=%s graph=%s triples=%d",
            source_id,
            dataset_id,
            graph_uri,
            len(graph),
        )
        return SyncResult(
            source_id=source_id,
            dataset_id=dataset_id,
            graph_uri=graph_uri,
            success=True,
            triple_count=len(graph),
            synced_at=synced_at,
            error=None,
        )

    def _load_bim_dataset(self, bim_dataset_id: uuid.UUID) -> BimDatasetDTO:
        bim_dataset = self._bim_store.get_bim_by_id(bim_dataset_id)
        if bim_dataset is None:
            raise BimDatasetNotFoundError(f"BIM dataset {bim_dataset_id} not found")

        dataset_id = uuid.UUID(bim_dataset["dataset_id"])
        dataset = self._dataset_store.get_dataset_by_id(dataset_id)
        if dataset is None:
            raise BimDatasetNotFoundError(f"Dataset {dataset_id} for BIM dataset {bim_dataset_id} not found")

        storeys = self._bim_storey_store.list_by_bim_dataset_id(bim_dataset_id)
        spaces = self._bim_space_store.list_by_bim_dataset_id(bim_dataset_id)

        return BimDatasetDTO(
            bim_dataset_id=bim_dataset_id,
            dataset_id=dataset_id,
            filename=dataset["filename"],
            format=bim_dataset["format"],
            status=dataset["status"],
            created_at=datetime.fromisoformat(dataset["created_at"]) if dataset["created_at"] else None,
            size_bytes=dataset["size_bytes"],
            storeys=[
                StoreyDTO(
                    id=uuid.UUID(s["id"]),
                    global_id=s["global_id"],
                    name=s["name"],
                    elevation=s["elevation"],
                )
                for s in storeys
            ],
            spaces=[
                SpaceDTO(
                    id=uuid.UUID(sp["id"]),
                    global_id=sp["global_id"],
                    name=sp["name"],
                    area=sp["area"],
                    volume=sp["volume"],
                    storey_id=uuid.UUID(sp["storey_id"]) if sp["storey_id"] else None,
                )
                for sp in spaces
            ],
        )

    def _load_simulation_dataset(self, simulation_dataset_id: uuid.UUID) -> SimulationDatasetDTO:
        simulation = self._simulation_store.get_simulation_by_id(simulation_dataset_id)
        if simulation is None:
            raise SimulationDatasetNotFoundError(
                f"Simulation dataset {simulation_dataset_id} not found"
            )

        dataset_id = uuid.UUID(simulation["dataset_id"])
        dataset = self._dataset_store.get_dataset_by_id(dataset_id)
        if dataset is None:
            raise SimulationDatasetNotFoundError(
                f"Dataset {dataset_id} for simulation dataset {simulation_dataset_id} not found"
            )

        variables = self._simulation_variable_store.list_by_simulation_dataset_id(simulation_dataset_id)

        # simulation_variables.bim_space_id -> IFC GlobalId, so observations point
        # at the same space URIs the BIM graph mints.
        bim_dataset_id = uuid.UUID(simulation["bim_dataset_id"]) if simulation["bim_dataset_id"] else None
        space_global_id_by_id: dict[str, str] = {}
        if bim_dataset_id:
            spaces = self._bim_space_store.list_by_bim_dataset_id(bim_dataset_id)
            space_global_id_by_id = {sp["id"]: sp["global_id"] for sp in spaces}

        return SimulationDatasetDTO(
            simulation_dataset_id=simulation_dataset_id,
            dataset_id=dataset_id,
            filename=dataset["filename"],
            format=simulation["format"],
            status=dataset["status"],
            created_at=datetime.fromisoformat(dataset["created_at"]) if dataset["created_at"] else None,
            size_bytes=dataset["size_bytes"],
            bim_dataset_id=bim_dataset_id,
            variables=[
                SimulationVariableDTO(
                    id=uuid.UUID(v["id"]),
                    variable_id=v["variable_id"],
                    variable_name=v["variable_name"],
                    unit=v["unit"],
                    frequency=v["frequency"],
                    key=v["key"],
                    space_global_id=space_global_id_by_id.get(v["bim_space_id"]),
                )
                for v in variables
            ],
        )

    def _load_sensor(self, sensor_id: uuid.UUID) -> SensorDTO:
        sensor = self._sensor_store.get_registered_by_id(sensor_id)
        if sensor is None:
            raise SensorNotFoundError(f"Registered sensor {sensor_id} not found")

        observation_types = self._observation_value_store.list_observation_types(sensor_id)

        return SensorDTO(
            id=sensor["id"],
            external_id=sensor["external_id"],
            name=sensor["name"],
            bim_dataset_id=sensor["bim_dataset_id"],
            modular_component_id=sensor["modular_component_id"],
            observation_types=[
                SensorObservationTypeDTO(id=t["id"], label=t["label"], unit=t["unit"])
                for t in observation_types
            ],
        )

    def _load_component(self, component_id: uuid.UUID) -> ModularComponentDTO:
        component = self._modular_component_store.get_by_id(component_id)
        if component is None:
            raise ModularComponentNotFoundError(f"Modular component {component_id} not found")

        return ModularComponentDTO(
            id=uuid.UUID(component["id"]),
            name=component["name"],
            component_class=component["component_class"],
            bim_dataset_id=uuid.UUID(component["bim_dataset_id"]) if component["bim_dataset_id"] else None,
        )

    def _mark_sync_succeeded(self, dataset_id: uuid.UUID, synced_at: datetime) -> None:
        self._dataset_store.mark_kg_synced(dataset_id, synced_at)

    def _mark_sync_failed(self, dataset_id: uuid.UUID, error_message: str) -> None:
        self._dataset_store.mark_kg_sync_failed(dataset_id, error_message)


# Default singleton for simple call sites (background tasks, other services).
# FastAPI endpoints should prefer `get_ontology_service` via Depends for testability.
ontology_service = OntologyService()


def get_ontology_service() -> OntologyService:
    return ontology_service
