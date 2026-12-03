#!/usr/bin/env python3
"""
Gera k8s/secrets.yaml a partir do .env da raiz, do .env do Wazuh e do
config.toml do Zabbix. Não depende de kubectl.

  python3 k8s/make-secrets.py
  kubectl apply -f k8s/secrets.yaml

O arquivo gerado contém segredos em base64 (que NÃO é criptografia).
Não versione. Para produção, considere SealedSecrets ou External Secrets.
"""
import base64, os, pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
NS   = "mcp-infra"
OUT  = ROOT / "k8s" / "secrets.yaml"

def load_env(path):
    d = {}
    if not path.exists(): return d
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k, v = line.split("=", 1)
        v = re.sub(r"\s+#.*$", "", v).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        d[k.strip()] = v
    return d

root  = load_env(ROOT / ".env")
wazuh = load_env(ROOT / "Wazuh-MCP-Server" / ".env")

missing = [k for k in ("JWT_SECRET_KEY", "AUTH_ENCRYPTION_SECRET", "POSTGRES_PASSWORD",
                       "PLATFORM_ADMIN_PASSWORD", "ZABBIX_MCP_TOKEN", "WAZUH_MCP_API_KEY",
                       "RANCHER_MCP_RANCHER_TOKEN", "GLPI_URL", "GLPI_MCP_TOKEN",
                       ) if not root.get(k)]
if missing:
    sys.exit("ERRO: faltando no .env: " + ", ".join(missing))

if not (root.get("WAZUH_INDEXER_HOST") or wazuh.get("WAZUH_INDEXER_HOST")):
    print("AVISO: WAZUH_INDEXER_HOST não definido. O wazuh-mcp sobe, mas as tools\n"
          "       de busca de alertas/eventos no índice não vão funcionar.", file=sys.stderr)

if not (root.get("NETBOX_URL") and root.get("NETBOX_TOKEN") and root.get("NETBOX_MCP_TOKEN")):
    print("AVISO: NETBOX_URL/NETBOX_TOKEN/NETBOX_MCP_TOKEN incompletos. O Secret sai\n"
          "       vazio e o netbox-mcp fica em CrashLoop. Remova 37-mcp-netbox.yaml\n"
          "       do kustomization.yaml se não for usar NetBox.", file=sys.stderr)

tem_glpi10 = root.get("GLPI_APP_TOKEN") or root.get("GLPI_USER_TOKEN")
tem_glpi11 = root.get("GLPI_OAUTH_CLIENT_ID") and root.get("GLPI_OAUTH_CLIENT_SECRET")
if not (tem_glpi10 or tem_glpi11):
    print("AVISO: nenhuma credencial de GLPI no .env. Para o GLPI 10 preencha\n"
          "       GLPI_APP_TOKEN + GLPI_USER_TOKEN; para o GLPI 11,\n"
          "       GLPI_OAUTH_CLIENT_ID + GLPI_OAUTH_CLIENT_SECRET. Sem isso o\n"
          "       glpi-mcp recusa o boot.", file=sys.stderr)

if root.get("GLPI_URL") and not root.get("GLPI_APP_TOKEN"):
    print("AVISO: GLPI_APP_TOKEN vazio. O glpi-mcp sobe, mas a maioria das\n"
          "       instalações do GLPI exige o App-Token e responde\n"
          "       ERROR_APP_TOKEN_PARAMETERS_MISSING a todas as chamadas.\n"
          "       Configurar → Geral → API → Clientes da API.", file=sys.stderr)

if not root.get("HUAWEI_PROJECT_ID"):
    print("AVISO: HUAWEI_PROJECT_ID não definido. Os servidores da Huawei sobem,\n"
          "       mas 76% das tools vão recusar a chamada por falta de project_id.\n"
          "       Rode ./set-huawei-credentials.sh — ele descobre e grava.", file=sys.stderr)

if len(root["PLATFORM_ADMIN_PASSWORD"]) < 22:
    print("AVISO: PLATFORM_ADMIN_PASSWORD tem menos de 22 caracteres. O ContextForge\n"
          "       exige 22+ para conta privilegiada e vai forçar a troca no 1º login.",
          file=sys.stderr)

def b64(s): return base64.b64encode(s.encode()).decode()

def secret(name, data):
    lines = [f"apiVersion: v1", "kind: Secret",
             f"metadata:\n  name: {name}\n  namespace: {NS}",
             "type: Opaque", "data:"]
    for k, v in data.items():
        lines.append(f"  {k}: {b64(v)}")
    return "\n".join(lines)

pg = root["POSTGRES_PASSWORD"]
blocks = [
    secret("mcp-gateway-secrets", {
        "JWT_SECRET_KEY":          root["JWT_SECRET_KEY"],
        "AUTH_ENCRYPTION_SECRET":  root["AUTH_ENCRYPTION_SECRET"],
        "POSTGRES_PASSWORD":       pg,
        "DATABASE_URL":            f"postgresql+psycopg://mcp:{pg}@gw-postgres:5432/mcp",
        "PLATFORM_ADMIN_PASSWORD": root["PLATFORM_ADMIN_PASSWORD"],
        "BASIC_AUTH_PASSWORD":     root.get("BASIC_AUTH_PASSWORD", pg),
    }),
    secret("mcp-zabbix-secrets", {"MCP_AUTH_TOKEN": root["ZABBIX_MCP_TOKEN"]}),
    secret("mcp-zabbix-config",  {"config.toml": (ROOT / "zabbix-mcp-server" / "config.toml").read_text()}),
    secret("mcp-wazuh-secrets", {k: v for k, v in {
        "WAZUH_HOST":               root.get("WAZUH_HOST", ""),
        "WAZUH_PORT":               root.get("WAZUH_PORT", "55000"),
        "WAZUH_USER":               root.get("WAZUH_USER", ""),
        "WAZUH_PASS":               root.get("WAZUH_PASS", ""),
        "WAZUH_VERIFY_SSL":         root.get("WAZUH_VERIFY_SSL", "true"),
        "AUTH_SECRET_KEY":          root["WAZUH_AUTH_SECRET_KEY"],
        "MCP_API_KEY":              root["WAZUH_MCP_API_KEY"],
        "MCP_API_KEY_SCOPES":       root.get("WAZUH_MCP_API_KEY_SCOPES", "wazuh:read"),
        "TOKEN_LIFETIME_HOURS":     root.get("WAZUH_TOKEN_LIFETIME_HOURS", "24"),
        "ALLOWED_ORIGINS":          root.get("WAZUH_ALLOWED_ORIGINS", ""),
        # Indexer: o .env da raiz manda; o do subprojeto é só fallback para
        # quem ainda não migrou.
        "WAZUH_INDEXER_HOST":       root.get("WAZUH_INDEXER_HOST")       or wazuh.get("WAZUH_INDEXER_HOST", ""),
        "WAZUH_INDEXER_PORT":       root.get("WAZUH_INDEXER_PORT")       or wazuh.get("WAZUH_INDEXER_PORT", ""),
        "WAZUH_INDEXER_USER":       root.get("WAZUH_INDEXER_USER")       or wazuh.get("WAZUH_INDEXER_USER", ""),
        "WAZUH_INDEXER_PASS":       root.get("WAZUH_INDEXER_PASS")       or wazuh.get("WAZUH_INDEXER_PASS", ""),
        "WAZUH_INDEXER_SSL":        root.get("WAZUH_INDEXER_SSL")        or wazuh.get("WAZUH_INDEXER_SSL", ""),
        "WAZUH_INDEXER_VERIFY_SSL": root.get("WAZUH_INDEXER_VERIFY_SSL") or wazuh.get("WAZUH_INDEXER_VERIFY_SSL", ""),
    }.items() if v != ""}),
    # GLPI: as credenciais do GLPI e o bearer do gateway. Só as chaves
    # preenchidas entram — o servidor deduz a geração da API pela credencial
    # presente, e mandar as duas vazias o faria recusar o boot.
    secret("mcp-glpi-secrets", {k: v for k, v in {
        "GLPI_URL":                 root["GLPI_URL"],
        "GLPI_API_FLAVOR":          root.get("GLPI_API_FLAVOR", "auto"),
        "GLPI_VERIFY_SSL":          root.get("GLPI_VERIFY_SSL", "true"),
        "GLPI_APP_TOKEN":           root.get("GLPI_APP_TOKEN", ""),
        "GLPI_USER_TOKEN":          root.get("GLPI_USER_TOKEN", ""),
        "GLPI_OAUTH_CLIENT_ID":     root.get("GLPI_OAUTH_CLIENT_ID", ""),
        "GLPI_OAUTH_CLIENT_SECRET": root.get("GLPI_OAUTH_CLIENT_SECRET", ""),
        "GLPI_OAUTH_USER":          root.get("GLPI_OAUTH_USER", ""),
        "GLPI_OAUTH_PASSWORD":      root.get("GLPI_OAUTH_PASSWORD", ""),
        "GLPI_MCP_TOKEN":           root["GLPI_MCP_TOKEN"],
        # A postura (read-only, abertura de chamado, remoção) NÃO entra aqui:
        # ela vive no Deployment, onde é revisável em code review. `env` tem
        # precedência sobre `envFrom` no Kubernetes, então duplicar só criaria
        # duas fontes de verdade divergindo em silêncio.
    }.items() if v != ""}),
    # Huawei: a mesma Secret serve os 9 Deployments; o que muda entre eles é
    # só HUAWEI_MCP_SERVICE, que fica no manifesto.
    secret("mcp-huawei-secrets", {
        "HUAWEI_ACCESS_KEY": root.get("HUAWEI_ACCESS_KEY", ""),
        "HUAWEI_SECRET_KEY": root.get("HUAWEI_SECRET_KEY", ""),
        "HUAWEI_REGION":     root.get("HUAWEI_REGION", "sa-brazil-1"),
        "HUAWEI_MCP_TOKEN":  root.get("HUAWEI_MCP_TOKEN", ""),
        # Só entram se preenchidos: chave vazia numa Secret vira string vazia,
        # que o servidor trataria como "definido".
        **{k: v for k, v in {
            "HUAWEI_PROJECT_ID":        root.get("HUAWEI_PROJECT_ID", ""),
            "HUAWEI_DOMAIN_ID":         root.get("HUAWEI_DOMAIN_ID", ""),
            "HUAWEI_VERIFY_SSL":        root.get("HUAWEI_VERIFY_SSL", ""),
            "HUAWEI_ENDPOINT_OVERRIDE": root.get("HUAWEI_ENDPOINT_OVERRIDE", ""),
        }.items() if v != ""},
    }),
    secret("mcp-ragflow-secrets", {k: v for k, v in {
        "ELASTIC_PASSWORD": root.get("RAGFLOW_ES_PASSWORD", ""),
        "MYSQL_PASSWORD":   root.get("RAGFLOW_MYSQL_PASSWORD", ""),
        "MINIO_USER":       root.get("RAGFLOW_MINIO_USER", "rag_flow"),
        "MINIO_PASSWORD":   root.get("RAGFLOW_MINIO_PASSWORD", ""),
        "REDIS_PASSWORD":   root.get("RAGFLOW_REDIS_PASSWORD", ""),
        # Vazia até o primeiro boot; sem ela o container sobe sem o MCP.
        "RAGFLOW_API_KEY":  root.get("RAGFLOW_API_KEY", ""),
        "REGISTER_ENABLED": root.get("RAGFLOW_REGISTER_ENABLED", "1"),
    }.items() if v != ""}),
    secret("mcp-openvas-secrets", {k: v for k, v in {
        "GVM_HOST":          root.get("OPENVAS_GVM_HOST", ""),
        "GVM_USERNAME":      root.get("OPENVAS_GVM_USERNAME", ""),
        "GVM_PASSWORD":      root.get("OPENVAS_GVM_PASSWORD", ""),
        "GVM_TLS":           root.get("OPENVAS_GVM_TLS", "true"),
        "GVM_TLS_NO_VERIFY": root.get("OPENVAS_GVM_TLS_NO_VERIFY", ""),
        "MCP_API_KEYS":      root.get("OPENVAS_MCP_API_KEYS", ""),
    }.items() if v != ""}),
    secret("mcp-netbox-secrets", {k: v for k, v in {
        "NETBOX_URL":   root.get("NETBOX_URL", ""),
        "NETBOX_TOKEN": root.get("NETBOX_TOKEN", ""),
        # O container lê MCP_AUTH_TOKEN; no .env a variável segue o padrão
        # <SISTEMA>_MCP_TOKEN dos outros, como em ZABBIX_MCP_TOKEN.
        "MCP_AUTH_TOKEN": root.get("NETBOX_MCP_TOKEN", ""),
        "VERIFY_SSL":   root.get("NETBOX_VERIFY_SSL", "true"),
    }.items() if v != ""}),
    secret("mcp-rancher-secrets", {
        "RANCHER_MCP_RANCHER_SERVER_URL": root["RANCHER_MCP_RANCHER_SERVER_URL"],
        "RANCHER_MCP_RANCHER_TOKEN":      root["RANCHER_MCP_RANCHER_TOKEN"],
        "RANCHER_MCP_TLS_INSECURE":       root.get("RANCHER_MCP_TLS_INSECURE", "false"),
    }),
]

OUT.write_text("# GERADO por k8s/make-secrets.py — NÃO VERSIONAR.\n" + "\n---\n".join(blocks) + "\n")
os.chmod(OUT, 0o600)
print(f"escrito {OUT} (modo 600) com {len(blocks)} Secrets")
