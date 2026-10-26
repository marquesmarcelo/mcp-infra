#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# set-indexer-credentials.sh — define usuário/senha do Wazuh Indexer no .env.
#
# Pergunta a senha sem ecoar, valida contra o Indexer de verdade e só grava se
# a leitura dos índices de alerta funcionar. Assim o .env nunca fica com uma
# credencial que só vai falhar mais tarde, dentro de uma tool.
#
#   ./set-indexer-credentials.sh [usuario]        # padrão: mcp-wazuh
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env ]] || { echo "ERRO: .env não existe"; exit 1; }

USER_IN="${1:-mcp-wazuh}"
HOST=$(grep '^WAZUH_INDEXER_HOST=' .env | cut -d= -f2-)
PORT=$(grep '^WAZUH_INDEXER_PORT=' .env | cut -d= -f2-)
: "${HOST:?WAZUH_INDEXER_HOST não definido no .env}"
PORT="${PORT:-9200}"

echo "Indexer : https://$HOST:$PORT"
echo "Usuário : $USER_IN"
read -rsp "Senha   : " PASS; echo

probe() {  # probe <caminho> -> imprime o código HTTP
  docker compose exec -T -e U="$USER_IN" -e P="$PASS" -e B="https://$HOST:$PORT" wazuh-mcp \
    sh -c "curl -sk -u \"\$U:\$P\" -o /dev/null -w '%{http_code}' \"\$B/$1\"" 2>/dev/null
}

echo
echo "Validando..."
root=$(probe "")
idx=$(probe "wazuh-alerts-*/_search?size=1")
printf '  raiz do cluster            HTTP %s\n' "$root"
printf '  busca em wazuh-alerts-*    HTTP %s\n' "$idx"

case "$idx" in
  200) ;;
  401) echo; echo "FALHOU: 401 — usuário ou senha incorretos. Nada foi gravado."; exit 1 ;;
  403) echo; echo "FALHOU: 403 — credencial válida, mas sem permissão de leitura em"
       echo "        wazuh-alerts-*. Mapeie o role no Wazuh Dashboard:"
       echo "        Security -> Roles mapping. Nada foi gravado."; exit 1 ;;
  *)   echo; echo "FALHOU: HTTP $idx inesperado. Nada foi gravado."; exit 1 ;;
esac

# grava só depois de validar
python3 - "$USER_IN" "$PASS" <<'PY'
import pathlib, re, sys
user, pw = sys.argv[1], sys.argv[2]
p = pathlib.Path(".env"); t = p.read_text()
# aspas simples preservam ; ^ $ e afins na interpolação do compose
t = re.sub(r"^WAZUH_INDEXER_USER=.*$", f"WAZUH_INDEXER_USER={user}", t, flags=re.M)
t = re.sub(r"^WAZUH_INDEXER_PASS=.*$", "WAZUH_INDEXER_PASS='" + pw.replace("'", "'\\''") + "'", t, flags=re.M)
p.write_text(t)
PY
chmod 600 .env
echo
echo "OK: credencial validada e gravada no .env."
echo "Aplique com:  docker compose up -d --no-deps --force-recreate wazuh-mcp"
echo "Para o k8s :  python3 k8s/make-secrets.py"
