#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# set-glpi-credentials.sh — define App-Token e User-Token do GLPI no .env.
#
# Pergunta os dois tokens sem ecoar, abre uma sessão de verdade no GLPI e só
# grava se ela funcionar. Também mostra com que usuário, perfil e entidade a
# credencial entra, e se ela tem direito de abrir chamado — é isso que decide
# se o `ticket_create` vai funcionar depois.
#
#   ./set-glpi-credentials.sh
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"
[[ -f .env ]] || { echo "ERRO: .env não existe. Faça: cp .env.example .env"; exit 1; }

URL=$(grep '^GLPI_URL=' .env | cut -d= -f2- | tr -d '"'"'"'')
: "${URL:?GLPI_URL não definido no .env}"
URL="${URL%/}"
API="$URL/apirest.php"

echo "GLPI: $API"
echo
# Valor já gravado vira padrão: Enter mantém o que está lá.
APP_ATUAL=$(atual GLPI_APP_TOKEN); UTOK_ATUAL=$(atual GLPI_USER_TOKEN)
echo "App-Token  — Configurar → Geral → aba API → Clientes da API"
read -rsp "App-Token  ${APP_ATUAL:+[Enter mantém o atual] }: " APP;  echo
APP="${APP:-$APP_ATUAL}"
echo "User-Token — Minhas configurações → aba Chaves de acesso remoto"
read -rsp "User-Token ${UTOK_ATUAL:+[Enter mantém o atual] }: " UTOK; echo
UTOK="${UTOK:-$UTOK_ATUAL}"
[[ -n $APP && -n $UTOK ]] || { echo "ERRO: os dois tokens são obrigatórios."; exit 1; }

req() {  # req <método> <caminho> [cabeçalho extra]... -> corpo no stdout, código no stderr
  curl -sS -k -m 15 -w '\n%{http_code}' -X "$1" "$API/$2" "${@:3}"
}

echo
echo "Abrindo sessão..."
OUT=$(req GET initSession -H "App-Token: $APP" -H "Authorization: user_token $UTOK")
CODE=$(tail -n1 <<<"$OUT"); BODY=$(sed '$d' <<<"$OUT")

if [[ $CODE != 200 ]]; then
  echo "FALHOU: HTTP $CODE"
  echo "  $BODY" | head -c 400; echo
  case "$BODY" in
    *ERROR_WRONG_APP_TOKEN*|*ERROR_APP_TOKEN*)
      echo
      echo "  O App-Token não confere. Confira em Configurar → Geral → API se o"
      echo "  cliente existe, está ATIVO, e se o intervalo de IPv4 dele inclui a"
      echo "  máquina de onde este comando está rodando." ;;
    *ERROR_LOGIN_PARAMETERS_MISSING*|*ERROR_GLPI_LOGIN*)
      echo
      echo "  O User-Token não confere, ou está vazio no GLPI. Regenere em"
      echo "  Minhas configurações → Chaves de acesso remoto e salve a página." ;;
    *ERROR_NOT_ALLOWED_IP*)
      echo
      echo "  O IP de origem está fora do intervalo permitido para este cliente." ;;
  esac
  echo; echo "Nada foi gravado no .env."
  exit 1
fi

SESSION=$(python3 -c 'import json,sys;print(json.load(sys.stdin).get("session_token",""))' <<<"$BODY")
[[ -n $SESSION ]] || { echo "FALHOU: sessão sem token. Nada foi gravado."; exit 1; }
echo "  sessão aberta."

# Quem é essa credencial, na prática.
FULL=$(req GET getFullSession -H "App-Token: $APP" -H "Session-Token: $SESSION" | sed '$d')
python3 - <<'PY' <<<"$FULL"
import json, sys
try:
    s = (json.load(sys.stdin) or {}).get("session", {})
except Exception:
    sys.exit(0)
print(f"  usuário  : {s.get('glpiname') or s.get('glpiID')}")
print(f"  perfil   : {(s.get('glpiactiveprofile') or {}).get('name')}")
print(f"  entidade : {s.get('glpiactive_entity_name')}")

# 1 = criar, na máscara de direitos do GLPI. Sem isso, ticket_create leva 403.
direitos = (s.get("glpiactiveprofile") or {}).get("ticket")
if isinstance(direitos, int):
    print(f"  chamado  : leitura={'sim' if direitos & 2 else 'não'} "
          f"criação={'sim' if direitos & 1 else 'NÃO — ticket_create vai levar 403'}")
PY

# Uma leitura real: valida o direito, não só a autenticação.
TICKETS=$(req GET "search/Ticket?range=0-0" -H "App-Token: $APP" -H "Session-Token: $SESSION")
TCODE=$(tail -n1 <<<"$TICKETS")
TOTAL=$(sed '$d' <<<"$TICKETS" | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("totalcount","?"))
except Exception: print("?")' 2>/dev/null || echo "?")
printf '  chamados visíveis: %s (HTTP %s)\n' "$TOTAL" "$TCODE"

req GET killSession -H "App-Token: $APP" -H "Session-Token: $SESSION" >/dev/null || true

if [[ $TCODE != 200 && $TCODE != 206 ]]; then
  echo
  echo "AVISO: a sessão abre, mas a busca de chamados devolveu HTTP $TCODE."
  echo "       O perfil provavelmente não tem leitura em Chamado."
  read -rp "Gravar mesmo assim? [s/N] " GO
  [[ ${GO,,} == s ]] || { echo "Nada foi gravado."; exit 1; }
fi

python3 - "$APP" "$UTOK" <<'PY'
import pathlib, re, sys
app, utok = sys.argv[1], sys.argv[2]
p = pathlib.Path(".env"); t = p.read_text()
for chave, valor in (("GLPI_APP_TOKEN", app), ("GLPI_USER_TOKEN", utok)):
    linha = f"{chave}={valor}"
    t, n = re.subn(rf"^{chave}=.*$", linha, t, flags=re.M)
    if not n:
        t = t.rstrip("\n") + f"\n{linha}\n"
# Servidor é GLPI 10: a API v2 não existe lá, e deixar em "auto" só adia o erro.
t = re.sub(r"^GLPI_API_FLAVOR=.*$", "GLPI_API_FLAVOR=10", t, flags=re.M)
p.write_text(t)
PY
chmod 600 .env

echo
echo "OK: credenciais validadas e gravadas no .env."
echo "Aplique com:  docker compose up -d --no-deps --force-recreate glpi-mcp"
echo "              ./bootstrap.sh"
echo "Para o k8s :  python3 k8s/make-secrets.py"
