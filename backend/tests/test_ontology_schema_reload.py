# tests/test_ontology_schema_reload.py
"""
Checks OntologyService.reload_schema against a fake FusekiClient, so no
Fuseki or database is needed.

Run from backend/:  python -m unittest discover -s tests
"""

import tempfile
import unittest
from pathlib import Path

from app.ontology.config import build_schema_graph_uri
from app.ontology.exceptions import FusekiPublishError, OntologyValidationError, SchemaFileError
from app.ontology.service import OntologyService

VALID_TURTLE = """\
@prefix leco: <https://w3id.org/lecolaz/> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .

leco:Building a owl:Class ;
    rdfs:label "Building" .
"""


class FakeFusekiClient:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._error = error

    def put_graph(self, *, graph_uri: str, turtle: str) -> None:
        self.calls.append({"graph_uri": graph_uri, "turtle": turtle})
        if self._error is not None:
            raise self._error


class ReloadSchemaTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.schema_path = Path(self._tmp.name) / "schema.ttl"

    def _service(self, fuseki: FakeFusekiClient) -> OntologyService:
        return OntologyService(fuseki_client=fuseki, schema_path=str(self.schema_path))

    def test_puts_schema_into_schema_graph(self) -> None:
        self.schema_path.write_text(VALID_TURTLE, encoding="utf-8")
        fuseki = FakeFusekiClient()

        result = self._service(fuseki).reload_schema()

        self.assertEqual(result, {"graph_uri": build_schema_graph_uri(), "triple_count": 2})
        self.assertEqual(len(fuseki.calls), 1)
        self.assertEqual(fuseki.calls[0]["graph_uri"], build_schema_graph_uri())
        self.assertEqual(fuseki.calls[0]["turtle"], VALID_TURTLE)

    def test_strips_utf8_bom(self) -> None:
        self.schema_path.write_text(VALID_TURTLE, encoding="utf-8-sig")
        fuseki = FakeFusekiClient()

        self._service(fuseki).reload_schema()

        self.assertEqual(fuseki.calls[0]["turtle"], VALID_TURTLE)

    def test_missing_file_raises_without_put(self) -> None:
        fuseki = FakeFusekiClient()

        with self.assertRaises(SchemaFileError):
            self._service(fuseki).reload_schema()
        self.assertEqual(fuseki.calls, [])

    def test_empty_file_raises_without_put(self) -> None:
        self.schema_path.write_text("  \n", encoding="utf-8")
        fuseki = FakeFusekiClient()

        with self.assertRaises(SchemaFileError):
            self._service(fuseki).reload_schema()
        self.assertEqual(fuseki.calls, [])

    def test_invalid_turtle_raises_without_put(self) -> None:
        self.schema_path.write_text("leco:Building a wl:Class .\n", encoding="utf-8")
        fuseki = FakeFusekiClient()

        with self.assertRaises(OntologyValidationError):
            self._service(fuseki).reload_schema()
        self.assertEqual(fuseki.calls, [])

    def test_fuseki_failure_propagates(self) -> None:
        self.schema_path.write_text(VALID_TURTLE, encoding="utf-8")
        fuseki = FakeFusekiClient(error=FusekiPublishError("Fuseki rejected PUT (401)"))

        with self.assertRaises(FusekiPublishError):
            self._service(fuseki).reload_schema()


if __name__ == "__main__":
    unittest.main()
