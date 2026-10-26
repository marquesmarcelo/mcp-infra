"""Montagem do servidor: MCP em /mcp, sondas em /health e /ready.

Autenticação é bearer estático, como o zabbix-mcp deste repo: o gateway
guarda o token e é ele quem sabe qual usuário está por trás. Este servidor
autentica o gateway, não o usuário final — a identidade individual e a
auditoria por chamada ficam no ContextForge.
"""
from __future__ import annotations

import contextlib
import hmac
import json
import logging
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .client import build as build_client
from .client.base import GLPIBackend
from .config import Settings
from .tools import registry

log = logging.getLogger(__name__)

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

INSTRUCTIONS = """\
Acesso ao GLPI (ITSM e inventário). Use para consultar chamados, ativos,
usuários, entidades e a base de conhecimento.

Duas dicas que evitam a maior parte dos erros:
* Antes de filtrar por um campo que não está nos atalhos, chame
  field_catalog_list para descobrir o nome aceito naquele itemtype.
* Busca vazia geralmente é escopo, não filtro errado: session_info_get
  mostra em que entidade e perfil este servidor está conectado.
"""


class BearerAuth:
    """Middleware ASGI puro.

    Não é BaseHTTPMiddleware de propósito: aquele bufferiza a resposta e
    atrapalha o streaming do transporte MCP. Aqui só o cabeçalho é lido, e o
    resto do request passa intocado.
    """

    def __init__(self, app: Any, token: str, exempt: tuple[str, ...] = ("/health", "/ready")):
        self.app = app
        self.token = token
        self.exempt = exempt

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not self.token or scope.get("path", "") in self.exempt:
            await self.app(scope, receive, send)
            return

        header = ""
        for key, value in scope.get("headers") or []:
            if key == b"authorization":
                header = value.decode("latin-1")
                break

        prefix, _, presented = header.partition(" ")
        # compare_digest para não vazar o token por diferença de tempo.
        if prefix.lower() != "bearer" or not hmac.compare_digest(presented.strip(), self.token):
            await _deny(send)
            return
        await self.app(scope, receive, send)


async def _deny(send: Any) -> None:
    body = json.dumps({"error": "unauthorized"}).encode()
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b'Bearer realm="glpi-mcp"'),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class Probe:
    """Cache curto do ping ao GLPI.

    O /ready é consultado pelo kubelet a cada poucos segundos; sem cache
    viraria uma sessão nova no GLPI a cada sonda.
    """

    def __init__(self, backend: GLPIBackend, ttl: float = 20.0):
        self.backend = backend
        self.ttl = ttl
        self._at = 0.0
        self._result: dict[str, Any] = {}
        self._error = ""

    async def check(self) -> tuple[bool, dict[str, Any]]:
        now = time.monotonic()
        if (self._result or self._error) and now - self._at < self.ttl:
            return (not self._error), (self._result or {"error": self._error})
        self._at = now
        try:
            self._result = await self.backend.ping()
            self._error = ""
            return True, self._result
        except Exception as exc:  # noqa: BLE001 - a sonda reporta, não estoura
            self._error = str(exc)
            self._result = {}
            return False, {"error": self._error}


def _transport_security(settings: Settings) -> TransportSecuritySettings:
    """Proteção contra DNS rebinding — sempre explícita.

    Deixar isto em None faz o SDK decidir pelo endereço de bind: com
    127.0.0.1 ele liga a proteção sozinho e passa a aceitar apenas Host
    `localhost`/`127.0.0.1`. O gateway chega com `Host: glpi-mcp:8080`, e a
    resposta vira 421 Misdirected Request — falha confusa, que depende de uma
    variável que ninguém associaria a isso. Por isso a decisão é declarada
    aqui, e não herdada do bind.

    Sem GLPI_MCP_ALLOWED_HOSTS a proteção fica desligada: este servidor não é
    alcançável por navegador (é o vetor que a proteção cobre) e vive numa
    rede fechada onde só o gateway fala com ele. Quem publicar de outro jeito
    define a lista e liga a checagem.
    """
    if not settings.allowed_hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(settings.allowed_hosts),
        allowed_origins=[f"{scheme}://{host}"
                         for host in settings.allowed_hosts
                         for scheme in ("http", "https")],
    )


def build(settings: Settings) -> tuple[Any, GLPIBackend, dict[str, list[str]]]:
    """Monta o app ASGI. Devolve também o backend e o que foi registrado."""
    backend = build_client(settings)
    mcp = MCPServer(
        name="glpi",
        instructions=INSTRUCTIONS,
        version=__version__,
        log_level=settings.log_level if settings.log_level in LOG_LEVELS else "INFO",
    )
    registered = registry.register(mcp, backend, settings)
    probe = Probe(backend)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        """Vivacidade: responde sem tocar no GLPI."""
        return JSONResponse({
            "status": "healthy",
            "service": "glpi-mcp-server",
            "version": __version__,
            "flavor": backend.flavor,
            "read_only": settings.read_only,
            "tools": {kind: len(names) for kind, names in registered.items()},
        })

    @mcp.custom_route("/ready", methods=["GET"])
    async def ready(_: Request) -> JSONResponse:
        """Prontidão: só fica pronto quando o GLPI responde de fato."""
        ok, detail = await probe.check()
        return JSONResponse(
            {"status": "ready" if ok else "unready", "glpi": detail},
            status_code=200 if ok else 503,
        )

    inner: Starlette = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        # JSON puro em vez de SSE: o gateway faz request/response, não
        # mantém stream aberto, e resposta JSON evita o descompasso de
        # notificação fora da spec que já apareceu com o wazuh-mcp.
        json_response=True,
        # Sem estado de sessão: o gateway pode reabrir conexão a qualquer
        # momento e o servidor roda com mais de um worker.
        stateless_http=True,
        host=settings.host,
        transport_security=_transport_security(settings),
    )

    # O lifespan do SDK sobe o session manager do transporte; o nosso precisa
    # rodar por dentro dele para fechar o cliente HTTP no shutdown.
    upstream = inner.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        async with upstream(app):
            try:
                yield
            finally:
                await backend.aclose()

    inner.router.lifespan_context = lifespan

    app = BearerAuth(inner, settings.auth_token)
    if not settings.auth_token:
        log.warning(
            "GLPI_MCP_TOKEN não definido: /mcp está aberto para qualquer um que "
            "alcance a porta. Só aceitável se a rede for realmente fechada."
        )
    return app, backend, registered
