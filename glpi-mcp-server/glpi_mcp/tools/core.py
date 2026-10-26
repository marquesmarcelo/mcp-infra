"""Tools genéricas — o escape hatch para o que as tools específicas não cobrem.

O GLPI tem centenas de itemtypes; cobrir cada um com tool própria inflaria a
lista de tools sem ganho. As específicas existem para o caminho comum
(chamado, ativo, usuário, artigo); estas aqui alcançam o resto sem que seja
preciso alterar o servidor.

field_catalog_list é a peça que faz as duas coisas funcionarem juntas:
é ela que revela os nomes de campo aceitos em `criteria`.
"""
from __future__ import annotations

from typing import Any

from ..errors import GLPIError
from .common import clean, parse_criteria, run_search, text_criteria
from .registry import DELETE, READ, WRITE, deps, tool


@tool("field_catalog_list", READ)
async def field_catalog_list(itemtype: str, contains: str = "") -> dict[str, Any]:
    """Lista os campos consultáveis de um itemtype.

    Use antes de montar `criteria` numa busca: os nomes aceitos saem daqui.
    `contains` filtra o catálogo por trecho do nome — um Ticket tem mais de
    cem campos, e trazer todos gasta contexto à toa.

    No GLPI 10 o catálogo vem das search options da instalação (já inclui os
    campos de plugin). No GLPI 11 vem do schema OpenAPI publicado pela
    própria instância.
    """
    catalog = await deps().backend.field_catalog(str(itemtype).strip())
    needle = contains.strip().lower()
    if needle:
        fields = [
            f for f in catalog["fields"]
            if needle in str(f.get("field", "")).lower()
            or needle in str(f.get("name", "")).lower()
        ]
        catalog = catalog | {"fields": fields, "count": len(fields), "filtered_by": contains}
    return catalog


@tool("item_search", READ)
async def item_search(
    itemtype: str,
    text: str = "",
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
    sort: str = "",
    order: str = "DESC",
) -> dict[str, Any]:
    """Busca em qualquer itemtype do GLPI.

    Use quando não houver tool específica: Contract, Supplier, Document,
    Budget, Location, ITILCategory, SLA, e assim por diante. Para chamado,
    ativo, usuário ou artigo prefira a tool dedicada — ela tem os atalhos.

    Descubra os campos com field_catalog_list.
    """
    kind = str(itemtype).strip()
    if not kind:
        raise GLPIError("informe o itemtype")
    crit = text_criteria(text) + parse_criteria(criteria)
    return await run_search(
        kind, crit, fields=fields, limit=limit, offset=offset, sort=sort, order=order,
    )


@tool("item_get", READ)
async def item_get(itemtype: str, item_id: int) -> dict[str, Any]:
    """Lê um item de qualquer itemtype pelo id, com todos os campos.

    Serve para os tipos sem tool dedicada (Contract, Supplier, Location,
    Document…). Para chamado, ativo, usuário ou artigo use a tool específica.
    """
    kind = str(itemtype).strip()
    if not kind:
        raise GLPIError("informe o itemtype")
    return {"itemtype": kind, "item": await deps().backend.get_item(kind, int(item_id))}


# ── escrita ─────────────────────────────────────────────────────────────────
@tool("item_create", WRITE)
async def item_create(itemtype: str, data: dict) -> dict[str, Any]:
    """Cria um item de qualquer itemtype.

    `data` é {campo: valor}. Para abrir chamado prefira ticket_create,
    que valida os campos obrigatórios e trata a entidade.
    """
    payload = clean(data)
    if not payload:
        raise GLPIError("'data' veio vazio")
    return await deps().backend.create_item(str(itemtype).strip(), payload)


@tool("item_update", WRITE)
async def item_update(itemtype: str, item_id: int, changes: dict) -> dict[str, Any]:
    """Atualiza um item de qualquer itemtype. Só os campos informados são enviados."""
    payload = clean(changes)
    if not payload:
        raise GLPIError("'changes' veio vazio")
    return await deps().backend.update_item(str(itemtype).strip(), int(item_id), payload)


@tool("item_delete", DELETE)
async def item_delete(itemtype: str, item_id: int, purge: bool = False) -> dict[str, Any]:
    """Remove um item.

    Por padrão manda para a lixeira do GLPI, de onde dá para restaurar.
    purge=True apaga em definitivo, sem volta.

    Esta tool exige as duas travas abertas: GLPI_MCP_READ_ONLY=false E
    GLPI_MCP_ALLOW_DELETE=true. Fora disso ela não é registrada.
    """
    return await deps().backend.delete_item(
        str(itemtype).strip(), int(item_id), purge=bool(purge)
    )
