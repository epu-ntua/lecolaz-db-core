# tests/test_ontology_sensor_sync.py
"""
Checks OntologyService.sync_sensor and sync_all_sensors against fake stores and a fake
FusekiClient, so no Fuseki or database is needed.

Run from backend/:  python -m unittest discover -s tests
"""

import unittest
import uuid

from app.ontology.config import build_sensor_graph_uri
from app.ontology.exceptions import FusekiPublishError, SensorNotFoundError
from app.ontology.service import OntologyService


class FakeFusekiClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._error = error

    def put_graph(self, *, graph_uri: str, turtle: str) -> None:
        self.calls.append({"graph_uri": graph_uri, "turtle": turtle})
        if self._error is not None:
            raise self._error


class FakeSensorStore:
    def __init__(self, sensors: dict, listed: list | None = None) -> None:
        self._sensors = sensors
        # What list_registered returns; defaults to every known sensor.
        self._listed = listed if listed is not None else list(sensors.values())

    def get_registered_by_id(self, sensor_id):
        return self._sensors.get(sensor_id)

    def list_registered(self):
        return self._listed


class FailingForGraphFusekiClient(FakeFusekiClient):
    """Fails the PUT only for one graph, so the other sensors still succeed."""

    def __init__(self, failing_graph_uri: str) -> None:
        super().__init__()
        self._failing_graph_uri = failing_graph_uri

    def put_graph(self, *, graph_uri: str, turtle: str) -> None:
        self.calls.append({"graph_uri": graph_uri, "turtle": turtle})
        if graph_uri == self._failing_graph_uri:
            raise FusekiPublishError("Fuseki rejected PUT (500)")


class FakeObservationValueStore:
    def __init__(self, types_by_sensor: dict) -> None:
        self._types_by_sensor = types_by_sensor

    def list_observation_types(self, sensor_id):
        return self._types_by_sensor.get(sensor_id, [])


class FakeDatasetStore:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def mark_kg_synced(self, dataset_id, synced_at) -> None:
        self.calls.append(("synced", dataset_id))

    def mark_kg_sync_failed(self, dataset_id, error_message) -> None:
        self.calls.append(("failed", dataset_id))


class SyncSensorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sensor_id = uuid.uuid4()
        sensor = {
            "id": self.sensor_id,
            "external_id": "44:17:93:16:cc:3e",
            "name": "Ham Plug",
            "bim_dataset_id": None,
            "modular_component_id": None,
        }
        types = [
            {"id": uuid.uuid4(), "label": "Power", "unit": "W"},
            {"id": uuid.uuid4(), "label": "Voltage", "unit": "V"},
        ]
        self.sensor_store = FakeSensorStore({self.sensor_id: sensor})
        self.observation_value_store = FakeObservationValueStore({self.sensor_id: types})
        self.dataset_store = FakeDatasetStore()

    def _service(self, fuseki: FakeFusekiClient) -> OntologyService:
        return OntologyService(
            fuseki_client=fuseki,
            sensor_store=self.sensor_store,
            observation_value_store=self.observation_value_store,
            dataset_store=self.dataset_store,
        )

    def test_puts_sensor_graph(self) -> None:
        fuseki = FakeFusekiClient()

        result = self._service(fuseki).sync_sensor(sensor_id=self.sensor_id)

        self.assertTrue(result.success)
        self.assertEqual(result.source_id, self.sensor_id)
        self.assertIsNone(result.dataset_id)
        self.assertGreater(result.triple_count, 0)
        self.assertEqual(len(fuseki.calls), 1)
        self.assertEqual(fuseki.calls[0]["graph_uri"], build_sensor_graph_uri(self.sensor_id))

    def test_success_does_not_mark_any_dataset(self) -> None:
        self._service(FakeFusekiClient()).sync_sensor(sensor_id=self.sensor_id)

        self.assertEqual(self.dataset_store.calls, [])

    def test_fuseki_failure_returns_failed_result_without_marking(self) -> None:
        fuseki = FakeFusekiClient(error=FusekiPublishError("Fuseki rejected PUT (401)"))

        result = self._service(fuseki).sync_sensor(sensor_id=self.sensor_id)

        self.assertFalse(result.success)
        self.assertIn("401", result.error)
        self.assertEqual(self.dataset_store.calls, [])

    def test_missing_sensor_raises_without_put(self) -> None:
        fuseki = FakeFusekiClient()

        with self.assertRaises(SensorNotFoundError):
            self._service(fuseki).sync_sensor(sensor_id=uuid.uuid4())
        self.assertEqual(fuseki.calls, [])


def _sensor_row(name: str) -> dict:
    return {
        "id": uuid.uuid4(),
        "external_id": f"ext-{name}",
        "name": name,
        "bim_dataset_id": None,
        "modular_component_id": None,
    }


class SyncAllSensorsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [_sensor_row("a"), _sensor_row("b"), _sensor_row("c")]
        self.dataset_store = FakeDatasetStore()

    def _service(self, fuseki: FakeFusekiClient, sensor_store: FakeSensorStore) -> OntologyService:
        return OntologyService(
            fuseki_client=fuseki,
            sensor_store=sensor_store,
            observation_value_store=FakeObservationValueStore({}),
            dataset_store=self.dataset_store,
        )

    def test_puts_one_graph_per_registered_sensor(self) -> None:
        fuseki = FakeFusekiClient()
        store = FakeSensorStore({row["id"]: row for row in self.rows})

        result = self._service(fuseki, store).sync_all_sensors()

        self.assertEqual(result, {"total": 3, "succeeded": 3, "failed": 0, "errors": []})
        self.assertEqual(
            [call["graph_uri"] for call in fuseki.calls],
            [build_sensor_graph_uri(row["id"]) for row in self.rows],
        )
        self.assertEqual(self.dataset_store.calls, [])

    def test_fuseki_failure_for_one_sensor_does_not_stop_the_others(self) -> None:
        failing = self.rows[1]
        fuseki = FailingForGraphFusekiClient(build_sensor_graph_uri(failing["id"]))
        store = FakeSensorStore({row["id"]: row for row in self.rows})

        result = self._service(fuseki, store).sync_all_sensors()

        self.assertEqual((result["total"], result["succeeded"], result["failed"]), (3, 2, 1))
        self.assertEqual(result["errors"][0]["sensor_id"], str(failing["id"]))
        self.assertIn("500", result["errors"][0]["error"])
        self.assertEqual(len(fuseki.calls), 3)

    def test_sensor_that_cannot_be_loaded_is_reported_and_skipped(self) -> None:
        # Listed, but gone by the time it is loaded (e.g. unregistered in between).
        gone = self.rows[0]
        fuseki = FakeFusekiClient()
        store = FakeSensorStore({row["id"]: row for row in self.rows[1:]}, listed=self.rows)

        result = self._service(fuseki, store).sync_all_sensors()

        self.assertEqual((result["total"], result["succeeded"], result["failed"]), (3, 2, 1))
        self.assertEqual(result["errors"][0]["sensor_id"], str(gone["id"]))
        self.assertEqual(len(fuseki.calls), 2)

    def test_no_registered_sensors(self) -> None:
        fuseki = FakeFusekiClient()

        result = self._service(fuseki, FakeSensorStore({})).sync_all_sensors()

        self.assertEqual(result, {"total": 0, "succeeded": 0, "failed": 0, "errors": []})
        self.assertEqual(fuseki.calls, [])


if __name__ == "__main__":
    unittest.main()
