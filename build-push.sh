#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# build-push.sh — constrói as imagens dos MCP servers e publica no Harbor.
#
#   docker login harbor-internal.dpu.def.br    # LDAP: seu usuário de rede
#   ./build-push.sh                            # build + push de todas as imagens
#   ./build-push.sh wazuh-mcp                  # só uma (ou várias, por nome)
#   ./build-push.sh --mirror                   # + espelha imagens de terceiros
#   ./build-push.sh --dry-run                  # mostra o que faria, sem fazer
#
# A versão é NOSSA, não a do projeto upstream: as imagens sobem sempre com a
# mesma tag, versionando a stack como um conjunto. Edite VERSION abaixo
# a cada publicação.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")"

# ═══════════════════════════════════════════════════════════════════════════
#  VERSÃO DA STACK — edite aqui a cada publicação
# ═══════════════════════════════════════════════════════════════════════════

VERSION="1.0.1"

# Tags extras publicadas junto. Ponha 0 para desligar.
TAG_WITH_SHA=1        # <VERSION>-<sha-do-commit>: distingue rebuilds da mesma
                      # versão e amarra a imagem ao código que a gerou
TAG_LATEST=0          # latest: tag móvel, não referencie em produção

# Destino
REGISTRY="harbor-internal.dpu.def.br"
PROJECT="mcp-infra"

# ═══════════════════════════════════════════════════════════════════════════

# Tudo acima pode ser sobrescrito por ambiente sem editar o arquivo:
#   VERSION=1.0.1 ./build-push.sh
VERSION="${VERSION_OVERRIDE:-$VERSION}"
REGISTRY="${REGISTRY_OVERRIDE:-$REGISTRY}"
PROJECT="${PROJECT_OVERRIDE:-$PROJECT}"
REPO="$REGISTRY/$PROJECT"

MIRROR=0; DRY=0; SELECTED=()
ALL_NAMES=(zabbix-mcp wazuh-mcp rancher-mcp glpi-mcp huawei-mcp openvas-mcp)
while [[ $# -gt 0 ]]; do
  case "$1" in
    --version)   VERSION="${2:?--version exige um valor}"; shift 2 ;;
    --version=*) VERSION="${1#*=}"; shift ;;
    --mirror)    MIRROR=1; shift ;;
    --dry-run)   DRY=1;    shift ;;
    -h|--help)   sed -n '2,17p' "$0"; exit 0 ;;
    -*) echo "flag desconhecida: $1 (use --help)"; exit 1 ;;
    *)  # nome de imagem
        ok=0; for n in "${ALL_NAMES[@]}"; do [[ $1 == "$n" ]] && ok=1; done
        [[ $ok -eq 1 ]] || { echo "imagem desconhecida: $1 (use: ${ALL_NAMES[*]})"; exit 1; }
        SELECTED+=("$1"); shift ;;
  esac
done
[[ ${#SELECTED[@]} -eq 0 ]] && SELECTED=("${ALL_NAMES[@]}")

# Docker aceita [A-Za-z0-9_][A-Za-z0-9._-]{0,127} numa tag.
[[ $VERSION =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$ ]] || {
  echo "ERRO: VERSION '$VERSION' não é uma tag Docker válida"; exit 1; }

run() { if [[ $DRY -eq 1 ]]; then echo "  [dry-run] $*"; else "$@"; fi; }
say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

# --- pré-voo -------------------------------------------------------------
docker info >/dev/null 2>&1 || { echo "ERRO: daemon do Docker indisponível"; exit 1; }
if [[ $DRY -eq 0 ]] && ! grep -q "$REGISTRY" ~/.docker/config.json 2>/dev/null; then
  echo "AVISO: sem credencial salva para $REGISTRY. Rode antes: docker login $REGISTRY"; echo
fi
if ! grep -q 'no "notifications/session"' Wazuh-MCP-Server/src/wazuh_mcp_server/server.py 2>/dev/null; then
  echo "AVISO: Wazuh-MCP-Server está SEM o patch de conformidade com a spec MCP."
  echo "       git -C Wazuh-MCP-Server checkout fix/spec-compliant-sse-notifications"; echo
fi
# Mesma checagem para a Huawei. Sem o patch, a imagem sobe com verificação de
# TLS desligada e sem modo somente-leitura — exatamente o que não se quer num
# servidor que fala com o plano de controle da nuvem.
if ! grep -q 'HUAWEI_MCP_READ_ONLY' huawei-mcp-server/assets/utils/server.py 2>/dev/null; then
  echo "AVISO: huawei-mcp-server está SEM o patch de hardening do mcp-infra."
  echo "       git -C huawei-mcp-server checkout mcp-infra"
  echo "       (ou: git -C huawei-mcp-server apply ../0003-*.patch)"; echo
fi

BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

declare -A CTX=(
  [zabbix-mcp]=zabbix-mcp-server
  [wazuh-mcp]=Wazuh-MCP-Server
  [rancher-mcp]=rancher-mcp-server
  [glpi-mcp]=glpi-mcp-server
  [huawei-mcp]=huawei-mcp-server
  [openvas-mcp]=openvas-mcp-server
)
declare -A EXTRA=(
  [wazuh-mcp]="--target production"     # pula o stage de scan do Trivy
)
# Dockerfiles que aceitam ARG VERSION. Sem isso o rancher-mcp se identifica
# como "dev" no handshake MCP.
declare -A WANTS_VERSION_ARG=( [wazuh-mcp]=1 [rancher-mcp]=1 )

say "versão da stack: $VERSION"
if [[ ${#SELECTED[@]} -lt ${#ALL_NAMES[@]} ]]; then
  say "build parcial: ${SELECTED[*]}"
  echo "     (as tags das demais são preservadas em images.lock)"
else
  : > images.lock
fi

upsert_lock() {  # upsert_lock <chave> <valor>  — substitui a linha ou acrescenta
  local k=$1 v=$2
  # Em dry-run nada é construído nem publicado; gravar aqui faria o
  # images.lock afirmar que uma imagem existe no Harbor, e o prepare.sh
  # injetaria essa tag nos manifestos — ImagePullBackOff na hora do apply.
  if [[ $DRY -eq 1 ]]; then
    echo "  [dry-run] images.lock: ${k}=${v}"
    return
  fi
  [[ -f images.lock ]] || : > images.lock
  grep -v "^${k}=" images.lock > images.lock.tmp 2>/dev/null || true
  echo "${k}=${v}" >> images.lock.tmp
  mv images.lock.tmp images.lock
}

for name in "${SELECTED[@]}"; do
  dir="${CTX[$name]}"
  primary="$REPO/$name:$VERSION"
  tags=(-t "$primary")

  if [[ $TAG_WITH_SHA -eq 1 ]]; then
    sha=$(git -C "$dir" rev-parse --short=10 HEAD 2>/dev/null || echo nogit)
    # Repositório com alteração não commitada gera imagem não reproduzível.
    [[ -n "$(git -C "$dir" status --porcelain -- . 2>/dev/null | grep -v '^?? ')" ]] && sha="${sha}-dirty"
    tags+=(-t "$REPO/$name:$VERSION-$sha")
  fi
  [[ $TAG_LATEST -eq 1 ]] && tags+=(-t "$REPO/$name:latest")

  args=()
  [[ -n "${WANTS_VERSION_ARG[$name]:-}" ]] && args+=(--build-arg "VERSION=$VERSION" --build-arg "BUILD_DATE=$BUILD_DATE")

  say "build $name"
  # shellcheck disable=SC2086
  run docker build ${EXTRA[$name]:-} "${args[@]}" "${tags[@]}" "$dir"

  for t in "${tags[@]}"; do
    [[ $t == "-t" ]] && continue
    say "push  $t"
    run docker push "$t"
  done
  upsert_lock "$name" "$primary"
done

# --- espelhamento das imagens de terceiros -------------------------------
# Só necessário se os nós do cluster não alcançam ghcr.io / docker.io.
if [[ $MIRROR -eq 1 ]]; then
  for pair in \
    "ghcr.io/ibm/mcp-context-forge:v1.0.8=mcp-context-forge:v1.0.8" \
    "postgres:17-alpine=postgres:17-alpine" \
    "redis:8-alpine=redis:8-alpine"
  do
    src="${pair%%=*}"; dst="$REPO/${pair#*=}"
    say "espelha $src -> $dst"
    run docker pull "$src"; run docker tag "$src" "$dst"; run docker push "$dst"
    upsert_lock "mirror:${pair#*=}" "$dst"
  done
fi

echo
say "tags que vão para os manifestos (images.lock):"
sed 's/^/    /' images.lock
echo
say "próximo passo: ./k8s/prepare.sh"
