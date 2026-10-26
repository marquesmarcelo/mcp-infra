#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# set-zabbix-token.sh — troca o api_token do zabbix-mcp validando antes.
#
# Pergunta o token sem ecoar e verifica três coisas contra o Zabbix real:
#   1. leitura funciona            (host.get responde)
#   2. enxerga hosts               (permissão de grupo no user group)
#   3. escrita está BLOQUEADA      (host.create negado pelo role)
# Só grava no config.toml se as três passarem.
#
#   ./set-zabbix-token.sh
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"

CFG="zabbix-mcp-server/config.toml"
[[ -f $CFG ]] || { echo "ERRO: $CFG não existe"; exit 1; }

BASE=$(grep -A20 '\[zabbix.production\]' "$CFG" | grep -m1 '^url' | cut -d'"' -f2)
API="${BASE%/}/api_jsonrpc.php"
echo "Zabbix : $API"
read -rsp "Token  : " TOK; echo
[[ -n $TOK ]] || { echo "ERRO: token vazio"; exit 1; }

echo
echo "Validando..."
RESULT=$(docker compose exec -T -e API="$API" -e TOK="$TOK" zabbix-mcp python - <<'PY' 2>/dev/null
import json, os, ssl, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE

def call(method, params):
    body = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    req = urllib.request.Request(os.environ["API"], data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json-rpc",
                 "Authorization": "Bearer " + os.environ["TOK"]})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=20, context=ctx).read())
    except Exception as e:
        return {"error": {"message": type(e).__name__, "data": str(e)[:120]}}

out = {}
r = call("host.get", {"output": ["hostid"], "limit": 5})
out["read_ok"]   = "result" in r
out["read_err"]  = (r.get("error") or {}).get("data", "")
out["hosts"]     = len(r.get("result", [])) if "result" in r else 0

# host.create com params vazios: se o role permitir, falha na validação de
# parâmetros (nada é criado); se negar, falha na permissão. Seguro nos dois casos.
w = call("host.create", {})
werr = ((w.get("error") or {}).get("data", "") + " " + (w.get("error") or {}).get("message", "")).lower()
out["write_blocked"] = ("no permissions" in werr or "not allowed" in werr or "denied" in werr)
out["write_err"] = werr[:140]
print(json.dumps(out))
PY
)
[[ -n $RESULT ]] || { echo "FALHOU: não obtive resposta do Zabbix."; exit 1; }

read_ok=$(jq -r .read_ok <<<"$RESULT"); hosts=$(jq -r .hosts <<<"$RESULT")
wblock=$(jq -r .write_blocked <<<"$RESULT")

printf '  leitura (host.get)      %s\n' "$([[ $read_ok == true ]] && echo OK || echo "FALHOU: $(jq -r .read_err <<<"$RESULT")")"
printf '  hosts visíveis          %s\n' "$hosts"
printf '  escrita (host.create)   %s\n' "$([[ $wblock == true ]] && echo "BLOQUEADA (correto)" || echo "PERMITIDA -> role não está read-only")"

[[ $read_ok == true ]] || { echo; echo "Nada foi gravado."; exit 1; }
if [[ "$hosts" == "0" ]]; then
  echo; echo "FALHOU: token lê a API mas não enxerga nenhum host."
  echo "        Falta permissão Read em grupos de host no user group. Nada foi gravado."; exit 1
fi
if [[ $wblock != true ]]; then
  echo; echo "FALHOU: a API aceitou host.create — o role ainda permite escrita."
  echo "        Detalhe: $(jq -r .write_err <<<"$RESULT")"
  echo "        Ajuste o role (API methods -> Allow list -> *.get). Nada foi gravado."; exit 1
fi

cp "$CFG" "$CFG.bak"
python3 - "$TOK" <<'PY'
import pathlib, re, sys
tok = sys.argv[1]
p = pathlib.Path("zabbix-mcp-server/config.toml"); t = p.read_text()
t = re.sub(r'^api_token\s*=\s*".*"$', f'api_token = "{tok}"', t, count=1, flags=re.M)
p.write_text(t)
PY
echo
echo "OK: token validado e gravado (backup em $CFG.bak)."
echo "Aplique com:  docker compose up -d --no-deps --force-recreate zabbix-mcp"
echo "Para o k8s :  python3 k8s/make-secrets.py"
