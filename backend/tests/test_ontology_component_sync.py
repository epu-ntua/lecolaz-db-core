# tests/test_ontology_component_sync.py
"""
Checks OntologyService.sync_component and sync_all_components against a fake
ModularComponentStore and a fake FusekiClient, so no Fuseki or database is needed.

Run from backend/:  python -m unittest discover -s tests
"""

import unittest
import uuid

from app.ontology.config import build_component_graph_uri
from app.ontology.exceptions import FusekiPublishError, ModularComponentNotFoundError
from app.ontology.service import OntologyService


class FakeFusekiClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._error = error

    def put_graph(self, *, graph_uri: str, turtle: str) -> None:
        self.calls.append({"graph_uri": graph_uri, "turtle": turtle})
        if self._error is not None:
            raise self._error


class FakeModularComponentStore:
    """Rows shaped like ModularComponentStore._to_dict (ids as strings)."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def get_by_id(self, component_id):
        return next((row for row in self._rows if row["id"] == str(component_id)), None)

    def list_components(self, limit: int = 100, offset: int = 0):
        return self._rows[offset:offset + limit]


class FakeDatasetStore:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def mark_kg_synced(self, dataset_id, synced_at) -> None:
        self.calls.append(("synced", dataset_id))

    def mark_kg_sync_failed(self, dataset_id, error_message) -> None:
        self.calls.append(("failed", dataset_id))


def _component_row(name: str = "Facade cladding panel", bim_dataset_id: str | None = None) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "name": name,
        "component_class": "FacadeElement",
        "bim_dataset_id": bim_dataset_id,
        "dpp": None,
        "photo_object_key": None,
        "qr_object_key": None,
        "ifc_object_key": None,
        "created_at": None,
    }


class SyncComponentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.row = _component_row(bim_dataset_id=str(uuid.uuid4()))
        self.dataset_store = FakeDatasetStore()

    def _service(self, fuseki: FakeFusekiClient, rows: list[dict]) -> OntologyService:
        return OntologyService(
            fuseki_client=fuseki,
            modular_component_store=FakeModularComponentStore(rows),
            dataset_store=self.dataset_store,
        )

    def test_puts_component_graph_without_marking_any_dataset(self) -> None:
        fuseki = FakeFusekiClient()

        result = self._service(fuseki, [self.row]).sync_component(component_id=uuid.UUID(self.row["id"]))

        self.assertTrue(result.success)
        self.assertEqual(result.source_id, uuid.UUID(self.row["id"]))
        self.assertIsNone(result.dataset_id)
        self.assertEqual([call["graph_uri"] for call in fuseki.calls], [build_component_graph_uri(self.row["id"])])
        self.assertEqual(self.dataset_store.calls, [])

    def test_fuseki_failure_returns_failed_result(self) -> None:
        fuseki = FakeFusekiClient(error=FusekiPublishError("Fuseki rejected PUT (401)"))

        result = self._service(fuseki, [self.row]).sync_component(component_id=uuid.UUID(self.row["id"]))

        self.assertFalse(result.success)
        self.assertIn("401", result.error)
        self.assertEqual(self.dataset_store.calls, [])

    def test_missing_component_raises_without_put(self) -> None:
        fuseki = FakeFusekiClient()

        with self.assertRaises(ModularComponentNotFoundError):
            self._service(fuseki, [self.row]).sync_component(component_id=uuid.uuid4())
        self.assertEqual(fuseki.calls, [])


class SyncAllComponentsTest(unittest.TestCase):
    def _service(self, fuseki: FakeFusekiClient, rows: list[dict]) -> OntologyService:
        return OntologyService(
            fuseki_client=fuseki,
            modular_component_store=FakeModularComponentStore(rows),
            dataset_store=FakeDatasetStore(),
        )

    def test_puts_one_graph_per_component(self) -> None:
        rows = [_component_row("a"), _component_row("b"), _component_row("c")]
        fuseki = FakeFusekiClient()

        result = self._service(fuseki, rows).sync_all_components()

        self.assertEqual(result, {"total": 3, "succeeded": 3, "failed": 0, "errors": []})
        self.assertEqual(
            [call["graph_uri"] for call in fuseki.calls], [build_component_graph_uri(row["id"]) for row in rows]
        )

    def test_reads_every_page_of_the_paginated_listing(self) -> None:
        # More than two pages of ModularComponentStore.list_components (page size 100).
        rows = [_component_row(f"c{index}") for index in range(205)]
        fuseki = FakeFusekiClient()

        result = self._service(fuseki, rows).sync_all_components()

        self.assertEqual((result["total"], result["succeeded"]), (205, 205))
        self.assertEqual(len({call["graph_uri"] for call in fuseki.calls}), 205)

    def test_fuseki_failure_is_reported_by_component_id(self) -> None:
        rows = [_component_row("a")]
        fuseki = FakeFusekiClient(error=FusekiPublishError("Fuseki rejected PUT (500)"))

        result = self._service(fuseki, rows).sync_all_components()

        self.assertEqual((result["total"], result["succeeded"], result["failed"]), (1, 0, 1))
        self.assertEqual(result["errors"][0]["component_id"], rows[0]["id"])

    def test_no_components(self) -> None:
        fuseki = FakeFusekiClient()

        result = self._service(fuseki, []).sync_all_components()

        self.assertEqual(result, {"total": 0, "succeeded": 0, "failed": 0, "errors": []})
        self.assertEqual(fuseki.calls, [])


if __name__ == "__main__":
    unittest.main()
