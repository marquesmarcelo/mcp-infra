"""Fixtures: um GLPI de mentira, servido por httpx.MockTransport.

Nenhum teste toca a rede. O objetivo é travar o comportamento que a gente não
consegue verificar contra a instância real daqui: tradução de critério,
rotulagem de resposta, reabertura de sessão e o gate de read-only.
"""
from __future__ import annotations

import json
from typing import Any, Callable

import httpx
import pytest

from glpi_mcp.config import HL, LEGACY, Settings


def make_settings(**over: Any) -> Settings:
    base: dict[str, Any] = dict(
        url="https://glpi.test",
        flavor=LEGACY,
        verify_ssl=True,
        timeout=5.0,
        app_token="APP",
        user_token="USER",
        username="",
        password="",
        oauth_client_id="",
        oauth_client_secret="",
        oauth_scopes="api",
        oauth_user="",
        oauth_password="",
        hl_api_version="v2",
        hl_routes_override={},
        read_only=True,
        allow_delete=False,
        allow_ticket_create=False,
        host="127.0.0.1",
        port=8080,
        auth_token="tok",
        allowed_hosts=(),
        log_level="WARNING",
        default_limit=25,
        max_limit=200,
        warnings=(),
    )
    base.update(over)
    return Settings(**base)


def hl_settings(**over: Any) -> Settings:
    return make_settings(
        flavor=HL, app_token="", user_token="",
        oauth_client_id="cid", oauth_client_secret="csec", **over,
    )


class Recorder:
    """Guarda os requests para o teste inspecionar depois."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def last(self) -> httpx.Request:
        assert self.requests, "nenhum request foi feito"
        return self.requests[-1]

    def count(self, path: str) -> int:
        return sum(1 for r in self.requests if r.url.path == path)

    def find(self, suffix: str) -> httpx.Request:
        """Último request cujo path termina em `suffix`.

        `last()` não serve para inspecionar uma busca: a rotulagem da
        resposta consulta listSearchOptions DEPOIS da busca, então o último
        request é o catálogo, não a consulta.
        """
        for request in reversed(self.requests):
            if request.url.path.endswith(suffix):
                return request
        raise AssertionError(f"nenhum request para {suffix}: {[r.url.path for r in self.requests]}")


def attach(client: Any, handler: Callable[[httpx.Request], httpx.Response]) -> Recorder:
    """Pluga o transporte falso no cliente e devolve o gravador."""
    rec = Recorder()

    def wrapped(request: httpx.Request) -> httpx.Response:
        rec.requests.append(request)
        return handler(request)

    client._http = httpx.AsyncClient(
        transport=httpx.MockTransport(wrapped),
        base_url=client.s.url,
        headers={"User-Agent": "glpi-mcp-server"},
    )
    return rec


def jr(payload: Any, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        content=json.dumps(payload).encode(),
        headers={"content-type": "application/json", **(headers or {})},
    )


def with_session(handler: Callable[[httpx.Request], httpx.Response]):
    """Envolve um handler simples respondendo o initSession.

    Sem isso, um handler que devolve lista para tudo faz o cliente tentar ler
    session_token de uma lista — o teste quebraria pelo motivo errado.
    """

    def wrapped(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return jr({"session_token": "S1"})
        return handler(request)

    return wrapped


SEARCH_OPTIONS = {
    "common": "Características",
    "1": {"name": "Título", "uid": "Ticket.name", "datatype": "itemlink", "table": "glpi_tickets"},
    "2": {"name": "ID", "uid": "Ticket.id", "datatype": "number", "table": "glpi_tickets"},
    "12": {"name": "Status", "uid": "Ticket.status", "datatype": "specific", "table": "glpi_tickets"},
    "15": {"name": "Data de abertura", "uid": "Ticket.date_creation",
           "datatype": "datetime", "table": "glpi_tickets"},
}


@pytest.fixture
def legacy_handler() -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initSession"):
            return jr({"session_token": "S1"})
        if path.endswith("/listSearchOptions/Ticket"):
            return jr(SEARCH_OPTIONS)
        if path.endswith("/search/Ticket"):
            return jr({"totalcount": 1, "count": 1,
                       "data": [{"1": "Servidor fora do ar", "2": 42, "12": 2}]})
        if path.endswith("/killSession"):
            return jr({})
        return jr(["ERROR_NOT_FOUND", f"rota não simulada: {path}"], 404)

    return handler
