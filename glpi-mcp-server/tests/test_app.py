"""O servidor montado: autenticação de borda, sondas e o próprio protocolo MCP."""
from __future__ import annotations

import json

import httpx
import pytest
from conftest import SEARCH_OPTIONS, attach, jr, make_settings, with_session
from starlette.testclient import TestClient

from glpi_mcp import app as app_module

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": "Bearer tok",
}


def build(**over):
    settings = make_settings(**over)
    asgi, backend, registered = app_module.build(settings)
    return asgi, backend, registered


def rpc(client: TestClient, method: str, params=None, ident=1, headers=None):
    body = {"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers=headers or MCP_HEADERS)


def payload(response: httpx.Response) -> dict:
    """A resposta pode vir como JSON puro ou como um evento SSE."""
    text = response.text
    if text.lstrip().startswith("{"):
        return response.json()
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"resposta não é JSON-RPC: {text[:200]}")


def test_health_nao_exige_token_e_nao_toca_no_glpi():
    """A sonda do Docker roda sem credencial; ela não pode depender do GLPI."""
    asgi, _, _ = build()
    with TestClient(asgi) as client:
        resp = client.get("/health")

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["read_only"] is True
    assert body["tools"]["read"] > 0
    assert body["tools"]["write"] == 0


def test_mcp_sem_token_e_recusado():
    asgi, _, _ = build()
    with TestClient(asgi) as client:
        resp = rpc(client, "tools/list", headers={k: v for k, v in MCP_HEADERS.items()
                                                  if k != "Authorization"})

    assert resp.status_code == 401


def test_mcp_com_token_errado_e_recusado():
    asgi, _, _ = build()
    with TestClient(asgi) as client:
        resp = rpc(client, "tools/list", headers=MCP_HEADERS | {"Authorization": "Bearer errado"})

    assert resp.status_code == 401


def test_sem_token_configurado_o_mcp_fica_aberto():
    """Documentado e avisado no log: só vale em rede fechada."""
    asgi, _, _ = build(auth_token="")
    with TestClient(asgi) as client:
        resp = rpc(client, "tools/list",
                   headers={k: v for k, v in MCP_HEADERS.items() if k != "Authorization"})

    assert resp.status_code != 401


def test_tools_list_devolve_as_tools_de_leitura():
    asgi, _, registered = build(read_only=True)
    with TestClient(asgi) as client:
        resp = rpc(client, "tools/list")

    assert resp.status_code == 200
    tools = payload(resp)["result"]["tools"]
    nomes = {t["name"] for t in tools}

    assert "ticket_search" in nomes
    assert "field_catalog_list" in nomes
    assert not {n for n in nomes if n.endswith(("_create", "_update", "_add", "_delete"))}
    assert nomes == set(registered["read"])


def test_tools_list_expoe_escrita_quando_a_trava_abre():
    asgi, _, _ = build(read_only=False)
    with TestClient(asgi) as client:
        tools = payload(rpc(client, "tools/list"))["result"]["tools"]

    nomes = {t["name"] for t in tools}
    assert "ticket_create" in nomes
    assert "item_delete" not in nomes, "remoção exige a segunda trava"


def test_schema_da_tool_preserva_os_parametros():
    """É o schema que o gateway federa e o modelo lê para chamar direito."""
    asgi, _, _ = build()
    with TestClient(asgi) as client:
        tools = payload(rpc(client, "tools/list"))["result"]["tools"]

    ticket = next(t for t in tools if t["name"] == "ticket_search")
    props = ticket["inputSchema"]["properties"]

    assert {"text", "status", "criteria", "limit", "offset"} <= set(props)
    assert ticket["description"], "descrição vazia deixa o modelo adivinhando"


def test_tools_call_chega_no_glpi_e_devolve_o_resultado(legacy_handler):
    asgi, backend, _ = build()
    attach(backend, legacy_handler)

    with TestClient(asgi) as client:
        resp = rpc(client, "tools/call", {
            "name": "ticket_search",
            "arguments": {"status": "aberto", "limit": 5},
        })

    result = payload(resp)["result"]
    assert not result.get("isError"), result
    conteudo = json.loads(result["content"][0]["text"])
    assert conteudo["rows"] == [{"name": "Servidor fora do ar", "id": 42, "status": 2}]


def test_tools_call_de_escrita_em_read_only_nao_existe(legacy_handler):
    asgi, backend, _ = build(read_only=True)
    attach(backend, legacy_handler)

    with TestClient(asgi) as client:
        resp = rpc(client, "tools/call",
                   {"name": "ticket_create", "arguments": {"name": "x", "content": "y"}})

    body = payload(resp)
    erro = json.dumps(body, ensure_ascii=False).lower()
    assert "unknown tool" in erro or body.get("error"), body


def test_erro_do_glpi_volta_como_mensagem_e_nao_traceback():
    asgi, backend, _ = build()
    attach(backend, lambda r: (
        jr({"session_token": "S1"}) if r.url.path.endswith("/initSession")
        else jr(["ERROR_RIGHT_MISSING", "perfil sem direito"], 403)
    ))

    with TestClient(asgi) as client:
        resp = rpc(client, "tools/call",
                   {"name": "ticket_get", "arguments": {"ticket_id": 1}})

    texto = json.dumps(payload(resp), ensure_ascii=False)
    assert "perfil sem direito" in texto
    assert "Traceback" not in texto


def test_ready_reflete_o_estado_do_glpi(legacy_handler):
    asgi, backend, _ = build()
    attach(backend, legacy_handler)

    with TestClient(asgi) as client:
        indisponivel = client.get("/ready")

    # O handler de teste não simula getFullSession: o /ready tem de reportar
    # 503 em vez de mentir que está pronto.
    assert indisponivel.status_code == 503
    assert "error" in indisponivel.json()["glpi"]


def test_ready_fica_pronto_quando_o_glpi_responde():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/initSession"):
            return jr({"session_token": "S1"})
        if request.url.path.endswith("/getFullSession"):
            return jr({"session": {"glpiname": "svc_soc",
                                   "glpiactive_entity_name": "DPU",
                                   "glpiactiveprofile": {"name": "Observador"}}})
        return jr(SEARCH_OPTIONS)

    asgi, backend, _ = build()
    attach(backend, handler)

    with TestClient(asgi) as client:
        resp = client.get("/ready")

    assert resp.status_code == 200
    assert resp.json()["glpi"]["user"] == "svc_soc"


def test_host_do_gateway_e_aceito_mesmo_com_bind_em_loopback():
    """Regressão: o SDK liga proteção de DNS rebinding sozinho quando o bind é
    127.0.0.1, e aí o Host do gateway (`glpi-mcp:8080`) leva 421. A postura
    tem de vir da configuração, não do endereço de bind."""
    asgi, _, _ = build(host="127.0.0.1")
    with TestClient(asgi, base_url="http://glpi-mcp:8080") as client:
        resp = rpc(client, "tools/list")

    assert resp.status_code == 200, resp.text[:200]


def test_allowed_hosts_liga_a_checagem_quando_configurado():
    # Um app por cliente: o session manager do transporte só pode ser
    # iniciado uma vez por instância.
    with TestClient(build(allowed_hosts=("glpi-mcp:8080",))[0],
                    base_url="http://glpi-mcp:8080") as client:
        permitido = rpc(client, "tools/list")
    with TestClient(build(allowed_hosts=("glpi-mcp:8080",))[0],
                    base_url="http://intruso.example") as client:
        recusado = rpc(client, "tools/list")

    assert permitido.status_code == 200
    assert recusado.status_code == 421


def test_abertura_de_chamado_aparece_no_tools_list_em_modo_leitura():
    asgi, _, _ = build(read_only=True, allow_ticket_create=True)
    with TestClient(asgi) as client:
        nomes = {t["name"] for t in payload(rpc(client, "tools/list"))["result"]["tools"]}

    assert "ticket_create" in nomes
    assert "ticket_update" not in nomes
    assert "ticket_solution_add" not in nomes


def test_abertura_de_chamado_chega_no_glpi_em_modo_leitura(legacy_handler):
    """Ponta a ponta: read-only ligado, e ainda assim o POST sai."""
    asgi, backend, _ = build(read_only=True, allow_ticket_create=True)
    rec = attach(backend, with_session(lambda r: jr({"id": 4242, "message": ""})))

    with TestClient(asgi) as client:
        resp = rpc(client, "tools/call", {
            "name": "ticket_create",
            "arguments": {"name": "Alerta Wazuh: brute force em srv-app01",
                          "content": "Disparado pela regra 5712.", "type": 1},
        })

    result = payload(resp)["result"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"])["id"] == 4242
    criado = rec.find("/apirest.php/Ticket")
    assert criado.method == "POST"
