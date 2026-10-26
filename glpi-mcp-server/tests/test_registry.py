"""O gate de read-only — a garantia central deste servidor.

Não basta a escrita ser recusada em runtime: a tool não pode existir. O
mcp-infra monta o perfil `soc-n1` a partir das tools que o gateway descobre,
e o classify-tools.py separa leitura de escrita pelo NOME. Uma tool de
escrita registrada é uma tool que pode acabar na allowlist de triagem.
"""
from __future__ import annotations

from typing import Any

import pytest
from conftest import make_settings

from glpi_mcp.client.base import GLPIBackend, SearchResult
from glpi_mcp.tools import registry


class FakeBackend(GLPIBackend):
    flavor = "legacy"

    async def ping(self):
        return {"flavor": self.flavor}

    async def search(self, itemtype, **kw):
        return SearchResult(itemtype=itemtype)

    async def get_item(self, itemtype, item_id, **opts):
        return {"id": item_id}

    async def sub_items(self, itemtype, item_id, subtype, **kw):
        return SearchResult(itemtype=subtype)

    async def create_item(self, itemtype, data, *, operation=""):
        self._guard_write(operation)
        return {"id": 1}

    async def update_item(self, itemtype, item_id, data):
        self._guard_write()
        return {"id": item_id}

    async def delete_item(self, itemtype, item_id, *, purge=False):
        self._guard_write()
        return {"id": item_id}

    async def add_sub_item(self, itemtype, item_id, subtype, data):
        self._guard_write()
        return {"id": 1}

    async def field_catalog(self, itemtype):
        return {"itemtype": itemtype, "fields": [], "count": 0}


class FakeMCP:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}

    def add_tool(self, fn, name=None, description=None, **kw):
        self.tools[name] = (fn, description)


def registra(**over):
    settings = make_settings(**over)
    mcp = FakeMCP()
    registry.register(mcp, FakeBackend(settings), settings)
    return mcp


# Verbos que o classify-tools.py do mcp-infra trata como escrita quando estão
# no último segmento do nome.
VERBOS_DE_ESCRITA = {
    "create", "update", "delete", "remove", "add", "set", "assign", "close",
    "acknowledge", "exec", "run", "apply", "import", "push", "send",
}


def ultimo_segmento(nome: str) -> str:
    return nome.rsplit("_", 1)[-1]


def test_read_only_registra_so_leitura():
    mcp = registra(read_only=True)

    assert mcp.tools, "nenhuma tool foi registrada"
    escritas = [n for n in mcp.tools if ultimo_segmento(n) in VERBOS_DE_ESCRITA]
    assert escritas == [], f"tools de escrita expostas em read-only: {escritas}"


def test_escrita_aparece_quando_a_trava_e_aberta():
    mcp = registra(read_only=False)

    assert "ticket_create" in mcp.tools
    assert "ticket_followup_add" in mcp.tools
    assert "ticket_solution_add" in mcp.tools


def test_delete_exige_a_segunda_trava():
    """Escrita liberada não libera remoção — são duas decisões distintas."""
    assert "item_delete" not in registra(read_only=False, allow_delete=False).tools
    assert "item_delete" in registra(read_only=False, allow_delete=True).tools
    assert "item_delete" not in registra(read_only=True, allow_delete=True).tools


def test_toda_tool_de_leitura_tem_nome_que_a_heuristica_classifica_como_leitura():
    """Se o nome não seguir objeto_verbo, a tool cai no perfil errado no gateway."""
    for nome in registra(read_only=True).tools:
        # Sem prefixo de domínio: o gateway já registra como glpi-<nome>, e
        # repetir "glpi" aqui produziria glpi-glpi-ticket-search.
        assert not nome.startswith("glpi"), f"{nome} duplica o slug do gateway"
        assert ultimo_segmento(nome) not in VERBOS_DE_ESCRITA, nome


def test_toda_tool_tem_descricao():
    """A docstring é o que o modelo lê para decidir se chama a tool."""
    for nome, (_, descricao) in registra(read_only=False, allow_delete=True).tools.items():
        assert descricao and len(descricao) > 40, f"{nome} sem descrição útil"


def test_assinatura_da_tool_sobrevive_ao_wrapper():
    """O wrapper de erro não pode apagar os parâmetros — é deles que sai o schema."""
    import inspect

    fn, _ = registra(read_only=True).tools["ticket_search"]
    params = inspect.signature(fn).parameters

    assert "status" in params and "criteria" in params and "limit" in params
    assert inspect.signature(fn).return_annotation is str


async def test_tool_de_escrita_barrada_no_cliente_mesmo_se_registrada():
    """Defesa em profundidade: o cliente recusa mesmo com a tool na mão."""
    from glpi_mcp.errors import ReadOnlyError

    settings = make_settings(read_only=True)
    backend = FakeBackend(settings)

    with pytest.raises(ReadOnlyError):
        await backend.create_item("Ticket", {"name": "x"})


# ── exceção de abertura de chamado ──────────────────────────────────────────
def test_abertura_de_chamado_pode_existir_em_modo_leitura():
    """Abrir chamado a partir de um alerta é operação de triagem.

    A exceção é nomeada: libera criar, e só criar.
    """
    mcp = registra(read_only=True, allow_ticket_create=True)

    assert "ticket_create" in mcp.tools
    outras_escritas = [n for n in mcp.tools
                       if ultimo_segmento(n) in VERBOS_DE_ESCRITA and n != "ticket_create"]
    assert outras_escritas == [], f"a exceção vazou para: {outras_escritas}"


def test_exceção_nao_libera_atualizar_encerrar_nem_remover():
    mcp = registra(read_only=True, allow_ticket_create=True)

    for proibida in ("ticket_update", "ticket_solution_add", "ticket_assign",
                     "item_update", "item_delete", "asset_update"):
        assert proibida not in mcp.tools, proibida


def test_sem_a_flag_a_abertura_continua_escondida():
    assert "ticket_create" not in registra(read_only=True).tools


async def test_cliente_deixa_passar_so_a_escrita_isenta():
    """Defesa em profundidade: o cliente confere o rótulo da operação."""
    from glpi_mcp.errors import ReadOnlyError

    settings = make_settings(read_only=True, allow_ticket_create=True)
    backend = FakeBackend(settings)

    # A operação nomeada passa...
    assert await backend.create_item("Ticket", {"name": "x"}, operation="ticket_create")

    # ...mas criar sem rótulo, não. Esquecer de nomear fecha a porta.
    with pytest.raises(ReadOnlyError):
        await backend.create_item("Ticket", {"name": "x"})

    # E nada além de criar passa.
    with pytest.raises(ReadOnlyError):
        await backend.update_item("Ticket", 1, {"priority": 5})
    with pytest.raises(ReadOnlyError):
        await backend.delete_item("Ticket", 1)
