# MCP Demo Stack — Autenticação JWT + Gateway

Stack com dois serviços separados: uma **Fake API REST** (backend simulado) e um
**MCP Blackboard** (bridge MCP ↔ REST) com sessões JWT gerenciadas no Redis.

## Arquitetura

```
Cliente MCP (Claude / app)
        │
        │  X-App-Token: APP_TOKEN  ← protege o MCP
        ▼
  ┌──────────────────┐
  │  mcp-fake-api    │  :8000    ← Bridge MCP ↔ REST
  └──────┬─────┬─────┘
         │     │  jwt:<session_id>
         │     ▼
         │  ┌─────────┐
         │  │  Redis  │          ← JWT store por session_id
         │  └─────────┘
         │
         │  Bearer: JWT (emitido pela fake-api)
         ▼
  ┌──────────────┐
  │  fake-api    │  :9000 (interno) ← REST API simulada
  └──────────────┘
```

### Fluxo de autenticação

```
Claude → tool login(user, pass)
  → mcp-fake-api → POST /auth/login (fake-api)
  → recebe JWT
  → salva JWT no Redis[session_id]

Claude → tool listar_clientes()
  → mcp-fake-api → busca JWT no Redis[session_id]
  → GET /clients com Bearer JWT (fake-api)
  → retorna dados
```

### Dois níveis de proteção

| Nível | Header | Quem valida | Protege |
|-------|--------|-------------|---------|
| **APP_TOKEN** | `X-App-Token` / `Authorization: Bearer` | mcp-fake-api | Acesso ao MCP em si |
| **JWT de usuário** | `Authorization: Bearer` | fake-api | Dados e operações |

---

## Início rápido

```bash
cp .env.example .env
docker compose up -d --build
docker compose ps
```

---

## Testar a fake-api diretamente (porta 9000)

> Descomente `ports: - "9000:9000"` no docker-compose para expor a porta.

---

## Testar via MCP (porta 8000)

### Helper (cole uma vez no terminal)

```bash
mcpcall() {
  curl -s -X POST http://localhost:8000/mcp \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -H "X-App-Token: meu-app-token-secreto" \
    -H "Mcp-Session-Id: $SESSION" \
    -d "$1" \
  | grep "^data:" | sed 's/^data: //' | jq
}
```

### Passo 1 — criar sessão

```bash
SESSION=$(curl -si -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "X-App-Token: meu-app-token-secreto" \
  -d '{
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {
      "protocolVersion": "2024-11-05",
      "capabilities": {},
      "clientInfo": {"name": "curl-test", "version": "1.0"}
    }
  }' | grep -i "mcp-session-id" | awk '{print $2}' | tr -d '\r')

echo "Session: $SESSION"
```

### Passo 2 — listar tools

```bash
mcpcall '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
```

### Passo 3 — login

```bash
mcpcall '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"login","arguments":{"username":"admin","password":"admin123"}}}'
```

### Passo 4 — listar clientes

```bash
# Todos
mcpcall '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"listar_clientes","arguments":{}}}'

# Só ativos
mcpcall '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"listar_clientes","arguments":{"status":"ativo"}}}'
```

### Passo 5 — detalhe de um cliente

```bash
mcpcall '{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"detalhe_cliente","arguments":{"client_id":1}}}'
```

### Passo 6 — minha sessão

```bash
mcpcall '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"minha_sessao","arguments":{}}}'
```

### Passo 7 — logout

```bash
mcpcall '{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"logout","arguments":{}}}'
```

---

## Registrar no gateway MCPJungle

```bash
# Inicializar (só na primeira vez)
curl -s -X POST http://localhost:8080/init \
  -H "Content-Type: application/json" \
  -d '{"mode": "development"}' | jq

# Registrar o mcp-fake-api
curl -s -X POST http://localhost:8080/api/v0/servers \
  -H "Content-Type: application/json" \
  -d '{
    "name": "mcp-fake-api",
    "transport": "streamable_http",
    "url": "http://mcp-fake-api:8000/mcp",
    "bearer_token": "meu-app-token-secreto",
    "session_mode": "stateful"
  }' | jq

# Confirmar registro
curl -s http://localhost:8080/api/v0/servers | jq
```

---

## Testar o mcp-fake-api via gateway (porta 8080)

> Estes comandos validam o servidor já registrado no MCPJungle.
> O gateway injeta o `bearer_token` automaticamente — não é necessário enviar `X-App-Token`.

> **Nota:** o MCPJungle faz namespacing automático dos tools com o prefixo `{server-name}__`
> para evitar conflitos entre múltiplos servidores registrados.
> Exemplo: `login` → `mcp-fake-api__login`.

### Helper via gateway (cole uma vez no terminal)

```bash
# Gateway retorna JSON puro (sem SSE)
gwcall() {
  curl -s -X POST http://localhost:8080/mcp \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -H "Mcp-Session-Id: $GW_SESSION" \
    -d "$1" | jq
}
```

### Passo 1 — criar sessão via gateway

```bash
GW_SESSION=$(curl -si -X POST http://localhost:8080/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {
      "protocolVersion": "2024-11-05",
      "capabilities": {},
      "clientInfo": {"name": "gw-test", "version": "1.0"}
    }
  }' | grep -i "mcp-session-id" | awk '{print $2}' | tr -d '\r')

echo "Gateway Session: $GW_SESSION"
```

### Passo 2 — listar tools expostas pelo gateway

```bash
gwcall '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
```

### Passo 3 — login

```bash
gwcall '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"mcp-fake-api__login","arguments":{"username":"admin","password":"admin123"}}}'
```

### Passo 4 — listar clientes

```bash
# Todos
gwcall '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"mcp-fake-api__listar_clientes","arguments":{}}}'

# Só ativos
gwcall '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"mcp-fake-api__listar_clientes","arguments":{"status":"ativo"}}}'
```

### Passo 5 — detalhe de cliente

```bash
gwcall '{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"mcp-fake-api__detalhe_cliente","arguments":{"client_id":2}}}'
```

### Passo 6 — minha sessão

```bash
gwcall '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"mcp-fake-api__minha_sessao","arguments":{}}}'
```

### Passo 7 — logout

```bash
gwcall '{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"mcp-fake-api__logout","arguments":{}}}'
```

### Testes de segurança via gateway

```bash
# Tool protegida sem login (sessão nova sem JWT no Redis)
gwcall '{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"mcp-fake-api__listar_clientes","arguments":{}}}'

# Credenciais erradas
gwcall '{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"mcp-fake-api__login","arguments":{"username":"admin","password":"errada"}}}'
```

---

## Variáveis de ambiente

| Variável | Padrão | Serviço | Descrição |
|----------|--------|---------|-----------|
| `APP_TOKEN` | `meu-app-token-secreto` | mcp-blackboard | Token de acesso ao MCP |
| `JWT_TTL` | `3600` | ambos | Validade do JWT em segundos |
| `FAKE_API_JWT_SECRET` | `fake-api-jwt-secret` | fake-api | Segredo para assinar JWTs |
| `REDIS_URL` | `redis://redis:6379/0` | mcp-blackboard | URL do Redis |
| `FAKE_API_URL` | `http://fake-api:9000` | mcp-blackboard | URL interna da fake-api |
| `GATEWAY_JWT_SECRET` | — | mcp-gateway | Segredo do MCPJungle |
| `GATEWAY_ADMIN_USER` | `admin` | mcp-gateway | Admin do gateway |
| `GATEWAY_ADMIN_PASSWORD` | — | mcp-gateway | Senha do admin |

---

## Tools MCP disponíveis

| Tool | Auth necessária | Descrição |
|------|----------------|-----------|
| `login` | ❌ | Autentica na fake-api e armazena JWT na sessão |
| `logout` | ❌ | Remove JWT da sessão (Redis) |
| `minha_sessao` | ✅ | Info da sessão atual (via fake-api /auth/me) |
| `listar_clientes` | ✅ | Lista clientes com filtro de status |
| `detalhe_cliente` | ✅ | Detalhes de um cliente por ID |

---

## Usuários disponíveis (fake-api)

| Username | Senha | Role |
|----------|-------|------|
| `admin` | `admin123` | admin |
| `marcelo` | `senha456` | user |
| `ana` | `ana789` | user |
