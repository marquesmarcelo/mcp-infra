#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# set-huawei-credentials.sh — define AK/SK e região da Huawei Cloud no .env.
#
# Pergunta o SK sem ecoar, sobe um container descartável do serviço ECS e faz
# uma chamada real. Só grava se a chamada funcionar — o .env nunca fica com
# credencial que só vai falhar depois, dentro de uma tool.
#
#   ./set-huawei-credentials.sh [regiao]        # padrão: valor atual do .env
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env ]] || { echo "ERRO: .env não existe"; exit 1; }

atual() { grep "^$1=" .env | cut -d= -f2- | tr -d '"'"'"''; }
REGIAO="${1:-$(atual HUAWEI_REGION)}"
REGIAO="${REGIAO:-sa-brazil-1}"
OVERRIDE="$(atual HUAWEI_ENDPOINT_OVERRIDE || true)"

echo "Região  : $REGIAO"
[[ -n $OVERRIDE ]] && echo "Endpoint: $OVERRIDE (nuvem privada)"
echo
echo "AK/SK — console → Minhas credenciais → Chaves de acesso"
read -rp  "Access Key (AK) : " AK
read -rsp "Secret Key (SK) : " SK; echo
[[ -n $AK && -n $SK ]] || { echo "ERRO: AK e SK são obrigatórios."; exit 1; }

docker image inspect huawei-mcp-server:local >/dev/null 2>&1 || {
  echo "Construindo a imagem primeiro..."
  docker build -q -t huawei-mcp-server:local huawei-mcp-server >/dev/null
}

NOME="huawei-cred-check-$$"
PORTA=18097
limpar() { docker rm -f "$NOME" >/dev/null 2>&1 || true; }
trap limpar EXIT

echo
echo "Subindo um ECS descartável para testar..."
docker run -d --name "$NOME" -p "$PORTA:8080" \
  -e HUAWEI_MCP_SERVICE=iam \
  -e HUAWEI_ACCESS_KEY="$AK" -e HUAWEI_SECRET_KEY="$SK" \
  -e HUAWEI_REGION="$REGIAO" \
  ${OVERRIDE:+-e HUAWEI_ENDPOINT_OVERRIDE="$OVERRIDE"} \
  -e HUAWEI_VERIFY_SSL="$(atual HUAWEI_VERIFY_SSL || echo true)" \
  -e HUAWEI_MCP_TOKEN=verificacao \
  huawei-mcp-server:local >/dev/null

for i in $(seq 1 40); do
  curl -sf "http://127.0.0.1:$PORTA/health" >/dev/null 2>&1 && break
  [[ $i -eq 40 ]] && { echo "FALHOU: o container não respondeu."; docker logs "$NOME" 2>&1 | tail -5; exit 1; }
  sleep 0.5
done

echo "Consultando os projetos da conta (IAM)..."
RESP=$(curl -s -m 60 -X POST "http://127.0.0.1:$PORTA/mcp" \
  -H 'Authorization: Bearer verificacao' -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"KeystoneListAuthProjects","arguments":{}}}')

VEREDITO=$(RESP="$RESP" python3 - <<'PY'
import json, os
bruto = os.environ.get("RESP", "")
corpo = bruto if bruto.lstrip().startswith("{") else next(
    (l[5:] for l in bruto.splitlines() if l.startswith("data:")), "")
try:
    d = json.loads(corpo)
except Exception:
    print("INDEFINIDO|resposta ilegível: " + bruto[:200]); raise SystemExit

texto = json.dumps(d, ensure_ascii=False)
if d.get("error"):
    print("ERRO|" + str(d["error"])[:300]); raise SystemExit
for marcador, diag in (
    ("MISSING_CREDENTIALS", "AK/SK não chegaram ao servidor"),
    ("APIGW.0301",          "assinatura recusada — AK ou SK incorretos"),
    ("Incorrect IAM authentication", "AK/SK inválidos para este domínio"),
    ("policy doesn't allow", "credencial válida, mas sem permissão para listar projetos"),
    ("Verification code",    "a conta exige verificação adicional"),
    ("HostUnreachable",      "endpoint inalcançável desta máquina"),
    ("Name or service not known", "DNS não resolveu o endpoint"),
    ("certificate verify failed", "TLS recusado — veja HUAWEI_VERIFY_SSL"),
):
    if marcador.lower() in texto.lower():
        print("ERRO|" + diag); raise SystemExit
res = d.get("result", {})
if res.get("isError"):
    print("ERRO|" + texto[:300]); raise SystemExit

# Extrai os projetos: é deles que sai o HUAWEI_PROJECT_ID, exigido por 76%
# das operações e impossível de o agente adivinhar.
conteudo = "".join(c.get("text", "") for c in res.get("content", []))
try:
    projetos = json.loads(conteudo).get("projects", [])
except Exception:
    projetos = []
resumo = ";".join(f"{p.get('name')}={p.get('id')}" for p in projetos if p.get("id"))
print("OK|" + (resumo or texto[:160]))
PY
) || true

STATUS="${VEREDITO%%|*}"; DETALHE="${VEREDITO#*|}"
echo
case "$STATUS" in
  OK)
    echo "  credencial aceita pela Huawei."
    PROJETO=""
    if [[ $DETALHE == *"="* ]]; then
      echo "  projetos visíveis:"
      IFS=';' read -ra PROJS <<< "$DETALHE"
      for pr in "${PROJS[@]}"; do printf '    %s\n' "$pr"; done
      # O project_id certo é o do nome igual à região.
      for pr in "${PROJS[@]}"; do
        [[ ${pr%%=*} == "$REGIAO" ]] && PROJETO="${pr#*=}"
      done
      if [[ -n $PROJETO ]]; then
        echo "  project_id de $REGIAO: $PROJETO"
      else
        echo "  AVISO: nenhum projeto com o nome '$REGIAO'. Defina HUAWEI_PROJECT_ID à mão."
      fi
    fi
    ;;
  *)  echo "FALHOU: $DETALHE"; echo; echo "Nada foi gravado no .env."; exit 1 ;;
esac

python3 - "$AK" "$SK" "$REGIAO" "${PROJETO:-}" <<'PY'
import pathlib, re, sys
ak, sk, regiao, projeto = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
p = pathlib.Path(".env"); t = p.read_text()
pares = [("HUAWEI_ACCESS_KEY", ak), ("HUAWEI_SECRET_KEY", sk), ("HUAWEI_REGION", regiao)]
if projeto:
    pares.append(("HUAWEI_PROJECT_ID", projeto))
for chave, valor in pares:
    t, n = re.subn(rf"^{chave}=.*$", f"{chave}={valor}", t, flags=re.M)
    if not n:
        t = t.rstrip("\n") + f"\n{chave}={valor}\n"
p.write_text(t)
PY
chmod 600 .env

echo
echo "OK: credencial validada e gravada no .env."
echo "Aplique com:  docker compose up -d \$(docker compose config --services | grep '^huawei-')"
echo "              ./bootstrap.sh"
echo "Para o k8s :  python3 k8s/make-secrets.py"
