import hashlib
import json
import logging
import mimetypes
import re
from threading import Event, Lock, Thread
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, request
from jsonpath_ng.ext import parse as parse_jsonpath
import pandas as pd


PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")
SUPPORTED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"]


def _validate_rule(rule: dict[str, Any], section: str, config_path: Path) -> None:
    if not isinstance(rule, dict):
        raise ValueError(f"{config_path}: cada regra de {section} deve ser um objeto")
    if rule.get("type") not in {"exact", "variable"}:
        raise ValueError(f"{config_path}: tipo de regra inválido em {section}")
    if not isinstance(rule.get("name"), str) and section != "payload":
        raise ValueError(f"{config_path}: regra de {section} precisa de name")
    if rule.get("type") == "variable" and rule.get("validation") is not None:
        try:
            re.compile(rule["validation"])
        except re.error as error:
            raise ValueError(f"{config_path}: regex inválida: {error}") from error
    if section == "payload" and rule.get("type") == "variable":
        if rule.get("model") != "json" or not isinstance(rule.get("path"), str):
            raise ValueError(f"{config_path}: variável de payload precisa de model=json e path")
        if not isinstance(rule.get("name"), str):
            raise ValueError(f"{config_path}: variável de payload precisa de name")


def _load_configurations(config_dir: Path) -> tuple[Path, dict[str, list[tuple[Path, dict[str, Any]]]]]:
    root = config_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"Pasta de configurações não encontrada: {root}")

    routes: dict[str, list[tuple[Path, dict[str, Any]]]] = {}
    for config_path in sorted(root.glob("*.json")):
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(
                f"JSON inválido em {config_path}, linha {error.lineno}, "
                f"coluna {error.colno}: {error.msg}"
            ) from None
        except OSError as error:
            detail = error.strerror or str(error)
            raise ValueError(f"Não foi possível ler o arquivo {config_path}: {detail}") from None

        endpoint = config.get("endpoint") if isinstance(config, dict) else None
        requests = config.get("requests") if isinstance(config, dict) else None
        if not isinstance(endpoint, str) or not endpoint.startswith("/"):
            raise ValueError(f"{config_path}: endpoint deve ser um caminho iniciado por '/'")
        if not isinstance(requests, list):
            raise ValueError(f"{config_path}: requests deve ser uma lista")

        for request_config in requests:
            if not isinstance(request_config, dict) or not isinstance(request_config.get("method"), str):
                raise ValueError(f"{config_path}: cada request precisa de method")
            request_config["method"] = request_config["method"].upper()
            for section in ("headers", "parameters", "payload"):
                rules = request_config.get(section, [])
                if not isinstance(rules, list):
                    raise ValueError(f"{config_path}: {section} deve ser uma lista")
                for rule in rules:
                    _validate_rule(rule, section, config_path)
            if "response" not in request_config:
                raise ValueError(f"{config_path}: request precisa de response")
            routes.setdefault(endpoint, []).append((config_path, request_config))

    return root, routes


def _configuration_fingerprint(config_root: Path) -> tuple[tuple[str, str], ...]:
    return tuple(
        (path.name, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(config_root.glob("*.json"))
    )


class ConfigurationStore:
    def __init__(
        self,
        config_dir: str | Path,
        reload_interval: float | None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.root = Path(config_dir).resolve()
        self.logger = logger or logging.getLogger(__name__)
        if reload_interval is not None and reload_interval <= 0:
            raise ValueError("reload_interval deve ser maior que zero ou None")

        fingerprint_before_load = _configuration_fingerprint(self.root)
        _, self._routes = _load_configurations(self.root)
        for endpoint in sorted(self._routes):
            self.logger.info("Endpoint registrado: %s", endpoint)
        self._fingerprint = _configuration_fingerprint(self.root)
        if fingerprint_before_load != self._fingerprint:
            self._fingerprint = fingerprint_before_load

        self._lock = Lock()
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._reload_interval = reload_interval
        if reload_interval is not None:
            self._thread = Thread(target=self._watch, name="mock-config-watcher", daemon=True)
            self._thread.start()

    def get_routes(self) -> dict[str, list[tuple[Path, dict[str, Any]]]]:
        with self._lock:
            return self._routes

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(self._reload_interval or 0, 1) + 1)

    def _watch(self) -> None:
        failed_fingerprint: tuple[tuple[str, str], ...] | None = None
        while not self._stop_event.wait(self._reload_interval):
            try:
                fingerprint = _configuration_fingerprint(self.root)
            except OSError as error:
                self.logger.warning(
                    "Não foi possível verificar os arquivos de configuração em %s: %s",
                    self.root,
                    error,
                )
                continue

            with self._lock:
                if fingerprint == self._fingerprint:
                    failed_fingerprint = None
                    continue
            if fingerprint == failed_fingerprint:
                continue

            try:
                _, routes = _load_configurations(self.root)
                if _configuration_fingerprint(self.root) != fingerprint:
                    continue
            except (OSError, ValueError) as error:
                failed_fingerprint = fingerprint
                self.logger.warning(
                    "Não foi possível carregar as configurações; mantendo a última "
                    "versão válida. %s",
                    error,
                )
                continue

            with self._lock:
                previous_endpoints = set(self._routes)
                current_endpoints = set(routes)
                self._routes = routes
                self._fingerprint = fingerprint
            failed_fingerprint = None
            for endpoint in sorted(current_endpoints - previous_endpoints):
                self.logger.info("Endpoint registrado: %s", endpoint)
            for endpoint in sorted(previous_endpoints - current_endpoints):
                self.logger.info("Endpoint removido: %s", endpoint)
            self.logger.info("Configurações recarregadas de %s", self.root)


def _match_rules(rules: list[dict[str, Any]], source: Any) -> dict[str, Any] | None:
    values: dict[str, Any] = {}
    for rule in rules:
        name = rule.get("name")
        actual = source.get(name)
        if actual is None:
            if rule.get("optional", False):
                continue
            return None

        if rule["type"] == "exact":
            if actual != str(rule.get("value", "")):
                return None
        else:
            pattern = rule.get("validation")
            if pattern is not None and re.fullmatch(pattern, str(actual)) is None:
                return None
        values[name] = actual
    return values


def _match_payload(rules: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not rules:
        return {}

    raw_body = request.get_data(cache=True, as_text=True)
    parsed_body: Any = None
    parsed = False
    values: dict[str, Any] = {}

    for rule in rules:
        if rule["type"] == "exact":
            if raw_body != str(rule.get("value", "")):
                if rule.get("optional", False):
                    continue
                return None
            values[rule["name"]] = raw_body
            continue

        if not parsed:
            try:
                parsed_body = json.loads(raw_body)
            except json.JSONDecodeError:
                parsed_body = None
            parsed = True

        if parsed_body is None:
            if rule.get("optional", False):
                continue
            return None
        try:
            matches = parse_jsonpath(rule["path"]).find(parsed_body)
        except Exception:
            matches = []
        if len(matches) != 1:
            if rule.get("optional", False):
                continue
            return None

        actual = matches[0].value
        pattern = rule.get("validation")
        if pattern is not None and re.fullmatch(pattern, str(actual)) is None:
            if rule.get("optional", False):
                continue
            return None
        values[rule["name"]] = actual

    return values


def _substitute(value: Any, variables: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _substitute(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, variables) for item in value]
    if not isinstance(value, str):
        return value

    def replace(match: re.Match[str]) -> str:
        current: Any = variables
        for part in match.group(1).split("."):
            if not isinstance(current, dict) or part not in current:
                return ""
            current = current[part]
        return str(current)

    return PLACEHOLDER.sub(replace, value)


def _spreadsheet_response(
    workbook_paths: tuple[Path, ...],
    data_root: Path,
    endpoint_path: str,
    logger: logging.Logger,
) -> tuple[bool, Response | None]:
    workbook_path = next((path for path in workbook_paths if path.is_file()), None)
    if workbook_path is None:
        return False, None

    try:
        mocks = pd.read_excel(workbook_path).fillna("")
        mocks.columns = mocks.columns.astype(str).str.strip()
        required_columns = {"EndPoint", "Metodo", "STATUS CODE", "Response"}
        missing_columns = required_columns - set(mocks.columns)
        if missing_columns:
            raise ValueError(f"Colunas ausentes: {', '.join(sorted(missing_columns))}")
        endpoint_rows = mocks[
            mocks["EndPoint"].astype(str).str.strip("/") == endpoint_path.strip("/")
        ]
    except Exception as error:
        logger.warning("Não foi possível carregar a planilha %s: %s", workbook_path, error)
        response = jsonify(error=f"Não foi possível carregar a planilha {workbook_path}: {error}")
        response.status_code = 500
        return True, response

    if endpoint_rows.empty:
        return False, None

    method = request.method.upper()
    body = request.get_json(silent=True)
    if body is None:
        body = {}

    for _, row in endpoint_rows.iterrows():
        if str(row["Metodo"]).strip().upper() != method:
            continue

        parameter = str(row.get("Parametro", "")).strip()
        expected_parameter = str(row.get("Valor Parametro", "")).strip()
        if parameter and request.args.get(parameter) != expected_parameter:
            continue

        expected_body = str(row.get("Request Body", "")).strip()
        if method in {"POST", "PUT"} and expected_body and json.loads(expected_body) != body:
            continue

        protocol = str(row.get("Protocolo", "HTTP"))
        response_content = str(row["Response"]).strip()
        if protocol.strip().upper() == "FILE":
            response_path = Path(response_content)
            if not response_path.is_absolute():
                response_path = data_root / response_path
            response_content = json.dumps(
                json.loads(response_path.read_text(encoding="utf-8")),
                ensure_ascii=False,
            )
        else:
            response_content = json.dumps(json.loads(response_content), ensure_ascii=False)

        return True, Response(
            response_content,
            status=int(row["STATUS CODE"]),
            mimetype="application/json",
        )

    response = jsonify(error="Mock nao encontrado")
    response.status_code = 404
    return True, response


def create_app(config_dir: str | Path = "./config", reload_interval: float | None = 1.0) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.logger.setLevel(logging.INFO)
    config_root = Path(config_dir).resolve()
    configurations = ConfigurationStore(config_root, reload_interval, app.logger)
    data_root = (Path(__file__).resolve().parent.parent / "data").resolve()
    workbook_paths = (config_root / "mock.xlsx", config_root / "Mocks.xlsx")

    app.extensions["mock_configuration_store"] = configurations

    def dispatch(endpoint_path: str = "") -> Response:
        endpoint = f"/{endpoint_path}" if endpoint_path else "/"
        try:
            spreadsheet_handled, spreadsheet_response = _spreadsheet_response(
                workbook_paths,
                data_root,
                endpoint_path,
                app.logger,
            )
        except Exception as error:
            app.logger.warning("Erro ao processar mock da planilha para %s: %s", endpoint, error)
            return jsonify(error=str(error)), 500
        if spreadsheet_handled:
            return spreadsheet_response

        routes = configurations.get_routes()
        request_configs = routes.get(endpoint)
        if request_configs is None:
            return jsonify(error="Endpoint não encontrado"), 404

        configured_methods = {item[1]["method"] for item in request_configs}
        allowed_methods = configured_methods | {"OPTIONS"}
        if "GET" in configured_methods:
            allowed_methods.add("HEAD")
        if request.method == "OPTIONS" and "OPTIONS" not in configured_methods:
            response = Response(status=204)
            response.headers["Allow"] = ", ".join(sorted(allowed_methods))
            return response
        if request.method not in configured_methods:
            response = jsonify(error="Método não permitido")
            response.status_code = 405
            response.headers["Allow"] = ", ".join(sorted(allowed_methods))
            return response

        for config_path, request_config in request_configs:
            if request.method != request_config["method"]:
                continue

            headers = _match_rules(request_config.get("headers", []), request.headers)
            if headers is None:
                continue
            parameters = _match_rules(request_config.get("parameters", []), request.args)
            if parameters is None:
                continue
            payload = _match_payload(request_config.get("payload", []))
            if payload is None:
                continue

            variables = {"parameters": parameters, "payload": payload, **headers}
            response_config = request_config["response"]
            if isinstance(response_config, str) and response_config.startswith("file://"):
                relative_path = _substitute(response_config[len("file://"):], variables)
                response_path = (data_root / relative_path).resolve()
                if not response_path.is_relative_to(data_root):
                    return jsonify(error="Caminho de arquivo de resposta inválido"), 400
                try:
                    data = response_path.read_bytes()
                except OSError:
                    return jsonify(error=f"Arquivo de resposta configurado não encontrado. {response_path}"), 404
                content_type = mimetypes.guess_type(response_path.name)[0] or "application/octet-stream"
                return Response(data, mimetype=content_type, status=request_config.get("status_code", 200))

            if not isinstance(response_config, dict):
                return jsonify(error="Configuração de resposta inválida"), 500
            status_code = response_config.get("status_code", request_config.get("status_code", 200))
            body = _substitute(response_config.get("body"), variables)
            response = jsonify(body)
            response.status_code = status_code
            for header in response_config.get("headers", []):
                response.headers[header["name"]] = _substitute(header.get("value", ""), variables)
            return response

        return jsonify(error="Nenhuma configuração corresponde à requisição"), 400

    app.add_url_rule(
        "/",
        "configured_mock_root",
        dispatch,
        methods=SUPPORTED_METHODS,
        provide_automatic_options=False,
    )
    app.add_url_rule(
        "/<path:endpoint_path>",
        "configured_mock_path",
        dispatch,
        methods=SUPPORTED_METHODS,
        provide_automatic_options=False,
    )

    return app


if __name__ == "__main__":
    create_app(reload_interval=10.0).run(host="0.0.0.0", port=5000, debug=False)