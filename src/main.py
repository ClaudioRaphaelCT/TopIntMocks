from pathlib import Path
import json
import pandas as pd
from fastapi import FastAPI, Request, Response

app = FastAPI()

ROOT_DIR = Path(__file__).resolve().parent.parent
MOCK_FILE = ROOT_DIR / "config" / "Mocks.xlsx"
DATA_DIR = ROOT_DIR / "data"


def get_response(protocolo: str, valor: str) -> str:
    valor = valor.strip()
    if protocolo.strip().upper() == "FILE":
        caminho = Path(valor) if Path(valor).is_absolute() else DATA_DIR / valor
        return json.dumps(json.loads(caminho.read_text(encoding="utf-8")), ensure_ascii=False)
    return json.dumps(json.loads(valor), ensure_ascii=False)


def match_row(row, method: str, path: str, query_params, body_in: dict) -> bool:
    if str(row["EndPoint"]).strip("/") != path.strip("/"):
        return False
    if str(row["Metodo"]).strip().upper() != method:
        return False

    param = str(row.get("Parametro", "")).strip()
    if param and query_params.get(param) != str(row.get("Valor Parametro", "")).strip():
        return False

    req_body = str(row.get("Request Body", "")).strip()
    if method in ("POST", "PUT") and req_body and json.loads(req_body) != body_in:
        return False

    return True


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def dynamic_mock(path: str, request: Request):
    try:
        df = pd.read_excel(MOCK_FILE).fillna("")
        df.columns = df.columns.str.strip()

        method = request.method.upper()
        body_in = await request.json() if method in ("POST", "PUT") else {}

        for _, row in df.iterrows():
            if match_row(row, method, path, request.query_params, body_in):
                return Response(
                    content=get_response(str(row.get("Protocolo", "HTTP")), str(row["Response"])),
                    status_code=int(row["STATUS CODE"]),
                    media_type="application/json",
                )

        return Response(content='{"error": "Mock nao encontrado"}', status_code=404, media_type="application/json")
    except Exception as e:
        return Response(content=json.dumps({"error": str(e)}), status_code=500, media_type="application/json")
