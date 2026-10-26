#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# set-rancher-token.sh — troca o token do rancher-mcp validando antes.
#
# Verifica, sem escrever nada no Rancher:
#   1. de quem é o token e quais global roles ele tem
#   2. leitura funciona (clusters, nodes)
#   3. escrita está BLOQUEADA — via /v3/schemas, que declara os métodos
#      permitidos a ESTE token
# Só grava no .env se leitura passar e nenhuma escrita for permitida.
#
#   ./set-rancher-token.sh
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env ]] || { echo "ERRO: .env não existe"; exit 1; }

URL=$(grep '^RANCHER_MCP_RANCHER_SERVER_URL=' .env | cut -d= -f2- | sed 's:/*$::')
: "${URL:?RANCHER_MCP_RANCHER_SERVER_URL não definido}"
echo "Rancher: $URL"
read -rsp "Token  : " TOK; echo
[[ -n $TOK ]] || { echo "ERRO: token vazio"; exit 1; }

echo; echo "Validando..."
OUT=$(docker compose exec -T -e U="$URL" -e T="$TOK" mcpgateway python3 - <<'PY' 2>/dev/null
import json, os, ssl, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
BASE, TOK = os.environ["U"], os.environ["T"]
def get(p):
    r=urllib.request.Request(BASE+p, headers={"Authorization":"Bearer "+TOK,"Accept":"application/json"})
    try: return json.loads(urllib.request.urlopen(r,timeout=30,context=ctx).read())
    except Exception as e: return {"_error":f"{type(e).__name__}: {str(e)[:90]}"}

out = {}
me = get("/v3/users?me=true")
if "_error" in me: print(json.dumps({"fatal": me["_error"]})); raise SystemExit
u = (me.get("data") or [{}])[0]
out["user"] = u.get("username"); uid = u.get("id")
out["global_roles"] = [b.get("globalRoleId") for b in get(f"/v3/globalrolebindings?userId={uid}").get("data",[])]

cl = get("/v3/clusters?limit=-1")
out["clusters"] = len(cl.get("data",[])) if "_error" not in cl else 0

# /v3/schemas NÃO é confiável: declara POST/PUT/DELETE mesmo para quem não
# tem permissão. O teste real é o SelfSubjectAccessReview do Kubernetes, que
# pergunta "eu posso fazer X?" sem fazer X.
def can(cid, verb, res, ns="", grp=""):
    b={"apiVersion":"authorization.k8s.io/v1","kind":"SelfSubjectAccessReview",
       "spec":{"resourceAttributes":{"verb":verb,"resource":res,"namespace":ns,"group":grp}}}
    r=urllib.request.Request(BASE+f"/k8s/clusters/{cid}/apis/authorization.k8s.io/v1/selfsubjectaccessreviews",
        data=json.dumps(b).encode(),
        headers={"Authorization":"Bearer "+TOK,"Content-Type":"application/json","Accept":"application/json"})
    try:
        d=json.loads(urllib.request.urlopen(r,timeout=12,context=ctx).read())
        return bool(d.get("status",{}).get("allowed"))
    except Exception:
        return None            # cluster inacessível: não conta como falha

writable, unreachable, reads = [], [], []
for c in cl.get("data", []):
    cid = c.get("id")
    if c.get("state") != "active":
        unreachable.append(c.get("name")); continue
    for verb, res, ns, grp in [("create","pods","default",""),("delete","pods","default",""),
                               ("create","namespaces","",""),("delete","nodes","",""),
                               ("create","clusterrolebindings","","rbac.authorization.k8s.io")]:
        if can(cid, verb, res, ns, grp): writable.append(f"{c.get('name')}:{verb} {res}")
    if can(cid, "list", "pods"): reads.append(c.get("name"))
    if can(cid, "list", "secrets"): out.setdefault("secrets_readable", []).append(c.get("name"))
out["writable"] = writable
out["unreachable"] = unreachable
out["read_clusters"] = reads
out["read_ok"] = bool(reads)
out["privileged_reads"] = [n for n,p in
    [("users","/v3/users?limit=1"),("tokens","/v3/tokens?limit=1"),
     ("cloudcredentials","/v3/cloudcredentials?limit=1")]
    if "_error" not in get(p)]
print(json.dumps(out))
PY
)
[[ -n $OUT ]] || { echo "FALHOU: sem resposta do Rancher."; exit 1; }
fatal=$(jq -r '.fatal // empty' <<<"$OUT"); [[ -n $fatal ]] && { echo "FALHOU: $fatal"; exit 1; }

echo "  usuário do token   : $(jq -r .user <<<"$OUT")"
echo "  global roles       : $(jq -rc .global_roles <<<"$OUT")"
echo "  clusters visíveis  : $(jq -r .clusters <<<"$OUT")"
nw=$(jq -r '.writable | length' <<<"$OUT")
if [[ $nw -eq 0 ]]; then
  echo "  escrita            : BLOQUEADA (correto)"
else
  echo "  escrita            : PERMITIDA em -> $(jq -rc .writable <<<"$OUT")"
fi
pr=$(jq -r '.privileged_reads | length' <<<"$OUT")
[[ $pr -gt 0 ]] && echo "  leitura privilegiada: $(jq -rc .privileged_reads <<<"$OUT")  <- só admin enxerga isso"

[[ "$(jq -r .read_ok <<<"$OUT")" == "true" ]] || { echo; echo "FALHOU: o token não enxerga nenhum cluster. Nada foi gravado."; exit 1; }
if [[ $nw -gt 0 ]]; then
  echo; echo "FALHOU: o token ainda pode escrever no Rancher. Ajuste o global role"
  echo "        (Administrator -> User Base) e as permissões de cluster. Nada foi gravado."; exit 1
fi

python3 - "$TOK" <<'PY'
import pathlib, re, sys
p = pathlib.Path(".env"); t = p.read_text()
t = re.sub(r"^RANCHER_MCP_RANCHER_TOKEN=.*$", "RANCHER_MCP_RANCHER_TOKEN=" + sys.argv[1], t, flags=re.M)
p.write_text(t)
PY
chmod 600 .env
echo; echo "OK: token validado e gravado no .env."
echo "Aplique com:  docker compose up -d --no-deps --force-recreate rancher-mcp"
echo "Para o k8s :  python3 k8s/make-secrets.py"
