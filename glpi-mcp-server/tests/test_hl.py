"""Cliente do GLPI 11 — RSQL, OAuth2 e resolução de rota por namespace."""
from __future__ import annotations

import httpx
import pytest
from conftest import attach, hl_settings, jr

from glpi_mcp.client.base import Criterion
from glpi_mcp.client.hl import HLClient, _rsql
from glpi_mcp.errors import GLPIError


def crit(field: str, op: str, value=None, link: str = "AND") -> Criterion:
    return Criterion(field=field, op=op, value=value, link=link)


def test_rsql_traduz_operadores():
    assert _rsql([crit("status", "equals", 1)]) == "status==1"
    assert _rsql([crit("status", "notequals", 1)]) == "status!=1"
    assert _rsql([crit("name", "contains", "server")]) == "name=ilike=*server*"
    assert _rsql([crit("name", "beginswith", "srv")]) == "name=ilike=srv*"
    assert _rsql([crit("name", "endswith", "01")]) == "name=ilike=*01"
    assert _rsql([crit("date_creation", "lessthan", "2026-01-01")]) == "date_creation=lt=2026-01-01"
    assert _rsql([crit("comment", "isnull")]) == "comment=isnull="
    assert _rsql([crit("comment", "isnotnull")]) == "comment=notnull="


def test_rsql_usa_ponto_e_virgula_para_and_e_virgula_para_or():
    """Lexer do GLPI: ';' é AND e ',' é OR. Trocar os dois inverte a busca."""
    assert _rsql([crit("status", "equals", 1), crit("priority", "equals", 5)]) == \
        "status==1;priority==5"
    assert _rsql([crit("status", "equals", 1), crit("status", "equals", 2, link="OR")]) == \
        "status==1,status==2"


def test_rsql_protege_valor_com_caractere_de_sintaxe():
    """Valor com ';' ou ',' quebraria a expressão se fosse solto."""
    assert _rsql([crit("name", "equals", "srv, prod")]) == 'name=="srv, prod"' 
    assert _rsql([crit("name", "equals", 'a"b')]) == 'name=="a\\"b"'


def test_under_nao_existe_na_v2_e_avisa():
    with pytest.raises(GLPIError) as err:
        _rsql([crit("entities_id", "under", 1)])
    assert "legada" in str(err.value)


def hl_handler(extra=None):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api.php/token":
            return jr({"access_token": "AT", "expires_in": 3600, "token_type": "Bearer"})
        if path == "/api.php/doc.json":
            return jr({
                "paths": {
                    "/Assistance/Ticket": {}, "/Assistance/Ticket/{id}": {},
                    "/CustomNamespace/MeuAtivo": {},
                },
                "components": {"schemas": {"Ticket": {"properties": {
                    "id": {"type": "integer"}, "name": {"type": "string", "description": "Título"},
                }}}},
            })
        if extra:
            resp = extra(request)
            if resp is not None:
                return resp
        return jr({"results": [{"id": 1, "name": "chamado"}], "total": 1})

    return handler


async def test_token_oauth_e_pedido_uma_vez_e_reaproveitado():
    client = HLClient(hl_settings())
    rec = attach(client, hl_handler())

    await client.search("Ticket")
    await client.search("Ticket")

    assert rec.count("/api.php/token") == 1, "o token não deveria ser pedido de novo"


async def test_busca_monta_filter_start_e_limit():
    client = HLClient(hl_settings())
    rec = attach(client, hl_handler())

    await client.search("Ticket", criteria=[crit("status", "equals", 2)], limit=10, offset=20)

    params = dict(rec.last().url.params)
    assert rec.last().url.path == "/api.php/v2/Assistance/Ticket"
    assert params["filter"] == "status==2"
    assert params["start"] == "20"
    assert params["limit"] == "10"


async def test_rota_desconhecida_e_aprendida_do_openapi():
    """Instalação com plugin tem namespace que o mapa estático não conhece."""
    client = HLClient(hl_settings())
    rec = attach(client, hl_handler())

    await client.search("MeuAtivo")

    assert rec.last().url.path == "/api.php/v2/CustomNamespace/MeuAtivo"


async def test_openapi_indisponivel_nao_derruba_o_servidor():
    """Doc desabilitada é comum; o mapa estático tem de bastar."""
    def extra(request: httpx.Request):
        if request.url.path == "/api.php/doc.json":
            return jr({"detail": "not found"}, 404)
        return None

    client = HLClient(hl_settings())
    rec = attach(client, hl_handler(extra))

    await client.search("Ticket")

    assert rec.last().url.path == "/api.php/v2/Assistance/Ticket"


async def test_itemtype_sem_namespace_explica_o_conserto():
    def extra(request: httpx.Request):
        if request.url.path == "/api.php/doc.json":
            return jr({"paths": {}, "components": {}})
        return None

    client = HLClient(hl_settings())
    attach(client, hl_handler(extra))

    with pytest.raises(GLPIError) as err:
        await client.search("CoisaNova")
    assert "GLPI_HL_ROUTES" in str(err.value)


async def test_kb_usa_a_rota_article():
    client = HLClient(hl_settings())
    rec = attach(client, hl_handler())

    await client.search("KBArticle")

    assert rec.last().url.path == "/api.php/v2/Knowledgebase/Article"


async def test_update_usa_patch():
    """A v2 atualiza com PATCH; PUT devolveria 405."""
    client = HLClient(hl_settings(read_only=False))
    rec = attach(client, hl_handler())

    await client.update_item("Ticket", 5, {"priority": 4})

    assert rec.last().method == "PATCH"
    assert rec.last().url.path == "/api.php/v2/Assistance/Ticket/5"


async def test_create_recupera_o_id_do_header_location():
    """POST na v2 responde 201 com Location e corpo vazio."""
    def extra(request: httpx.Request):
        if request.method == "POST" and request.url.path.endswith("/Assistance/Ticket"):
            return httpx.Response(201, headers={"Location": "/api.php/v2/Assistance/Ticket/321"})
        return None

    client = HLClient(hl_settings(read_only=False))
    attach(client, hl_handler(extra))

    out = await client.create_item("Ticket", {"name": "x", "content": "y"})

    assert out["id"] == 321


async def test_sub_item_vai_para_a_timeline():
    client = HLClient(hl_settings(read_only=False))
    rec = attach(client, hl_handler())

    await client.add_sub_item("Ticket", 5, "followup", {"content": "nota"})

    assert rec.last().url.path == "/api.php/v2/Assistance/Ticket/5/Timeline/Followup"


async def test_token_recusado_explica_o_que_conferir():
    def handler(request: httpx.Request) -> httpx.Response:
        return jr({"error": "invalid_client"}, 401)

    client = HLClient(hl_settings())
    attach(client, handler)

    with pytest.raises(GLPIError) as err:
        await client.search("Ticket")
    assert "GLPI_OAUTH_CLIENT_ID" in str(err.value)
