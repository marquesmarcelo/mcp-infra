"""Contrato comum às duas gerações da API do GLPI.

O GLPI 10 e o GLPI 11 divergem em tudo que importa: autenticação (sessão PHP
x OAuth2), busca (criteria com ID numérico de search option x RSQL por nome
de campo), atualização (PUT x PATCH) e paginação (header Range x start/limit).

O que NÃO diverge é o vocabulário que faz sentido para quem consome: buscar,
ler, criar, atualizar. Esta camada fixa esse vocabulário; cada cliente
traduz para o dialeto da sua API. As tools MCP dependem só daqui.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import Settings
from ..errors import GLPIError, ReadOnlyError

# Operadores neutros aceitos nas tools. Cada cliente mapeia para o seu dialeto;
# um operador fora desta lista é erro de chamada, não de servidor.
OPERATORS = (
    "equals", "notequals", "contains", "beginswith", "endswith",
    "lessthan", "morethan", "under", "notunder", "isnull", "isnotnull",
)


@dataclass
class Criterion:
    """Um critério de busca, no vocabulário neutro."""

    field: str
    value: Any = None
    op: str = "contains"
    link: str = "AND"          # AND | OR | AND NOT | OR NOT

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> "Criterion":
        if not isinstance(raw, dict):
            raise GLPIError(f"critério precisa ser objeto, veio {type(raw).__name__}")
        name = raw.get("field") or raw.get("name")
        if not name:
            raise GLPIError("critério sem 'field'")
        op = str(raw.get("op") or raw.get("searchtype") or "contains").lower()
        if op not in OPERATORS:
            raise GLPIError(f"operador {op!r} inválido. Use um de: {', '.join(OPERATORS)}")
        link = str(raw.get("link") or "AND").upper()
        if link not in ("AND", "OR", "AND NOT", "OR NOT"):
            raise GLPIError(f"link {link!r} inválido. Use AND, OR, AND NOT ou OR NOT.")
        return cls(field=str(name), value=raw.get("value"), op=op, link=link)


@dataclass
class SearchResult:
    """Resultado paginado, já com nomes de campo legíveis nas linhas."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    offset: int = 0
    itemtype: str = ""
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "itemtype": self.itemtype,
            "total": self.total,
            "count": len(self.rows),
            "offset": self.offset,
            "truncated": self.truncated,
            "rows": self.rows,
        }


class GLPIBackend(abc.ABC):
    """Interface que as tools enxergam."""

    flavor: str = "?"

    def __init__(self, settings: Settings):
        self.s = settings
        self._http: httpx.AsyncClient | None = None

    # ── infra ───────────────────────────────────────────────────────────────
    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.s.url,
                verify=self.s.verify_ssl,
                timeout=self.s.timeout,
                follow_redirects=False,   # redirect em API interna é sinal de proxy errado
                headers={"User-Agent": "glpi-mcp-server"},
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _guard_write(self, operation: str = "") -> None:
        """Segunda barreira do read-only.

        A primeira é o registro: em read-only as tools de escrita não existem.
        Esta aqui cobre o caso de alguém montar uma tool nova e esquecer do
        gate — a escrita morre no cliente, antes de virar request.

        `operation` nomeia a escrita para que uma exceção declarada
        (GLPI_MCP_ALLOW_TICKET_CREATE) valha só para ela. Chamada sem nome, a
        operação nunca é isenta: esquecer de passar o rótulo fecha a porta,
        não abre.
        """
        if not self.s.read_only or operation in self.s.write_exemptions:
            return
        raise ReadOnlyError(
            "servidor em modo somente-leitura (GLPI_MCP_READ_ONLY=true); "
            f"operação de escrita recusada{f' ({operation})' if operation else ''}"
        )

    def clamp(self, limit: int | None) -> int:
        if not limit or limit < 1:
            return self.s.default_limit
        return min(int(limit), self.s.max_limit)

    # ── operações ───────────────────────────────────────────────────────────
    @abc.abstractmethod
    async def ping(self) -> dict[str, Any]:
        """Valida credencial e conectividade. Usado no /health e no boot."""

    @abc.abstractmethod
    async def search(
        self,
        itemtype: str,
        *,
        criteria: list[Criterion] | None = None,
        fields: list[str] | None = None,
        limit: int | None = None,
        offset: int = 0,
        sort: str | None = None,
        order: str = "DESC",
    ) -> SearchResult: ...

    @abc.abstractmethod
    async def get_item(self, itemtype: str, item_id: int, **opts: Any) -> dict[str, Any]: ...

    @abc.abstractmethod
    async def sub_items(
        self, itemtype: str, item_id: int, subtype: str, *, limit: int | None = None, offset: int = 0
    ) -> SearchResult: ...

    @abc.abstractmethod
    async def create_item(
        self, itemtype: str, data: dict[str, Any], *, operation: str = ""
    ) -> dict[str, Any]: ...

    @abc.abstractmethod
    async def update_item(self, itemtype: str, item_id: int, data: dict[str, Any]) -> dict[str, Any]: ...

    @abc.abstractmethod
    async def delete_item(self, itemtype: str, item_id: int, *, purge: bool = False) -> dict[str, Any]: ...

    @abc.abstractmethod
    async def field_catalog(self, itemtype: str) -> dict[str, Any]:
        """Campos consultáveis do itemtype — o agente usa para montar critério."""

    @abc.abstractmethod
    async def add_sub_item(
        self, itemtype: str, item_id: int, subtype: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Followup, task ou solution num chamado."""
