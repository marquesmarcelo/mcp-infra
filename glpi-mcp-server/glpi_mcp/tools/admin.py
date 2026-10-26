"""Usuários, grupos e entidades.

Serve para dois movimentos: descobrir de quem é o ativo ou o chamado, e
resolver nome -> id antes de atribuir alguma coisa.
"""
from __future__ import annotations

from typing import Any

from ..client.base import Criterion
from .common import parse_criteria, run_search, text_criteria
from .registry import READ, deps, tool


@tool("user_search", READ)
async def user_search(
    text: str = "",
    email: str = "",
    active_only: bool = True,
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
) -> dict[str, Any]:
    """Busca usuários do GLPI.

    text   trecho do login (campo name). Para nome completo, use `criteria`
           com os campos realname / firstname.
    email  endereço exato.
    active_only  descarta contas desativadas (is_active=1).
    """
    crit = text_criteria(text) + parse_criteria(criteria)
    if email.strip():
        crit.append(Criterion(field="email", op="equals", value=email.strip()))
    if active_only:
        crit.append(Criterion(field="is_active", op="equals", value=1))
    return await run_search(
        "User", crit, fields=fields, limit=limit, offset=offset, sort="name", order="ASC",
    )


@tool("user_get", READ)
async def user_get(user_id: int) -> dict[str, Any]:
    """Lê um usuário pelo id: login, nome, e-mail, entidade e situação.

    Use depois de user_search, quando precisar dos dados completos de
    quem abriu o chamado ou de quem responde pelo ativo.
    """
    return {"user": await deps().backend.get_item("User", int(user_id))}


@tool("group_list", READ)
async def group_list(
    text: str = "", limit: int = 0, offset: int = 0, criteria: list[dict] | None = None
) -> dict[str, Any]:
    """Lista grupos, opcionalmente filtrando por trecho do nome."""
    crit = text_criteria(text) + parse_criteria(criteria)
    return await run_search(
        "Group", crit, fields=None, limit=limit, offset=offset, sort="name", order="ASC",
    )


@tool("entity_list", READ)
async def entity_list(
    text: str = "", limit: int = 0, offset: int = 0, criteria: list[dict] | None = None
) -> dict[str, Any]:
    """Lista entidades (a árvore organizacional do GLPI).

    A entidade delimita o que a credencial enxerga — se uma busca volta vazia
    e você esperava resultado, confira em que entidade a sessão está com
    session_info_get.
    """
    crit = text_criteria(text) + parse_criteria(criteria)
    return await run_search(
        "Entity", crit, fields=None, limit=limit, offset=offset, sort="name", order="ASC",
    )


@tool("session_info_get", READ)
async def session_info_get() -> dict[str, Any]:
    """Mostra com que usuário, perfil e entidade este servidor fala com o GLPI.

    É o primeiro lugar a olhar quando uma busca volta vazia ou uma escrita é
    negada: quase sempre é escopo de entidade ou perfil, não erro de filtro.
    """
    info = await deps().backend.ping()
    settings = deps().settings
    return info | {
        "read_only": settings.read_only,
        "ticket_create_enabled": settings.allow_ticket_create or not settings.read_only,
        "delete_enabled": settings.allow_delete and not settings.read_only,
    }
