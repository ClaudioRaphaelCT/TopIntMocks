import json
import tempfile
import unittest
from pathlib import Path

from app import create_app


class ConfiguredMockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.config_dir = Path(self.temp_dir.name)
        config = {
            "endpoint": "/api/example",
            "requests": [
                {
                    "method": "POST",
                    "parameters": [{"type": "variable", "name": "kind", "validation": "\\w+"}],
                    "payload": [{
                        "type": "variable",
                        "model": "json",
                        "path": "$.mock_type",
                        "name": "mock_type",
                        "validation": "\\w+",
                    }],
                    "status_code": 202,
                    "response": {
                        "body": {"parameter": "${parameters.kind}", "payload": "${payload.mock_type}"}
                    },
                },
                {
                    "method": "GET",
                    "response": "file://response-pagina_1.json",
                },
            ],
        }
        (self.config_dir / "example.json").write_text(json.dumps(config), encoding="utf-8")
        self.client = create_app(self.config_dir).test_client()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_extracts_jsonpath_and_substitutes_response(self) -> None:
        response = self.client.post("/api/example?kind=demo", json={"mock_type": "widget"})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json(), {"parameter": "demo", "payload": "widget"})

    def test_rejects_request_that_does_not_match(self) -> None:
        response = self.client.post("/api/example?kind=demo", json={"mock_type": "bad value"})

        self.assertEqual(response.status_code, 400)

    def test_reads_file_response_from_program_data_directory(self) -> None:
        response = self.client.get("/api/example")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"output": "Hello, World!"})


if __name__ == "__main__":
    unittest.main()