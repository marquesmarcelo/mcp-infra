"""Chamados, problemas e mudanças (ITIL).

É o núcleo do uso no SOC: achar o chamado, ler a linha do tempo, e — quando
a postura permite — abrir e alimentar chamado a partir de um alerta.
"""
from __future__ import annotations

from typing import Any

from ..errors import GLPIError
from .common import (
    clean,
    date_criteria,
    parse_criteria,
    priority_criteria,
    run_search,
    status_criteria,
    text_criteria,
)
from .registry import INTAKE, READ, WRITE, deps, tool

ITIL_TYPES = ("Ticket", "Problem", "Change")


def _itil(itemtype: str) -> str:
    match = {t.lower(): t for t in ITIL_TYPES}.get(str(itemtype).strip().lower())
    if not match:
        raise GLPIError(f"itemtype ITIL inválido: {itemtype!r}. Use: {', '.join(ITIL_TYPES)}")
    return match


@tool("ticket_search", READ)
async def ticket_search(
    text: str = "",
    status: str = "",
    priority: str = "",
    opened_since: str = "",
    opened_until: str = "",
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
    sort: str = "",
    order: str = "DESC",
) -> dict[str, Any]:
    """Busca chamados (Ticket) no GLPI.

    Atalhos:
      text          trecho no título do chamado
      status        'aberto', 'fechado', um nome (novo, pendente, solucionado…)
                    ou o número (1=novo 2=atribuído 3=planejado 4=pendente
                    5=solucionado 6=fechado)
      priority      1..5 ou nome (baixa, média, alta, muito alta)
      opened_since  data inicial de abertura, AAAA-MM-DD
      opened_until  data final de abertura, AAAA-MM-DD

    Para filtrar por qualquer outro campo (técnico, grupo, categoria, SLA),
    use `criteria`: lista de {"field", "op", "value", "link"}. Descubra os
    nomes de campo com field_catalog_list(itemtype="Ticket").
    Operadores: equals, notequals, contains, beginswith, endswith, lessthan,
    morethan, under, notunder, isnull, isnotnull. `link` é AND (padrão) ou OR.

    `fields` recorta as colunas devolvidas — use para não trazer o chamado
    inteiro quando só precisa de id, título e status.
    """
    crit = (
        text_criteria(text)
        + status_criteria(status)
        + priority_criteria(priority)
        + date_criteria("date_creation", opened_since, opened_until)
        + parse_criteria(criteria)
    )
    return await run_search(
        "Ticket", crit, fields=fields, limit=limit, offset=offset,
        sort=sort or "date_creation", order=order,
    )


@tool("ticket_get", READ)
async def ticket_get(ticket_id: int, with_timeline: bool = False) -> dict[str, Any]:
    """Lê um chamado pelo id.

    with_timeline=True traz junto os acompanhamentos (followups), as tarefas
    e a solução — é a leitura completa que se faz antes de responder ou
    escalar um chamado. Sem ela, vêm só os campos do chamado.
    """
    backend = deps().backend
    item = await backend.get_item("Ticket", int(ticket_id))
    out: dict[str, Any] = {"ticket": item}
    if with_timeline:
        timeline: dict[str, Any] = {}
        for kind in ("followup", "task", "solution"):
            try:
                timeline[kind] = (await backend.sub_items("Ticket", int(ticket_id), kind)).rows
            except GLPIError as exc:
                # Um tipo de sub-item pode não existir na instalação (perfil sem
                # permissão, plugin ausente). Isso não invalida o resto.
                timeline[kind] = {"erro": str(exc)}
        out["timeline"] = timeline
    return out


@tool("ticket_timeline_list", READ)
async def ticket_timeline_list(
    ticket_id: int, kind: str = "followup", limit: int = 0, offset: int = 0
) -> dict[str, Any]:
    """Lista um tipo de item da linha do tempo de um chamado.

    kind: followup (acompanhamento), task (tarefa), solution (solução),
    validation (validação) ou document (anexo).
    """
    result = await deps().backend.sub_items(
        "Ticket", int(ticket_id), str(kind), limit=limit or None, offset=offset
    )
    return result.as_dict()


@tool("itil_search", READ)
async def itil_search(
    itemtype: str = "Problem",
    text: str = "",
    status: str = "",
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
    sort: str = "",
    order: str = "DESC",
) -> dict[str, Any]:
    """Busca problemas (Problem) ou mudanças (Change).

    Mesmo vocabulário de ticket_search. Para chamados use aquela tool,
    que tem os atalhos específicos de chamado.
    """
    kind = _itil(itemtype)
    crit = text_criteria(text) + status_criteria(status) + parse_criteria(criteria)
    return await run_search(
        kind, crit, fields=fields, limit=limit, offset=offset,
        sort=sort or "date_creation", order=order,
    )


# ── escrita ─────────────────────────────────────────────────────────────────
@tool("ticket_create", INTAKE)
async def ticket_create(
    name: str,
    content: str,
    itilcategories_id: int = 0,
    urgency: int = 0,
    impact: int = 0,
    priority: int = 0,
    type: int = 0,
    entities_id: int = -1,
    requesttypes_id: int = 0,
    extra: dict | None = None,
) -> dict[str, Any]:
    """Abre um chamado no GLPI.

    name     título do chamado (obrigatório)
    content  descrição; aceita HTML simples
    type     1=incidente, 2=requisição
    urgency / impact / priority  1..5 (o GLPI recalcula a prioridade a partir
             de urgência e impacto quando ela não é informada)
    entities_id  entidade; deixe -1 para a entidade ativa da credencial
    extra    qualquer outro campo do chamado, sem tradução

    Devolve o id criado.

    Esta é a única escrita que pode existir em modo somente-leitura, e só
    quando GLPI_MCP_ALLOW_TICKET_CREATE=true: ela cria registro novo, não
    altera nem apaga chamado existente.
    """
    payload = clean({
        "name": name,
        "content": content,
        "itilcategories_id": itilcategories_id or None,
        "urgency": urgency or None,
        "impact": impact or None,
        "priority": priority or None,
        "type": type or None,
        "requesttypes_id": requesttypes_id or None,
    })
    if entities_id >= 0:
        payload["entities_id"] = entities_id
    payload |= clean(extra)
    if not payload.get("name") or not payload.get("content"):
        raise GLPIError("chamado precisa de 'name' e 'content'")
    # O rótulo é o que autoriza esta escrita a passar pelo modo
    # somente-leitura; sem ele o cliente recusaria.
    return await deps().backend.create_item("Ticket", payload, operation="ticket_create")


@tool("ticket_update", WRITE)
async def ticket_update(
    ticket_id: int,
    status: str = "",
    priority: int = 0,
    urgency: int = 0,
    impact: int = 0,
    name: str = "",
    content: str = "",
    itilcategories_id: int = 0,
    extra: dict | None = None,
) -> dict[str, Any]:
    """Atualiza campos de um chamado.

    Só o que você informar é enviado — campo vazio não é mandado, para não
    apagar conteúdo existente. Para status use nome ou número; 'aberto' e
    'fechado' não valem aqui porque são faixas, não status.

    Para encerrar um chamado, o caminho correto é registrar a solução com
    ticket_solution_add — o GLPI move o status sozinho.
    """
    payload = clean({
        "priority": priority or None,
        "urgency": urgency or None,
        "impact": impact or None,
        "name": name or None,
        "content": content or None,
        "itilcategories_id": itilcategories_id or None,
    })
    if status:
        crit = status_criteria(status)
        value = crit[0].value if crit else None
        if not isinstance(value, int):
            raise GLPIError(
                f"status {status!r} não serve para atualizar: informe um status "
                f"concreto (1-6 ou o nome), não uma faixa."
            )
        payload["status"] = value
    payload |= clean(extra)
    if not payload:
        raise GLPIError("nada a atualizar: informe ao menos um campo")
    return await deps().backend.update_item("Ticket", int(ticket_id), payload)


@tool("ticket_followup_add", WRITE)
async def ticket_followup_add(
    ticket_id: int, content: str, is_private: bool = False
) -> dict[str, Any]:
    """Adiciona um acompanhamento (followup) ao chamado.

    is_private=True mantém o texto invisível para o requerente — use para
    nota interna de análise.
    """
    if not content.strip():
        raise GLPIError("acompanhamento vazio")
    return await deps().backend.add_sub_item(
        "Ticket", int(ticket_id), "followup",
        {"content": content, "is_private": 1 if is_private else 0},
    )


@tool("ticket_task_add", WRITE)
async def ticket_task_add(
    ticket_id: int, content: str, actiontime: int = 0, is_private: bool = False
) -> dict[str, Any]:
    """Adiciona uma tarefa ao chamado. actiontime é a duração em segundos."""
    if not content.strip():
        raise GLPIError("tarefa sem conteúdo")
    payload = clean({
        "content": content,
        "actiontime": actiontime or None,
        "is_private": 1 if is_private else 0,
    })
    return await deps().backend.add_sub_item("Ticket", int(ticket_id), "task", payload)


@tool("ticket_solution_add", WRITE)
async def ticket_solution_add(
    ticket_id: int, content: str, solutiontypes_id: int = 0
) -> dict[str, Any]:
    """Registra a solução do chamado — é o que move o chamado para solucionado.

    Prefira esta tool a mudar o status na mão: o GLPI grava a solução no
    histórico, dispara as notificações e ajusta o status na sequência certa.
    """
    if not content.strip():
        raise GLPIError("solução sem conteúdo")
    payload = clean({"content": content, "solutiontypes_id": solutiontypes_id or None})
    return await deps().backend.add_sub_item("Ticket", int(ticket_id), "solution", payload)


@tool("ticket_assign", WRITE)
async def ticket_assign(
    ticket_id: int, users_id: int = 0, groups_id: int = 0, suppliers_id: int = 0
) -> dict[str, Any]:
    """Atribui o chamado a um técnico, grupo ou fornecedor.

    Informe ao menos um dos três. Use user_search / group_list para
    achar o id. A atribuição é feita pelos campos _users_id_assign /
    _groups_id_assign, que é como o GLPI recebe atribuição via API.
    """
    payload: dict[str, Any] = {}
    if users_id:
        payload["_users_id_assign"] = int(users_id)
    if groups_id:
        payload["_groups_id_assign"] = int(groups_id)
    if suppliers_id:
        payload["_suppliers_id_assign"] = int(suppliers_id)
    if not payload:
        raise GLPIError("informe users_id, groups_id ou suppliers_id")
    return await deps().backend.update_item("Ticket", int(ticket_id), payload)
