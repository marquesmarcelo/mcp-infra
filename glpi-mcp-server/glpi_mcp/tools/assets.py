"""Inventário: computadores, equipamentos de rede, impressoras, software.

O uso mais direto no SOC é cruzar o que veio do Zabbix ou do Wazuh com o
ativo cadastrado — descobrir de quem é a máquina que disparou o alerta, em
que entidade ela está e qual o contrato de suporte.
"""
from __future__ import annotations

from typing import Any

from ..client.base import Criterion
from ..errors import GLPIError
from .common import clean, parse_criteria, run_search, text_criteria
from .registry import READ, WRITE, deps, tool

# Itemtypes de inventário mais usados. A lista serve para corrigir a caixa
# ("computer" -> "Computer") e sugerir alternativa em caso de erro; um
# itemtype fora dela ainda é aceito, porque instalação com plugin ou ativo
# customizado tem tipo próprio.
KNOWN = (
    "Computer", "Monitor", "NetworkEquipment", "Peripheral", "Phone", "Printer",
    "Software", "SoftwareVersion", "SoftwareLicense", "Rack", "Enclosure", "PDU",
    "Unmanaged", "Appliance", "Cartridge", "Consumable", "Certificate",
    "Domain", "Database", "DatabaseInstance", "Cluster", "Line", "Supplier", "Contract",
)


def canonical(itemtype: str) -> str:
    name = str(itemtype or "").strip()
    if not name:
        raise GLPIError(f"informe o itemtype. Comuns: {', '.join(KNOWN[:8])}")
    return {k.lower(): k for k in KNOWN}.get(name.lower(), name)


@tool("asset_search", READ)
async def asset_search(
    itemtype: str = "Computer",
    text: str = "",
    serial: str = "",
    criteria: list[dict] | None = None,
    fields: list[str] | None = None,
    limit: int = 0,
    offset: int = 0,
    sort: str = "",
    order: str = "ASC",
) -> dict[str, Any]:
    """Busca ativos no inventário.

    itemtype  Computer (padrão), NetworkEquipment, Printer, Monitor, Phone,
              Peripheral, Software, Rack, Appliance… ou qualquer tipo
              customizado da instalação.
    text      trecho do nome do ativo — é por aqui que se procura um host
              vindo de alerta do Zabbix ou do Wazuh.
    serial    número de série exato.

    Outros filtros vão em `criteria`; os nomes de campo saem de
    field_catalog_list(itemtype=...).
    """
    kind = canonical(itemtype)
    crit = text_criteria(text) + parse_criteria(criteria)
    if serial.strip():
        crit.append(Criterion(field="serial", op="equals", value=serial.strip()))
    return await run_search(
        kind, crit, fields=fields, limit=limit, offset=offset, sort=sort or "name", order=order,
    )


@tool("asset_get", READ)
async def asset_get(itemtype: str, asset_id: int, with_devices: bool = False) -> dict[str, Any]:
    """Lê um ativo pelo id.

    with_devices=True traz os componentes de hardware do ativo (só tem efeito
    na API do GLPI 10; a v2 já devolve o objeto completo).
    """
    item = await deps().backend.get_item(
        canonical(itemtype), int(asset_id), with_devices=with_devices
    )
    return {"itemtype": canonical(itemtype), "item": item}


@tool("asset_update", WRITE)
async def asset_update(itemtype: str, asset_id: int, changes: dict) -> dict[str, Any]:
    """Atualiza campos de um ativo.

    `changes` é um objeto {campo: valor}; só o que estiver ali é enviado.
    Campo vazio é descartado para não apagar o valor atual por engano.
    """
    payload = clean(changes)
    if not payload:
        raise GLPIError("nada a atualizar: 'changes' veio vazio")
    return await deps().backend.update_item(canonical(itemtype), int(asset_id), payload)
