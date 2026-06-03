"""
MCP Fake API — bridge entre clientes MCP e a fake-api REST.

Fluxo:
  1. `login`           → chama POST /auth/login na fake-api, armazena JWT no Redis
  2. tools protegidas  → recupera JWT do Redis, chama a fake-api com Bearer token
  3. `logout`          → remove JWT do Redis
"""

import os
import hmac
from contextvars import ContextVar
from typing import Callable

import httpx
import redis.asyncio as aioredis
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------
APP_TOKEN    = os.environ.get("APP_TOKEN", "meu-app-token-secreto")
REDIS_URL    = os.environ.get("REDIS_URL", "redis://redis:6379/0")
FAKE_API_URL = os.environ.get("FAKE_API_URL", "http://fake-api:9000")
JWT_TTL      = int(os.environ.get("JWT_TTL", "3600"))

_current_session_id: ContextVar[str] = ContextVar("mcp_session_id", default="")


# ---------------------------------------------------------------------------
# Auth Store (Redis)
# ---------------------------------------------------------------------------
class AuthStore:
    def __init__(self):
        self._redis: aioredis.Redis | None = None

    async def _conn(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = await aioredis.from_url(REDIS_URL, decode_responses=True)
        return self._redis

    async def save(self, session_id: str, token: str) -> None:
        r = await self._conn()
        await r.setex(f"jwt:{session_id}", JWT_TTL, token)

    async def get(self, session_id: str) -> str | None:
        r = await self._conn()
        return await r.get(f"jwt:{session_id}")

    async def delete(self, session_id: str) -> None:
        r = await self._conn()
        await r.delete(f"jwt:{session_id}")


auth_store = AuthStore()


# ---------------------------------------------------------------------------
# FastMCP
# ---------------------------------------------------------------------------
mcp = FastMCP(
    "mcp-fake-api",
    instructions=(
        "Bridge entre clientes MCP e a API REST. "
        "Use 'login' antes de qualquer outra tool. "
        "Após o login as demais tools funcionam automaticamente para a sessão."
    ),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _session_id(ctx: Context) -> str:
    sid = _current_session_id.get()
    if not sid:
        sid = getattr(ctx, "client_id", None)
    return sid or "default-session"


async def _get_token(ctx: Context) -> str:
    token = await auth_store.get(_session_id(ctx))
    if not token:
        raise ValueError("Sessão não autenticada. Use a tool 'login' primeiro.")
    return token


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool()
async def login(username: str, password: str, ctx: Context) -> str:
    """
    Autentica na API e armazena o token JWT para esta sessão.

    Args:
        username: Nome do usuário
        password: Senha do usuário
    """
    async with httpx.AsyncClient(base_url=FAKE_API_URL) as client:
        resp = await client.post("/auth/login", json={"username": username, "password": password})

    if resp.status_code == 401:
        return "Credenciais inválidas."
    if resp.status_code != 200:
        return f"Erro na API ({resp.status_code}): {resp.text}"

    data = resp.json()
    sid  = _session_id(ctx)
    await auth_store.save(sid, data["access_token"])

    return (
        f"Login realizado com sucesso!\n"
        f"Usuário  : {data['username']}\n"
        f"Role     : {data['role']}\n"
        f"Sessão   : {sid}\n"
        f"Expira em: {data['expires_in'] // 60} minutos"
    )


@mcp.tool()
async def logout(ctx: Context) -> str:
    """Encerra a sessão e invalida o token JWT."""
    await auth_store.delete(_session_id(ctx))
    return "Logout realizado. Sessão encerrada."


@mcp.tool()
async def minha_sessao(ctx: Context) -> str:
    """Retorna informações da sessão autenticada atual."""
    token = await _get_token(ctx)
    async with httpx.AsyncClient(base_url=FAKE_API_URL) as client:
        resp = await client.get("/auth/me", headers=_auth_headers(token))

    if resp.status_code == 401:
        return "Sessão expirada. Faça login novamente."
    if resp.status_code != 200:
        return f"Erro na API ({resp.status_code}): {resp.text}"

    data = resp.json()
    return (
        f"Sessão ativa\n"
        f"Usuário  : {data['username']}\n"
        f"Nome     : {data['name']}\n"
        f"Role     : {data['role']}\n"
        f"Expira em: {data['expires_in'] // 60}m {data['expires_in'] % 60}s"
    )


@mcp.tool()
async def listar_clientes(ctx: Context, status: str | None = None) -> str:
    """
    Lista clientes cadastrados. Requer autenticação.

    Args:
        status: Filtro opcional — 'ativo' ou 'inativo'
    """
    token = await _get_token(ctx)
    params = {"status": status} if status else {}
    async with httpx.AsyncClient(base_url=FAKE_API_URL) as client:
        resp = await client.get("/clients", headers=_auth_headers(token), params=params)

    if resp.status_code == 401:
        return "Sessão expirada. Faça login novamente."
    if resp.status_code != 200:
        return f"Erro na API ({resp.status_code}): {resp.text}"

    data    = resp.json()
    clients = data["data"]
    if not clients:
        filtro = f" com status='{status}'" if status else ""
        return f"Nenhum cliente encontrado{filtro}."

    linhas = [f"{'ID':<4} {'Nome':<25} {'CNPJ':<22} {'Status':<8} {'Email'}", "-" * 80]
    linhas += [f"{c['id']:<4} {c['nome']:<25} {c['cnpj']:<22} {c['status']:<8} {c['email']}" for c in clients]
    return "\n".join(linhas) + f"\n\nTotal: {data['total']} cliente(s)"


@mcp.tool()
async def detalhe_cliente(client_id: int, ctx: Context) -> str:
    """
    Retorna os detalhes de um cliente específico. Requer autenticação.

    Args:
        client_id: ID do cliente
    """
    token = await _get_token(ctx)
    async with httpx.AsyncClient(base_url=FAKE_API_URL) as client:
        resp = await client.get(f"/clients/{client_id}", headers=_auth_headers(token))

    if resp.status_code == 401:
        return "Sessão expirada. Faça login novamente."
    if resp.status_code == 404:
        return f"Cliente {client_id} não encontrado."
    if resp.status_code != 200:
        return f"Erro na API ({resp.status_code}): {resp.text}"

    c = resp.json()
    return (
        f"ID     : {c['id']}\n"
        f"Nome   : {c['nome']}\n"
        f"CNPJ   : {c['cnpj']}\n"
        f"Status : {c['status']}\n"
        f"Email  : {c['email']}"
    )


# ---------------------------------------------------------------------------
# ASGI middleware puro — não bufferiza body, compatível com streaming MCP
# ---------------------------------------------------------------------------
def _extract_token(headers: list[tuple[bytes, bytes]]) -> str:
    """Extrai APP_TOKEN de X-App-Token ou Authorization: Bearer."""
    token = ""
    for name, value in headers:
        key = name.lower()
        if key == b"x-app-token":
            token = value.decode()
            break
        if key == b"authorization":
            val = value.decode()
            if val.startswith("Bearer "):
                token = val[len("Bearer "):]
    return token


def _get_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    for k, v in headers:
        if k.lower() == name:
            return v.decode()
    return ""


def _set_header(scope: dict, name: bytes, value: str) -> None:
    headers = list(scope["headers"])
    headers = [(k, v) for k, v in headers if k.lower() != name]
    headers.append((name, value.encode()))
    scope["headers"] = headers


class MCPGatewayMiddleware:
    """
    ASGI middleware puro que:
    - Valida APP_TOKEN (X-App-Token ou Authorization: Bearer)
    - Garante Accept: application/json, text/event-stream
    - Captura Mcp-Session-Id no ContextVar
    - Responde /health sem autenticação
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope.get("path", "")

            # Health check — sem autenticação
            if path == "/health":
                response = JSONResponse({"status": "ok", "service": "mcp-fake-api"})
                await response(scope, receive, send)
                return

            headers = scope.get("headers", [])

            # Valida APP_TOKEN
            token = _extract_token(headers)
            if not token or not hmac.compare_digest(token, APP_TOKEN):
                response = JSONResponse({"error": "Token inválido ou ausente"}, status_code=401)
                await response(scope, receive, send)
                return

            # Garante Accept correto para FastMCP
            accept = _get_header(headers, b"accept")
            if "application/json" not in accept or "text/event-stream" not in accept:
                new_accept = "application/json, text/event-stream"
                _set_header(scope, b"accept", (accept + ", " + new_accept) if accept else new_accept)

            # Captura Mcp-Session-Id no ContextVar
            sid   = _get_header(headers, b"mcp-session-id")
            token_ctx = _current_session_id.set(sid)
            try:
                await self.app(scope, receive, send)
            finally:
                _current_session_id.reset(token_ctx)
        else:
            await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# App ASGI
# ---------------------------------------------------------------------------
app = mcp.streamable_http_app()

# Desabilita DNS rebinding protection (Host header interno do Docker)
mcp.session_manager.security_settings = TransportSecuritySettings(
    enable_dns_rebinding_protection=False
)

# Middleware puro — não interfere com streaming
app = MCPGatewayMiddleware(app)
