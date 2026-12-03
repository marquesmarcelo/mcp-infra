#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# k8s/prepare.sh — deixa os manifestos prontos para aplicar:
#   1. copia classify-tools.py e soc-n1.allowlist para k8s/bootstrap/
#      (kustomize não lê arquivo fora do próprio diretório)
#   2. injeta nos Deployments as tags publicadas em images.lock
#
# Rode depois de ./build-push.sh e sempre que a allowlist mudar.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")/.."

[[ -f images.lock ]] || { echo "ERRO: images.lock não existe. Rode ./build-push.sh antes."; exit 1; }

echo "==> sincronizando assets do bootstrap"
# Os dois arquivos em k8s/bootstrap/ são GERADOS daqui. Ficam versionados só
# porque o configMapGenerator do kustomize não lê fora do próprio diretório —
# e por isso envelhecem em silêncio se este script não rodar. O cabeçalho
# abaixo existe para que ninguém os edite à mão achando que são a fonte.
# O shebang tem de continuar na linha 1, então o aviso entra depois dele.
{ head -n 1 classify-tools.py
  echo "# GERADO por k8s/prepare.sh a partir de ../../classify-tools.py — NÃO EDITE."
  echo "# Edite o da raiz e rode ./k8s/prepare.sh de novo."
  tail -n +2 classify-tools.py; } > k8s/bootstrap/classify-tools.py
chmod +x k8s/bootstrap/classify-tools.py
if [[ -f soc-n1.allowlist ]]; then
  { echo "# GERADO por k8s/prepare.sh a partir de ../../soc-n1.allowlist — NÃO EDITE."
    echo "# Edite o da raiz e rode ./k8s/prepare.sh de novo."
    cat soc-n1.allowlist; } > k8s/bootstrap/soc-n1.allowlist
  echo "    soc-n1.allowlist: $(grep -vc '^#' soc-n1.allowlist) tools"
else
  echo "    AVISO: soc-n1.allowlist não existe — o Job vai gerar por heurística."
fi

echo "==> injetando tags das imagens"
while IFS='=' read -r name img; do
  case "$name" in
    zabbix-mcp)  f=k8s/30-mcp-zabbix.yaml  ;;
    wazuh-mcp)   f=k8s/31-mcp-wazuh.yaml   ;;
    rancher-mcp) f=k8s/32-mcp-rancher.yaml ;;
    glpi-mcp)    f=k8s/33-mcp-glpi.yaml    ;;
    huawei-mcp)  f=k8s/34-mcp-huawei.yaml  ;;
    *) continue ;;
  esac
  # substitui a linha inteira da imagem, seja REPLACE_ME ou uma tag anterior
  sed -i -E "s#(^ *image: ).*/${name}:.*#\1${img}#" "$f"
  printf '    %-14s %s\n' "$name" "$img"
done < images.lock

# Imagens de terceiros: só reescreve para o Harbor se ./build-push.sh --mirror
# tiver sido usado. Sem espelho, os manifestos seguem apontando para upstream.
if grep -q '^mirror:' images.lock; then
  echo "==> reescrevendo imagens de terceiros para o Harbor (espelho detectado)"
  while IFS='=' read -r key img; do
    [[ "$key" == mirror:* ]] || continue
    src="${key#mirror:}"
    case "$src" in
      mcp-context-forge:*) pat="ghcr.io/ibm/mcp-context-forge:[^ ]*" ;;
      postgres:*)          pat="postgres:[0-9][^ ]*" ;;
      redis:*)             pat="redis:[0-9][^ ]*" ;;
      netbox-mcp:*)        pat="netboxlabs/netbox-mcp-server:[^ ]*" ;;
      *) continue ;;
    esac
    sed -i -E "s#(^ *image: )${pat}#\1${img}#" k8s/*.yaml
    printf '    %-24s -> %s\n' "$src" "$img"
  done < images.lock
fi

echo
echo "==> imagens referenciadas agora:"
grep -rhE "^ *image: " k8s/*.yaml | sed 's/^ */    /' | sort -u
if grep -rq "REPLACE_ME" k8s/*.yaml; then
  echo
  echo "AVISO: ainda há REPLACE_ME nos manifestos — alguma imagem não foi publicada."
fi
