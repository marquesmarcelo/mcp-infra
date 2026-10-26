#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# grant-zabbix-readonly.sh — dá permissão de LEITURA em todos os grupos de
# host e de template ao grupo de usuário do MCP.
#
# O Zabbix não tem wildcard nem "todos os grupos" nas permissões de grupo de
# usuário: é uma regra por grupo. Com 156 grupos, pela interface é inviável.
#
#   ./grant-zabbix-readonly.sh [nome-do-grupo]     # padrão: mcp_read_only
#
# Usa o api_token do config.toml, que precisa ter permissão de escrita — ou
# seja, rode ANTES de trocar o token pelo do mcp-zabbix.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"

GROUP="${1:-mcp_read_only}"
CFG="zabbix-mcp-server/config.toml"
BASE=$(grep -A20 '\[zabbix.production\]' "$CFG" | grep -m1 '^url' | cut -d'"' -f2)
API="${BASE%/}/api_jsonrpc.php"
TOK=$(grep -m1 '^api_token' "$CFG" | cut -d'"' -f2)

echo "Zabbix : $API"
echo "Grupo  : $GROUP"
echo

PLAN=$(docker compose exec -T -e API="$API" -e TOK="$TOK" -e G="$GROUP" zabbix-mcp python - <<'PY' 2>/dev/null
import json, os, ssl, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
def call(m,p):
    b={"jsonrpc":"2.0","method":m,"params":p,"id":1}
    r=urllib.request.Request(os.environ["API"],data=json.dumps(b).encode(),
        headers={"Content-Type":"application/json-rpc","Authorization":"Bearer "+os.environ["TOK"]})
    return json.loads(urllib.request.urlopen(r,timeout=30,context=ctx).read())

ug = call("usergroup.get", {"output":["usrgrpid","name"],"filter":{"name":os.environ["G"]},
      "selectHostGroupRights":"extend","selectTemplateGroupRights":"extend"}).get("result",[])
if not ug:
    print(json.dumps({"error": f"grupo de usuário '{os.environ['G']}' não existe"})); raise SystemExit
g = ug[0]
hg = [x["groupid"] for x in call("hostgroup.get", {"output":["groupid"]}).get("result",[])]
tg = [x["groupid"] for x in call("templategroup.get", {"output":["groupid"]}).get("result",[])]
print(json.dumps({"usrgrpid": g["usrgrpid"],
                  "existing_host": len(g.get("hostgroup_rights") or []),
                  "existing_tpl":  len(g.get("templategroup_rights") or []),
                  "hostgroups": len(hg), "templategroups": len(tg)}))
PY
)
err=$(jq -r '.error // empty' <<<"$PLAN"); [[ -n $err ]] && { echo "ERRO: $err"; exit 1; }

echo "  grupos de host     : $(jq -r .hostgroups <<<"$PLAN")   (regras hoje: $(jq -r .existing_host <<<"$PLAN"))"
echo "  grupos de template : $(jq -r .templategroups <<<"$PLAN")   (regras hoje: $(jq -r .existing_tpl <<<"$PLAN"))"
echo

# usergroup.update SUBSTITUI as listas de permissão. Não sobrescreve um grupo
# que já tenha regras sem consentimento explícito.
if [[ "$(jq -r .existing_host <<<"$PLAN")" != "0" || "$(jq -r .existing_tpl <<<"$PLAN")" != "0" ]]; then
  echo "AVISO: '$GROUP' já tem regras. A atualização SUBSTITUI as listas inteiras."
fi
echo "Vai conceder LEITURA (permission=2) em todos os grupos acima para '$GROUP'."
read -rp "Confirma? digite 'sim': " ok
[[ $ok == "sim" ]] || { echo "Cancelado. Nada foi alterado."; exit 0; }

docker compose exec -T -e API="$API" -e TOK="$TOK" -e G="$GROUP" zabbix-mcp python - <<'PY' 2>/dev/null
import json, os, ssl, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
def call(m,p):
    b={"jsonrpc":"2.0","method":m,"params":p,"id":1}
    r=urllib.request.Request(os.environ["API"],data=json.dumps(b).encode(),
        headers={"Content-Type":"application/json-rpc","Authorization":"Bearer "+os.environ["TOK"]})
    return json.loads(urllib.request.urlopen(r,timeout=60,context=ctx).read())

gid = call("usergroup.get", {"output":["usrgrpid"],"filter":{"name":os.environ["G"]}})["result"][0]["usrgrpid"]
hg = [{"id": x["groupid"], "permission": 2} for x in call("hostgroup.get", {"output":["groupid"]})["result"]]
tg = [{"id": x["groupid"], "permission": 2} for x in call("templategroup.get", {"output":["groupid"]})["result"]]
r = call("usergroup.update", {"usrgrpid": gid, "hostgroup_rights": hg, "templategroup_rights": tg})
if "error" in r:
    print("ERRO:", json.dumps(r["error"])); raise SystemExit(1)

chk = call("usergroup.get", {"output":["name"],"usrgrpids":[gid],
      "selectHostGroupRights":"extend","selectTemplateGroupRights":"extend"})["result"][0]
h = chk.get("hostgroup_rights") or []; t = chk.get("templategroup_rights") or []
print(f"OK: {len(h)} grupos de host e {len(t)} de template concedidos.")
print("    todos como leitura:", all(str(x['permission'])=='2' for x in h+t))
PY
