"""Base de conhecimento do GLPI.

O itemtype muda de nome entre as gerações: KnowbaseItem no GLPI 10,
KBArticle (rota /Knowledgebase/Article) no GLPI 11.
"""
from __future__ import annotations

from typing import Any

from .common import parse_criteria, run_search, text_criteria
from .registry import READ, deps, tool


def _kb_type() -> str:
    return "KnowbaseItem" if deps().backend.flavor == "legacy" else "KBArticle"


@tool("kb_search", READ)
async def kb_search(
    text: str = "",
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
) -> dict[str, Any]:
    """Busca artigos na base de conhecimento.

    text procura no título do artigo. Para procurar no corpo, use `criteria`
    com o campo answer (GLPI 10) ou content (GLPI 11) e op=contains.
    """
    crit = text_criteria(text) + parse_criteria(criteria)
    return await run_search(
        _kb_type(), crit, fields=fields, limit=limit, offset=offset, sort="", order="DESC",
    )


@tool("kb_get", READ)
async def kb_get(article_id: int) -> dict[str, Any]:
    """Lê um artigo da base de conhecimento pelo id, com o texto completo."""
    return {"article": await deps().backend.get_item(_kb_type(), int(article_id))}
