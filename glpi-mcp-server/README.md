# glpi-mcp-server

MCP server para o [GLPI](https://glpi-project.org): chamados, inventário,
usuários/entidades e base de conhecimento. Escrito para viver atrás do
gateway do [mcp-infra](../README.md), junto com os servers de Zabbix, Wazuh e
Rancher.

* Transporte **streamable HTTP** em `/mcp`, autenticado por bearer estático.
* Fala com as **duas gerações da API** do GLPI — 10.x (`/apirest.php`) e
  11.x (`/api.php/v2`) — escolhidas por configuração.
* **Somente leitura por padrão.** As tools de escrita não são registradas
  enquanto `GLPI_MCP_READ_ONLY=true` — com uma exceção opcional e nomeada
  para abrir chamado (`GLPI_MCP_ALLOW_TICKET_CREATE`).

## Configuração

| Variável | Padrão | Para que serve |
|---|---|---|
| `GLPI_URL` | — | Base do GLPI, com esquema. Obrigatória. |
| `GLPI_API_FLAVOR` | `auto` | `10`/`v1`/`legacy` ou `11`/`v2`/`hl`. Em `auto`, deduz pela credencial presente. |
| `GLPI_VERIFY_SSL` | `true` | `true`, `false` ou caminho de um CA bundle. |
| `GLPI_TIMEOUT` | `30` | Segundos por request ao GLPI. |
| **GLPI 10** | | |
| `GLPI_APP_TOKEN` | — | App-Token, de Configurar → Geral → API. |
| `GLPI_USER_TOKEN` | — | Token do usuário de serviço. |
| `GLPI_USERNAME` / `GLPI_PASSWORD` | — | Alternativa ao user token (Basic). |
| **GLPI 11** | | |
| `GLPI_OAUTH_CLIENT_ID` / `GLPI_OAUTH_CLIENT_SECRET` | — | Client OAuth2 cadastrado no GLPI. |
| `GLPI_OAUTH_USER` / `GLPI_OAUTH_PASSWORD` | — | Se definidos, usa grant `password`; senão, `client_credentials`. |
| `GLPI_OAUTH_SCOPES` | `api` | Escopos pedidos no token. |
| `GLPI_HL_API_VERSION` | `v2` | Segmento de versão na URL. |
| `GLPI_HL_ROUTES` | `{}` | JSON `{"Itemtype": "Namespace"}` para tipos que o OpenAPI da instância não revela. |
| **Postura** | | |
| `GLPI_MCP_READ_ONLY` | `true` | `false` registra as tools de escrita. |
| `GLPI_MCP_ALLOW_TICKET_CREATE` | `false` | Exceção nomeada: mantém `ticket_create` disponível mesmo em somente-leitura. |
| `GLPI_MCP_ALLOW_DELETE` | `false` | Segunda trava, exclusiva de `item_delete`. |
| `GLPI_MAX_LIMIT` / `GLPI_DEFAULT_LIMIT` | `200` / `25` | Teto e padrão de linhas por busca. |
| **Transporte** | | |
| `MCP_HOST` / `MCP_PORT` | `0.0.0.0` / `8080` | Bind do servidor. |
| `GLPI_MCP_TOKEN` | — | Bearer exigido em `/mcp`. Vazio deixa a porta aberta. |
| `GLPI_MCP_ALLOWED_HOSTS` | — | Lista separada por vírgula. Preenchida, liga a checagem de Host/Origin. |
| `LOG_LEVEL` | `INFO` | |

O usuário de serviço no GLPI deve ter o perfil mínimo necessário. Em modo
somente-leitura, um perfil de observador basta — a trava do servidor não
substitui a permissão do lado do GLPI.

## Rodando

```bash
docker build -t glpi-mcp-server:local .
docker run --rm -p 8080:8080 \
  -e GLPI_URL=https://glpi.example.br \
  -e GLPI_APP_TOKEN=... -e GLPI_USER_TOKEN=... \
  -e GLPI_MCP_TOKEN=$(openssl rand -hex 32) \
  glpi-mcp-server:local
```

Sondas: `/health` responde sem tocar no GLPI (vivacidade); `/ready` só
devolve 200 quando o GLPI responde de fato (prontidão). Nenhuma das duas
exige o bearer.

## Tools

Leitura, sempre registradas:

| Tool | O que faz |
|---|---|
| `ticket_search` | Busca chamados. Atalhos para status, prioridade e janela de abertura. |
| `ticket_get` | Lê um chamado; opcionalmente com a linha do tempo inteira. |
| `ticket_timeline_list` | Acompanhamentos, tarefas, soluções ou validações de um chamado. |
| `itil_search` | Problemas e mudanças. |
| `asset_search` / `asset_get` | Inventário — por nome ou número de série. |
| `user_search` / `user_get` | Usuários. |
| `group_list` / `entity_list` | Grupos e a árvore de entidades. |
| `kb_search` / `kb_get` | Base de conhecimento. |
| `field_catalog_list` | Campos consultáveis de um itemtype — é daqui que saem os nomes usados em `criteria`. |
| `item_search` / `item_get` | Qualquer outro itemtype (Contract, Supplier, Location…). |
| `session_info_get` | Com que usuário, perfil e entidade o servidor está falando. |

Abertura de chamado, com `GLPI_MCP_ALLOW_TICKET_CREATE=true` **ou**
`GLPI_MCP_READ_ONLY=false`:

| Tool | O que faz |
|---|---|
| `ticket_create` | Abre chamado. Cria registro novo — não altera nem apaga nada, e é por isso que sobrevive ao modo somente-leitura. |

Demais escritas, só com `GLPI_MCP_READ_ONLY=false`:

| Tool | O que faz |
|---|---|
| `ticket_update` | Altera campos de chamado existente. |
| `ticket_followup_add` / `ticket_task_add` / `ticket_solution_add` | Alimenta a linha do tempo. Registrar a solução é o que encerra o chamado. |
| `ticket_assign` | Atribui a técnico, grupo ou fornecedor. |
| `asset_update`, `item_create`, `item_update` | Escrita genérica. |
| `item_delete` | Exige também `GLPI_MCP_ALLOW_DELETE=true`. |

### Filtrar por um campo que não tem atalho

Os nomes de campo variam por itemtype, por idioma da instalação e por plugin
instalado. Em vez de chutar, pergunte:

```
field_catalog_list(itemtype="Ticket", contains="tecnico")
ticket_search(criteria=[{"field": "users_id_tech", "op": "equals", "value": 42}])
```

Operadores: `equals`, `notequals`, `contains`, `beginswith`, `endswith`,
`lessthan`, `morethan`, `under`, `notunder`, `isnull`, `isnotnull`. O campo
`link` de cada critério aceita `AND` (padrão) ou `OR`. `under`/`notunder`
existem só na API do GLPI 10.

## Testes

```bash
docker build -t glpi-mcp-server:local .
docker build -f Dockerfile.test -t glpi-mcp-test:local .
docker run --rm --network none -v "$PWD":/src:ro -w /src glpi-mcp-test:local -q
```

Nenhum teste toca a rede: o GLPI é simulado por `httpx.MockTransport`. O que
está coberto é o que não dá para verificar sem uma instância real —
tradução de critério para os dois dialetos, rotulagem da resposta,
reabertura de sessão expirada, e o gate que esconde as tools de escrita.
