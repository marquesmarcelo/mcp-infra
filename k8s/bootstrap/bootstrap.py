#!/usr/bin/env python3
"""
Registra os MCP servers no ContextForge e cria os virtual servers por perfil.
Porte do bootstrap.sh para rodar como Job no cluster: só stdlib, sem bash,
jq ou docker. Idempotente — pode rodar em toda atualização.

Variáveis esperadas:
  GATEWAY_URL            http://mcpgateway:4444
  PLATFORM_ADMIN_EMAIL   identidade usada para emitir o JWT de administração
  JWT_SECRET_KEY         mesmo segredo do gateway (vem da Secret)
  ZABBIX_MCP_TOKEN       bearer do zabbix-mcp
  WAZUH_MCP_API_KEY      API key do wazuh-mcp (usada direto como bearer)
  GLPI_MCP_TOKEN         bearer do glpi-mcp
  NETBOX_MCP_TOKEN       bearer do netbox-mcp
  HUAWEI_MCP_TOKEN       bearer dos servidores da Huawei
"""
import json, os, shutil, subprocess, sys, time, urllib.error, urllib.request

GW    = os.environ.get("GATEWAY_URL", "http://mcpgateway:4444").rstrip("/")
EMAIL = os.environ["PLATFORM_ADMIN_EMAIL"]
ALLOWLIST_SRC = "/config/soc-n1.allowlist"
CLASSIFY_SRC  = "/config/classify-tools.py"

def say(*a): print("==>", *a, flush=True)

def http(method, url, token=None, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"} if data else {}
    if token: h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: return e.code, json.loads(raw)
        except Exception: return e.code, {"detail": raw[:500]}

def unwrap(v):
    if isinstance(v, list): return v
    if isinstance(v, dict): return v.get("data") or v.get("items") or []
    return []

def wait_health():
    say("aguardando o gateway em", GW)
    for i in range(120):
        try:
            with urllib.request.urlopen(GW + "/health", timeout=5) as r:
                if r.status == 200:
                    say("gateway no ar"); return
        except Exception:
            pass
        time.sleep(2)
    sys.exit("ERRO: gateway não respondeu em 240s")

def admin_token():
    # O util lê JWT_SECRET_KEY do ambiente; -e em minutos.
    out = subprocess.run(
        [sys.executable, "-m", "mcpgateway.utils.create_jwt_token", "-u", EMAIL, "-e", "60"],
        capture_output=True, text=True, check=True)
    tok = out.stdout.strip().splitlines()[-1].strip()
    if not tok: sys.exit("ERRO: não consegui emitir o JWT de administração")
    return tok

def register(tok, name, url, desc, auth_token=None):
    st, body = http("GET", f"{GW}/gateways?limit=0", tok)
    for g in unwrap(body):
        if g.get("name") == name:
            if auth_token:                       # renova credencial a cada run
                http("PUT", f"{GW}/gateways/{g['id']}", tok,
                     {"auth_type": "bearer", "auth_token": auth_token})
            say(f"gateway '{name}' já registrado (id={g['id']})")
            return
    payload = {"name": name, "url": url, "description": desc,
               "transport": "STREAMABLEHTTP", "tags": ["soc"]}
    payload.update({"auth_type": "bearer", "auth_token": auth_token}
                   if auth_token else {"auth_type": "none"})
    st, body = http("POST", f"{GW}/gateways", tok, payload)
    if st not in (200, 201, 202) or not body or "id" not in body:
        sys.exit(f"ERRO ao registrar '{name}': {st} {body}")
    say(f"gateway '{name}' registrado (id={body['id']})")

def classify(tools):
    # ConfigMap monta read-only; classify-tools.py pode precisar escrever a
    # allowlist, então trabalhamos numa cópia em /tmp.
    shutil.copy(CLASSIFY_SRC, "/tmp/classify-tools.py")
    allow = "/tmp/soc-n1.allowlist"
    if os.path.exists(ALLOWLIST_SRC):
        shutil.copy(ALLOWLIST_SRC, allow)
    out = subprocess.run([sys.executable, "/tmp/classify-tools.py", allow],
                         input=json.dumps(tools), capture_output=True, text=True, check=True)
    return json.loads(out.stdout)

def mkserver(tok, name, desc, ids):
    payload = {"name": name, "description": desc, "associated_tools": ids, "tags": ["soc"]}
    st, body = http("GET", f"{GW}/servers?limit=0", tok)
    for s in unwrap(body):
        if s.get("name") == name:
            http("PUT", f"{GW}/servers/{s['id']}", tok, payload)   # corpo plano
            say(f"virtual server '{name}' atualizado (id={s['id']})")
            return s["id"]
    st, body = http("POST", f"{GW}/servers", tok, {"server": payload})  # FastAPI embed
    if st not in (200, 201) or not body or "id" not in body:
        sys.exit(f"ERRO ao criar '{name}': {st} {body}")
    say(f"virtual server '{name}' criado (id={body['id']})")
    return body["id"]

def main():
    wait_health()
    tok = admin_token()

    register(tok, "zabbix",  "http://zabbix-mcp:8080/mcp",  "Zabbix — monitoramento de infraestrutura", os.environ.get("ZABBIX_MCP_TOKEN"))
    register(tok, "wazuh",   "http://wazuh-mcp:3000/mcp",   "Wazuh — SIEM/XDR", os.environ.get("WAZUH_MCP_API_KEY"))
    register(tok, "rancher", "http://rancher-mcp:8080/mcp", "Rancher — clusters Kubernetes")
    register(tok, "glpi",    "http://glpi-mcp:8080/mcp",    "GLPI — chamados e inventário", os.environ.get("GLPI_MCP_TOKEN"))
    register(tok, "netbox",  "http://netbox-mcp:8000/mcp",  "NetBox — DCIM/IPAM, fonte de verdade de rede", os.environ.get("NETBOX_MCP_TOKEN"))

    # Huawei Cloud: um gateway por serviço, todos somente-leitura por construção.
    hw = os.environ.get("HUAWEI_MCP_TOKEN")
    register(tok, "huawei-ecs", "http://huawei-ecs:8080/mcp", "Huawei Cloud — computação", hw)
    register(tok, "huawei-evs", "http://huawei-evs:8080/mcp", "Huawei Cloud — disco", hw)
    register(tok, "huawei-vpc", "http://huawei-vpc:8080/mcp", "Huawei Cloud — rede", hw)
    register(tok, "huawei-eip", "http://huawei-eip:8080/mcp", "Huawei Cloud — IP elástico", hw)
    register(tok, "huawei-elb", "http://huawei-elb:8080/mcp", "Huawei Cloud — balanceador", hw)
    register(tok, "huawei-cce", "http://huawei-cce:8080/mcp", "Huawei Cloud — Kubernetes", hw)
    register(tok, "huawei-swr", "http://huawei-swr:8080/mcp", "Huawei Cloud — registry", hw)
    register(tok, "huawei-ces", "http://huawei-ces:8080/mcp", "Huawei Cloud — métricas", hw)
    register(tok, "huawei-lts", "http://huawei-lts:8080/mcp", "Huawei Cloud — logs", hw)

    say("aguardando descoberta de tools")
    tools = []
    for _ in range(60):
        _, body = http("GET", f"{GW}/tools?limit=0", tok)   # limit=0 = tudo
        tools = unwrap(body)
        if tools: break
        time.sleep(2)
    say(f"{len(tools)} tools descobertas")

    cls = classify(tools)
    say("classificação:", cls["source"])
    say(f"soc-n1 = {cls['readonly_count']} de leitura | {cls['write_count']} excluídas")
    for k, label in (("desc_flagged", "descrição sugere escrita"), ("suspicious", "nome sugere escrita")):
        if cls.get(k):
            print(f"!! {len(cls[k])} tool(s) na allowlist — {label}, audite:", flush=True)
            for n in cls[k]: print("     ", n, flush=True)

    n1  = mkserver(tok, "soc-n1",  "Triagem SOC — somente leitura", cls["readonly_ids"])
    ops = mkserver(tok, "soc-ops", "Operação SOC — leitura + ações", cls["all_ids"])
    # URL pública para o cliente: vem do APP_DOMAIN do gateway, não hardcoded.
    pub = os.environ.get("PUBLIC_URL") or os.environ.get("APP_DOMAIN") or GW
    print(f"\nsoc-n1 : {pub}/servers/{n1}/mcp")
    print(f"soc-ops: {pub}/servers/{ops}/mcp")

main()
