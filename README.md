# Mock Point

Servidor HTTP que cria endpoints a partir de arquivos JSON.

## Executar

```bash
python -m pip install -r requirements.txt
python src/app.py
```

Por padrão, o servidor lê os arquivos `*.json` da pasta `./config` e escuta em `http://localhost:5000`. Para usar outra pasta, importe `create_app` e passe seu caminho:

```python
from src.app import create_app

app = create_app("./minhas-configuracoes")
app.run(port=5000)
```

## Executar em container

Com Docker Compose, construa e inicie o serviço na raiz do projeto:

```bash
docker compose up --build
```

O serviço fica disponível em `http://localhost:5000`. O Compose publica a porta interna `5000` e monta as pastas locais como somente leitura:

- `./config` em `/app/config`, com os arquivos de configuração dos endpoints.
- `./data` em `/app/data`, com os arquivos usados nas respostas `file://`.

Para publicar em outra porta, defina `MOCK_PORT`. No PowerShell:

```powershell
$env:MOCK_PORT = "8080"
docker compose up --build
```

No Bash ou WSL, use `MOCK_PORT=8080 docker compose up --build`. Encerre o serviço com `docker compose down`.

O `Dockerfile` também copia `config/` e `data/` para a imagem; os volumes do Compose fazem com que os arquivos locais sejam usados durante a execução. O app verifica mudanças nos arquivos `*.json` de configuração a cada segundo e atualiza os endpoints sem reiniciar o serviço, incluindo arquivos adicionados ou removidos. Se um arquivo alterado estiver inválido, a última configuração válida continua ativa até que o JSON seja corrigido. Os arquivos de resposta são lidos a cada requisição e podem ser atualizados em `data/` sem reconstruir a imagem.

Cada arquivo define um `endpoint` e uma lista de `requests`. As regras aceitam `type: "exact"` para comparação literal ou `type: "variable"` com regex opcional. A ausência de `optional` significa que a regra é obrigatória. Parâmetros vêm da query string; regras `exact` de payload comparam o corpo bruto, e variáveis de payload aceitam `model: "json"` e um caminho JSONPath que deve encontrar exatamente um valor.

Se existir `config/mock.xlsx` ou o arquivo legado `config/Mocks.xlsx`, os endpoints definidos nele têm prioridade sobre os endpoints JSON correspondentes. A planilha precisa das colunas `EndPoint`, `Metodo`, `STATUS CODE` e `Response`; também pode usar `Parametro`, `Valor Parametro`, `Request Body` e `Protocolo`. Caminhos que não estejam declarados na planilha continuam sendo resolvidos pelos arquivos JSON. Sem a planilha, o app usa normalmente os JSONs.

Placeholders podem referenciar valores capturados, por exemplo `${Authorization}`, `${parameters.kind}` e `${payload.mock_type}`. Uma resposta `file://` é lida relativamente à pasta `data` na raiz do projeto, independentemente do diretório de execução. Por exemplo, `file://./response-pagina_${parameters.pagina}.json` procura o arquivo `data/response-pagina_1.json` quando `pagina=1`. Caminhos que escapem da pasta `data` são rejeitados. Se várias regras do mesmo método e endpoint existirem, a primeira que corresponder será usada.

Execute os testes com `python -m unittest discover -s tests`.

O intervalo pode ser alterado ao criar a aplicação, por exemplo `create_app("./config", reload_interval=2)`. Use `reload_interval=None` para desabilitar a verificação periódica.