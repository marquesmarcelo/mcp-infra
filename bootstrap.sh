#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# bootstrap.sh — registra os MCP servers no ContextForge e cria os
# virtual servers por perfil (soc-n1 = leitura, soc-ops = tudo).
# Idempotente: rode quantas vezes quiser.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"

[[ -f .env ]] || { echo "ERRO: .env não existe. Faça: cp .env.example .env"; exit 1; }
# Carrega apenas as chaves usadas aqui — evita que qualquer valor solto no
# .env quebre o source (ou execute algo).
eval "$(grep -E '^(GATEWAY_PORT|PLATFORM_ADMIN_EMAIL|ADMIN_TOKEN_EXPIRY|ZABBIX_MCP_TOKEN|WAZUH_MCP_API_KEY|GLPI_MCP_TOKEN|HUAWEI_MCP_TOKEN)=' .env \
        | sed -E 's/[[:space:]]+#.*$//; s/^([A-Z_]+)=(.*)$/export \1=\2/')"

GW="http://127.0.0.1:${GATEWAY_PORT:-4444}"
: "${PLATFORM_ADMIN_EMAIL:?PLATFORM_ADMIN_EMAIL não definido no .env}"

# Verbos que caracterizam tool de escrita/ação. Tudo que casar fica FORA do soc-n1.
WRITE_RE='^(create|add|delete|remove|update|set|put|patch|exec|run|restart|start|stop|scale|install|uninstall|upgrade|rollback|apply|enable|disable|import|write|edit|move|copy|kill|drain|cordon|evict|rotate|reset|acknowledge|ack|close|assign|trigger|invoke|send|push|deploy)|(_action|active_response|activeresponse)'

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
api() { # api METHOD PATH [JSON]
  local m=$1 p=$2 d=${3:-}
  if [[ -n $d ]]; then
    curl -sS -X "$m" "$GW$p" -H "Authorization: Bearer $TOKEN" \
         -H 'Content-Type: application/json' -d "$d"
  else
    curl -sS -X "$m" "$GW$p" -H "Authorization: Bearer $TOKEN"
  fi
}
# A API devolve lista crua ou envelope paginado, dependendo da query.
unwrap() { jq 'if type=="array" then . else (.data // .items // []) end'; }

# ── 1. Espera o gateway subir ─────────────────────────────────────────────
say "Aguardando o gateway em $GW ..."
for i in $(seq 1 60); do
  if curl -sf "$GW/health" >/dev/null 2>&1; then break; fi
  [[ $i -eq 60 ]] && { echo "ERRO: gateway não respondeu em 120s. Veja: docker compose logs mcpgateway"; exit 1; }
  sleep 2
done
say "Gateway no ar."

# ── 2. Emite o JWT de administração ───────────────────────────────────────
say "Gerando token de admin para $PLATFORM_ADMIN_EMAIL ..."
TOKEN=$(docker compose exec -T mcpgateway \
          python3 -m mcpgateway.utils.create_jwt_token \
          -u "$PLATFORM_ADMIN_EMAIL" -e "${ADMIN_TOKEN_EXPIRY:-10080}" \
        | tr -d '\r' | tail -n1 | tr -d '[:space:]')
[[ -n $TOKEN ]] || { echo "ERRO: não consegui gerar o JWT."; exit 1; }

# ── 3. Registra os MCP servers como gateways federados ────────────────────
register() { # register NOME URL DESCRICAO AUTH_TYPE AUTH_TOKEN
  local name=$1 url=$2 desc=$3 atype=$4 atoken=${5:-}
  local existing
  existing=$(api GET "/gateways?limit=0" | unwrap | jq -r --arg n "$name" '.[] | select(.name==$n) | .id' | head -n1)
  if [[ -n $existing ]]; then
    say "gateway '$name' já registrado (id=$existing)"
    return
  fi
  local body
  body=$(jq -n --arg n "$name" --arg u "$url" --arg d "$desc" --arg a "$atype" --arg t "$atoken" \
    '{name:$n, url:$u, description:$d, transport:"STREAMABLEHTTP", tags:["soc"]}
     + (if $a=="bearer" then {auth_type:"bearer", auth_token:$t} else {auth_type:"none"} end)')
  local out; out=$(api POST "/gateways" "$body")
  if jq -e '.id' >/dev/null 2>&1 <<<"$out"; then
    say "gateway '$name' registrado (id=$(jq -r .id <<<"$out"))"
  else
    # Backend fora do ar não deve abortar o bootstrap: os demais continuam.
    printf '\033[1;33m!!\033[0m gateway %s NÃO registrado: %s\n' "$name" "$(jq -r '.detail // .message // tostring' <<<"$out" | head -c 90)"
    FALHAS+=("$name")
  fi
}
FALHAS=()

register zabbix  http://zabbix-mcp:8080/mcp  "Zabbix — monitoramento de infraestrutura" bearer "${ZABBIX_MCP_TOKEN:-}"
register wazuh   http://wazuh-mcp:3000/mcp   "Wazuh — SIEM/XDR"                         bearer "${WAZUH_MCP_API_KEY:-}"
register rancher http://rancher-mcp:8080/mcp "Rancher — clusters Kubernetes"            none
register glpi    http://glpi-mcp:8080/mcp    "GLPI — chamados e inventário"              bearer "${GLPI_MCP_TOKEN:-}"
register netbox  http://netbox-mcp:8000/mcp  "NetBox — DCIM/IPAM, fonte de verdade de rede"  bearer "${NETBOX_MCP_TOKEN:-}"

# Huawei Cloud: um gateway por serviço. Todos em somente-leitura por
# construção — o servidor só registra operação GET/HEAD.
register huawei-ecs  http://huawei-ecs:8080/mcp    "Huawei Cloud — computação — instâncias, flavors, grupos" bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-evs  http://huawei-evs:8080/mcp    "Huawei Cloud — disco — volumes e snapshots"  bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-vpc  http://huawei-vpc:8080/mcp    "Huawei Cloud — rede — VPCs, subnets, security groups" bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-eip  http://huawei-eip:8080/mcp    "Huawei Cloud — IPs elásticos e bandwidth"    bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-elb  http://huawei-elb:8080/mcp    "Huawei Cloud — balanceadores de carga"       bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-cce  http://huawei-cce:8080/mcp    "Huawei Cloud — Kubernetes gerenciado"        bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-swr  http://huawei-swr:8080/mcp    "Huawei Cloud — registry de imagens"          bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-ces  http://huawei-ces:8080/mcp    "Huawei Cloud — métricas (Cloud Eye)"         bearer "${HUAWEI_MCP_TOKEN:-}"
register huawei-lts  http://huawei-lts:8080/mcp    "Huawei Cloud — logs (Log Tank Service)"      bearer "${HUAWEI_MCP_TOKEN:-}"

if [[ ${#FALHAS[@]} -gt 0 ]]; then
  printf '\033[1;33m!!\033[0m %s backend(s) não registrados: %s\n' "${#FALHAS[@]}" "${FALHAS[*]}"
fi

# ── 4. Espera a descoberta de tools ───────────────────────────────────────
say "Aguardando descoberta de tools ..."
for i in $(seq 1 30); do
  N=$(api GET "/tools?limit=0" | unwrap | jq 'length')
  [[ ${N:-0} -gt 0 ]] && break
  sleep 2
done
TOOLS=$(api GET "/tools?limit=0" | unwrap)
say "$(jq 'length' <<<"$TOOLS") tools descobertas."
jq -r 'group_by(.gatewaySlug)[] | "    \(.[0].gatewaySlug // "?"): \(length) tools"' <<<"$TOOLS"

# ── 5. Classifica leitura x escrita ───────────────────────────────────────
# A separação fica em soc-n1.allowlist. A heurística só gera o rascunho na
# primeira execução; depois disso o arquivo revisado por você é a autoridade.
CLS=$(jq -c . <<<"$TOOLS" | ./classify-tools.py soc-n1.allowlist)
ALL_IDS=$(jq -c '.all_ids' <<<"$CLS")
RO_IDS=$(jq -c '.readonly_ids' <<<"$CLS")

say "Classificação: $(jq -r .source <<<"$CLS")"
say "soc-n1 = $(jq -r .readonly_count <<<"$CLS") tools de leitura | $(jq -r .write_count <<<"$CLS") excluídas"

DFLAG=$(jq -r '.desc_flagged | length' <<<"$CLS")
if [[ $DFLAG -gt 0 ]]; then
  printf '\033[1;33m!!\033[0m %s tool(s) com nome de leitura mas descrição de escrita — audite:\n' "$DFLAG"
  jq -r '.desc_flagged[] | "      " + .' <<<"$CLS"
fi

SUSP=$(jq -r '.suspicious | length' <<<"$CLS")
if [[ $SUSP -gt 0 ]]; then
  printf '\033[1;33m!!\033[0m %s tool(s) na allowlist que parecem ESCRITA — audite:\n' "$SUSP"
  jq -r '.suspicious[] | "      " + .' <<<"$CLS"
fi

mkserver() { # mkserver NOME DESCRICAO TOOL_IDS_JSON
  local name=$1 desc=$2 ids=$3 existing
  existing=$(api GET "/servers?limit=0" | unwrap | jq -r --arg n "$name" '.[] | select(.name==$n) | .id' | head -n1)
  local payload
  payload=$(jq -n --arg n "$name" --arg d "$desc" --argjson t "$ids" \
    '{name:$n, description:$d, associated_tools:$t, tags:["soc"]}')
  if [[ -n $existing ]]; then
    # PUT /servers/{id} recebe o ServerUpdate direto (corpo plano)
    api PUT "/servers/$existing" "$payload" >/dev/null
    say "virtual server '$name' atualizado (id=$existing)"
    echo "$existing"
    return
  fi
  # POST /servers embute o ServerCreate sob a chave "server" (FastAPI embed)
  local out; out=$(api POST "/servers" "$(jq -n --argjson s "$payload" '{server:$s}')")
  if jq -e '.id' >/dev/null 2>&1 <<<"$out"; then
    say "virtual server '$name' criado"
    jq -r .id <<<"$out"
  else
    echo "ERRO ao criar '$name': $out" >&2; exit 1
  fi
}

N1_ID=$(mkserver "soc-n1"  "Triagem SOC — somente leitura (Zabbix, Wazuh, Rancher)" "$RO_IDS"  | tail -n1)
OPS_ID=$(mkserver "soc-ops" "Operação SOC — leitura + ações"                        "$ALL_IDS" | tail -n1)

# ── 6. Saída ──────────────────────────────────────────────────────────────
cat <<EOF

────────────────────────────────────────────────────────────────────────────
 Admin UI   : $GW/admin   (login: $PLATFORM_ADMIN_EMAIL)
 soc-n1     : $GW/servers/$N1_ID/mcp
 soc-ops    : $GW/servers/$OPS_ID/mcp

 Conectar o Claude Code ao perfil de triagem:

   claude mcp add -t http soc-n1 $GW/servers/$N1_ID/mcp \\
     -H "Authorization: Bearer \$MCP_TOKEN"

 Token atual (validade ${ADMIN_TOKEN_EXPIRY:-10080} min) — exporte antes:

   export MCP_TOKEN=$TOKEN
────────────────────────────────────────────────────────────────────────────
EOF
