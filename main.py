from fastapi import FastAPI, Request, Response
import pandas as pd
import json, io, requests

# Desativa os avisos chatos de SSL no terminal (opcional)
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = FastAPI()
SHEET_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vRe_7PMdXDKERsX5Q5PZ-uzU8f_8g0EHCRCTPWsXfGIaotgBY_ErRDc6aX2aSM5PCkuxLAxB07govyz/pub?output=csv"


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def dynamic_mock(path: str, request: Request):
    try:
        # verify=False resolve o erro de HTTPSConnectionPool/SSL
        res = requests.get(SHEET_URL, verify=False)
        df = pd.read_csv(io.StringIO(res.text), on_bad_lines='skip').fillna("")
        df.columns = df.columns.str.strip()

        method = request.method.upper()
        body_in = await request.json() if method in ["POST", "PUT"] else {}

        for _, row in df.iterrows():
            if str(row['EndPoint']).strip("/") == path.strip("/") and str(row['Metodo']).upper() == method:
                p_body = str(row.get('Request Body', ""))

                if method == "GET" or (not p_body or json.loads(p_body) == body_in):
                    return Response(
                        content=str(row['Response']),
                        status_code=int(row['STATUS CODE']),
                        media_type="application/json"
                    )
    except Exception as e:
        return Response(content=f'{{"error": "{str(e)}"}}', status_code=500)

    return Response(content='{"error": "Mock nao encontrado"}', status_code=404)