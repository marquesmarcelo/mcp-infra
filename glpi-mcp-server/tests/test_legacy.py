"""Cliente do GLPI 10 — o que a instância real não pode nos contar daqui."""
from __future__ import annotations

import httpx
import pytest
from conftest import SEARCH_OPTIONS, attach, jr, make_settings, with_session

from glpi_mcp.client.legacy import LegacyClient
from glpi_mcp.errors import GLPIError, ReadOnlyError


def qs(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


async def test_criterio_usa_o_id_da_search_option(legacy_handler):
    """O nome do campo tem de virar o ID numérico — a API legada não aceita nome."""
    client = LegacyClient(make_settings())
    rec = attach(client, legacy_handler)

    from glpi_mcp.client.base import Criterion

    await client.search("Ticket", criteria=[Criterion(field="status", op="equals", value=2)])

    params = qs(rec.find("/search/Ticket"))
    assert params["criteria[0][field]"] == "12"
    assert params["criteria[0][searchtype]"] == "equals"
    assert params["criteria[0][value]"] == "2"


async def test_campo_resolve_por_uid_nome_e_numero(legacy_handler):
    client = LegacyClient(make_settings())
    attach(client, legacy_handler)

    assert await client._field_id("Ticket", "Ticket.date_creation") == 15
    assert await client._field_id("Ticket", "date_creation") == 15
    assert await client._field_id("Ticket", "Data de abertura") == 15
    assert await client._field_id("Ticket", "15") == 15


async def test_campo_inexistente_explica_como_descobrir(legacy_handler):
    client = LegacyClient(make_settings())
    attach(client, legacy_handler)

    with pytest.raises(GLPIError) as err:
        await client._field_id("Ticket", "campo_que_nao_existe")
    assert "field_catalog_list" in str(err.value)


async def test_resposta_vem_com_nome_de_campo_e_nao_numero(legacy_handler):
    """A busca devolve {"1": ..., "12": ...}; isso é ilegível para o agente."""
    client = LegacyClient(make_settings())
    attach(client, legacy_handler)

    result = await client.search("Ticket")

    assert result.rows == [{"name": "Servidor fora do ar", "id": 42, "status": 2}]
    assert result.total == 1


async def test_sessao_expirada_reabre_e_repete_uma_vez():
    """401 no meio do uso é sessão PHP vencida, não credencial ruim."""
    estado = {"buscas": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initSession"):
            return jr({"session_token": "S%d" % (estado["buscas"] + 1)})
        if path.endswith("/listSearchOptions/Ticket"):
            return jr(SEARCH_OPTIONS)
        if path.endswith("/search/Ticket"):
            estado["buscas"] += 1
            if estado["buscas"] == 1:
                return jr(["ERROR_SESSION_TOKEN_INVALID", "sessão expirada"], 401)
            return jr({"totalcount": 0, "count": 0, "data": []})
        return jr({}, 404)

    client = LegacyClient(make_settings())
    rec = attach(client, handler)

    result = await client.search("Ticket")

    assert result.total == 0
    assert rec.count("/apirest.php/initSession") == 2, "deveria ter reaberto a sessão"
    assert rec.count("/apirest.php/search/Ticket") == 2, "deveria ter repetido a busca"


async def test_401_persistente_nao_vira_loop():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return jr({"session_token": "S1"})
        return jr(["ERROR_WRONG_APP_TOKEN", "token errado"], 401)

    client = LegacyClient(make_settings())
    rec = attach(client, handler)

    with pytest.raises(GLPIError) as err:
        await client.get_item("Ticket", 1)

    assert err.value.status == 401
    assert rec.count("/apirest.php/initSession") == 2, "uma retentativa, não mais"


async def test_escrita_barrada_no_cliente_em_read_only(legacy_handler):
    """Segunda barreira: mesmo chamando o cliente direto, escrita não passa."""
    client = LegacyClient(make_settings(read_only=True))
    attach(client, legacy_handler)

    with pytest.raises(ReadOnlyError):
        await client.create_item("Ticket", {"name": "x", "content": "y"})


async def test_update_nao_manda_campo_vazio(legacy_handler):
    """Campo vazio no GLPI apaga o conteúdo — o update parcial não pode fazer isso."""
    client = LegacyClient(make_settings(read_only=False))
    rec = attach(client, with_session(lambda r: jr([{"7": True, "message": ""}])))

    await client.update_item("Ticket", 7, {"priority": 4})

    assert rec.find("/Ticket/7").method == "PUT"
    body = rec.find("/Ticket/7").content.decode()
    assert '"priority": 4' in body or '"priority":4' in body
    assert '"id": 7' in body or '"id":7' in body


async def test_followup_vai_com_o_vinculo_polimorfico(legacy_handler):
    """ITILFollowup precisa de items_id + itemtype; sem isso o GLPI recusa."""
    client = LegacyClient(make_settings(read_only=False))
    rec = attach(client, with_session(lambda r: jr({"id": 99})))

    await client.add_sub_item("Ticket", 7, "followup", {"content": "análise"})

    body = rec.find("/ITILFollowup").content.decode()
    assert rec.find("/ITILFollowup").method == "POST"
    assert '"items_id": 7' in body or '"items_id":7' in body
    assert '"itemtype": "Ticket"' in body or '"itemtype":"Ticket"' in body


async def test_task_vai_pela_fk_direta(legacy_handler):
    """TicketTask não é polimórfica: liga por tickets_id."""
    client = LegacyClient(make_settings(read_only=False))
    rec = attach(client, with_session(lambda r: jr({"id": 100})))

    await client.add_sub_item("Ticket", 7, "task", {"content": "reiniciar serviço"})

    body = rec.find("/TicketTask").content.decode()
    assert rec.find("/TicketTask").method == "POST"
    assert '"tickets_id": 7' in body or '"tickets_id":7' in body


async def test_limite_respeita_o_teto(legacy_handler):
    client = LegacyClient(make_settings(max_limit=50))
    rec = attach(client, legacy_handler)

    await client.search("Ticket", limit=5000)

    assert qs(rec.find("/search/Ticket"))["range"] == "0-49"


async def test_erro_do_glpi_vira_mensagem_legivel():
    client = LegacyClient(make_settings())
    attach(client, lambda r: (
        jr({"session_token": "S1"}) if r.url.path.endswith("/initSession")
        else jr(["ERROR_RIGHT_MISSING", "perfil sem direito de leitura"], 403)
    ))

    with pytest.raises(GLPIError) as err:
        await client.get_item("Ticket", 1)

    assert "perfil sem direito de leitura" in str(err.value)
    assert err.value.status == 403
