import json
import mimetypes
import re
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, request
from jsonpath_ng.ext import parse as parse_jsonpath


PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")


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
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Não foi possível ler {config_path}: {error}") from error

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


def create_app(config_dir: str | Path = "./config") -> Flask:
    app = Flask(__name__)
    config_root, routes = _load_configurations(Path(config_dir))
    data_root = (Path(__file__).resolve().parent / "data").resolve()

    for index, (endpoint, request_configs) in enumerate(routes.items()):
        methods = sorted({item[1]["method"] for item in request_configs})

        def handler(configs: list[tuple[Path, dict[str, Any]]] = request_configs) -> Response:
            for config_path, request_config in configs:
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
                status_code = request_config.get("status_code", 200)
                body = _substitute(response_config.get("body"), variables)
                response = jsonify(body)
                response.status_code = status_code
                for header in response_config.get("headers", []):
                    response.headers[header["name"]] = _substitute(header.get("value", ""), variables)
                return response

            return jsonify(error="Nenhuma configuração corresponde à requisição"), 400

        app.add_url_rule(endpoint, f"configured_mock_{index}", handler, methods=methods)

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=5000, debug=False)