import json
import logging
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd

from src.app import create_app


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
        self.config_file = self.config_dir / "example.json"
        self.config_file.write_text(json.dumps(config), encoding="utf-8")
        self.client = create_app(self.config_dir, reload_interval=None).test_client()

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

    def write_workbook(self, endpoint: str) -> None:
        pd.DataFrame([{
            "EndPoint": endpoint,
            "Metodo": "POST",
            "Parametro": "",
            "Valor Parametro": "",
            "Request Body": "",
            "Protocolo": "HTTP",
            "Response": '{"origin":"excel"}',
            "STATUS CODE": 209,
        }]).to_excel(self.config_dir / "Mocks.xlsx", index=False)

    def test_spreadsheet_takes_priority_over_json_endpoint(self) -> None:
        self.write_workbook("/api/example")

        response = self.client.post("/api/example?kind=demo", json={"mock_type": "widget"})

        self.assertEqual(response.status_code, 209)
        self.assertEqual(response.get_json(), {"origin": "excel"})

    def test_json_endpoint_is_used_when_spreadsheet_does_not_define_path(self) -> None:
        self.write_workbook("/api/from-excel")

        response = self.client.post("/api/example?kind=demo", json={"mock_type": "widget"})

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json(), {"parameter": "demo", "payload": "widget"})

    def test_application_logger_emits_info_messages(self) -> None:
        app = create_app(self.config_dir, reload_interval=None)

        try:
            self.assertEqual(app.logger.getEffectiveLevel(), logging.INFO)
        finally:
            app.extensions["mock_configuration_store"].stop()

    def test_reloads_changed_endpoint_without_restarting_app(self) -> None:
        with self.assertLogs("src.app", level="INFO") as captured:
            app = create_app(self.config_dir, reload_interval=0.05)
            client = app.test_client()
            config = json.loads(self.config_file.read_text(encoding="utf-8"))
            config["endpoint"] = "/api/updated"
            config["requests"][0]["status_code"] = 203
            config["requests"][0]["response"]["body"] = {"updated": True}
            temporary_file = self.config_file.with_suffix(".tmp")
            temporary_file.write_text(json.dumps(config), encoding="utf-8")
            temporary_file.replace(self.config_file)

            try:
                deadline = time.monotonic() + 2
                response = None
                while time.monotonic() < deadline:
                    response = client.post("/api/updated?kind=demo", json={"mock_type": "widget"})
                    log_messages = "\n".join(captured.output)
                    if response.status_code == 203 and "Endpoint removido: /api/example" in log_messages:
                        break
                    time.sleep(0.02)

                self.assertIsNotNone(response)
                self.assertEqual(response.status_code, 203)
                self.assertEqual(response.get_json(), {"updated": True})
                self.assertEqual(client.post(
                    "/api/example?kind=demo", json={"mock_type": "widget"}
                ).status_code, 404)
                log_messages = "\n".join(captured.output)
                self.assertIn("Endpoint registrado: /api/example", log_messages)
                self.assertIn("Endpoint registrado: /api/updated", log_messages)
                self.assertIn("Endpoint removido: /api/example", log_messages)
            finally:
                app.extensions["mock_configuration_store"].stop()

    def test_invalid_json_logs_friendly_error_without_traceback(self) -> None:
        app = create_app(self.config_dir, reload_interval=0.05)
        temporary_file = self.config_file.with_suffix(".tmp")
        temporary_file.write_text("", encoding="utf-8")

        try:
            with self.assertLogs("src.app", level="WARNING") as captured:
                temporary_file.replace(self.config_file)
                deadline = time.monotonic() + 2
                while not captured.output and time.monotonic() < deadline:
                    time.sleep(0.02)

            log_message = "\n".join(captured.output)
            self.assertIn("Não foi possível carregar as configurações", log_message)
            self.assertIn("JSON inválido", log_message)
            self.assertIn("linha 1, coluna 1", log_message)
            self.assertNotIn("Traceback", log_message)
            self.assertEqual(app.test_client().post(
                "/api/example?kind=demo", json={"mock_type": "widget"}
            ).status_code, 202)
        finally:
            app.extensions["mock_configuration_store"].stop()


if __name__ == "__main__":
    unittest.main()