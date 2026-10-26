"""Peças compartilhadas pelas tools.

Concentra as duas traduções que aparecem em toda tool de busca: o atalho de
alto nível (status="aberto") virando critério, e a lista crua de critérios
virando objetos validados.
"""
from __future__ import annotations

from typing import Any

from ..client.base import Criterion
from ..errors import GLPIError
from .registry import deps

# Status de chamado no GLPI. Os números são os mesmos nas duas APIs.
STATUS = {
    "novo": 1, "new": 1,
    "atribuido": 2, "atribuído": 2, "assigned": 2, "em atendimento": 2, "processing": 2,
    "planejado": 3, "planned": 3,
    "pendente": 4, "pending": 4, "waiting": 4,
    "solucionado": 5, "solved": 5,
    "fechado": 6, "closed": 6,
}
OPEN_MAX = 5   # 1..4 = em aberto, 5..6 = encerrado

PRIORITY = {
    "muito baixa": 1, "very low": 1,
    "baixa": 2, "low": 2,
    "media": 3, "média": 3, "medium": 3,
    "alta": 4, "high": 4,
    "muito alta": 5, "very high": 5, "major": 5,
}


def parse_criteria(raw: list[dict] | None) -> list[Criterion]:
    return [Criterion.parse(item) for item in (raw or [])]


def status_criteria(value: str | int) -> list[Criterion]:
    """Traduz o atalho de status para critério, respeitando o dialeto da API.

    "aberto"/"fechado" não são status do GLPI, são faixas. A API legada tem
    meta-valores para isso (`notold`/`old`); a v2 não tem, então vira
    comparação numérica sobre a faixa.
    """
    text = str(value).strip().lower()
    if text in ("", "todos", "all", "qualquer"):
        return []

    legacy = deps().backend.flavor == "legacy"
    if text in ("aberto", "abertos", "open", "notold", "em aberto"):
        return [Criterion(field="status", op="equals", value="notold")] if legacy else \
               [Criterion(field="status", op="lessthan", value=OPEN_MAX)]
    if text in ("fechado", "fechados", "encerrado", "closed", "old"):
        return [Criterion(field="status", op="equals", value="old")] if legacy else \
               [Criterion(field="status", op="morethan", value=OPEN_MAX - 1)]

    if text.isdigit():
        return [Criterion(field="status", op="equals", value=int(text))]
    if text in STATUS:
        return [Criterion(field="status", op="equals", value=STATUS[text])]
    raise GLPIError(
        f"status {value!r} desconhecido. Use um número (1-6), um nome "
        f"({', '.join(sorted(set(STATUS)))}) ou os atalhos 'aberto'/'fechado'."
    )


def priority_criteria(value: str | int) -> list[Criterion]:
    text = str(value).strip().lower()
    if not text:
        return []
    if text.isdigit():
        return [Criterion(field="priority", op="equals", value=int(text))]
    if text in PRIORITY:
        return [Criterion(field="priority", op="equals", value=PRIORITY[text])]
    raise GLPIError(f"prioridade {value!r} desconhecida. Use 1-5 ou: {', '.join(sorted(set(PRIORITY)))}")


def date_criteria(field: str, since: str = "", until: str = "") -> list[Criterion]:
    out: list[Criterion] = []
    if since:
        out.append(Criterion(field=field, op="morethan", value=since))
    if until:
        out.append(Criterion(field=field, op="lessthan", value=until))
    return out


def text_criteria(value: str, fields: tuple[str, ...] = ("name",)) -> list[Criterion]:
    """Busca textual. Fica no primeiro campo para não virar OR solto no meio
    de uma cadeia AND — quem quer OR monta em `criteria`, com `link`."""
    value = (value or "").strip()
    if not value:
        return []
    return [Criterion(field=fields[0], op="contains", value=value)]


async def run_search(
    itemtype: str,
    criteria: list[Criterion],
    *,
    fields: list[str] | None,
    limit: int,
    offset: int,
    sort: str,
    order: str,
) -> dict[str, Any]:
    result = await deps().backend.search(
        itemtype,
        criteria=criteria,
        fields=[str(f) for f in fields] if fields else None,
        limit=limit or None,
        offset=offset,
        sort=sort or None,
        order=order or "DESC",
    )
    return result.as_dict()


def clean(data: dict | None) -> dict[str, Any]:
    """Remove chave sem valor do payload de escrita.

    Mandar campo vazio no GLPI apaga o conteúdo atual — num update parcial
    isso transforma "não mexi nisso" em "limpei isso".
    """
    return {k: v for k, v in (data or {}).items() if v is not None and v != ""}
