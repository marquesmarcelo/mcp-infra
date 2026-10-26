# mcp-infra no Kubernetes

Publica o ContextForge em `https://hml-mcp-infra.dpu.def.br` e mantém os três MCP
servers acessíveis **apenas** por ele, dentro do namespace `mcp-infra`.

```
Internet ──► Ingress nginx (TLS via cert-manager)
                  │
             mcpgateway :4444 ──► zabbix-mcp  :8080   (ClusterIP, sem Ingress)
             (RBAC, auditoria, ──► wazuh-mcp   :3000
              rate limit)      ──► rancher-mcp :8080
                  │
             gw-postgres (StatefulSet + PVC) · gw-redis
```

## 1. Publicar as imagens no Harbor

O Harbor usa LDAP, então o login é com seu usuário de rede:

```bash
docker login harbor-internal.dpu.def.br
```

```bash
./build-push.sh --mirror
```

Isso constrói `zabbix-mcp`, `wazuh-mcp` e `rancher-mcp` a partir dos
subdiretórios e publica em `harbor-internal.dpu.def.br/mcp-infra/`.

### Versão

A versão é **nossa**, não a do projeto upstream: as três imagens sobem sempre
com a mesma tag, versionando a stack como um conjunto. Ela fica num bloco no
topo do [build-push.sh](../build-push.sh):

```bash
VERSION="1.0.0"
TAG_WITH_SHA=1     # publica também <VERSION>-<sha>
TAG_LATEST=0       # publica também :latest
```

Edite `VERSION` a cada publicação. Para um build pontual sem mexer no arquivo:

```bash
./build-push.sh --version 1.0.1
```

Com `TAG_WITH_SHA=1` cada imagem ganha uma segunda tag `1.0.0-c3b93d5a1a`, que
distingue rebuilds da mesma versão e amarra a imagem ao commit que a gerou. Se
o repositório tiver alteração não commitada, o sufixo vira `-dirty` — sinal de
que a imagem não é reproduzível a partir do git.

`VERSION` também é passada como build-arg para o Wazuh e o Rancher; sem isso o
rancher-mcp se identifica como `dev` no handshake MCP.

Os manifestos referenciam a tag limpa (`:1.0.0`). Para garantir que ela nunca
seja sobrescrita, ligue **Tag Immutability** no projeto do Harbor
(Configuration → Tag Immutability).

O `--mirror` também espelha `mcp-context-forge`, `postgres` e `redis` para o
Harbor. Só é necessário se os nós do cluster não alcançam ghcr.io e docker.io.

As tags publicadas ficam em `images.lock`.

> **A imagem do Wazuh precisa do patch de conformidade MCP.** Confira que o
> repositório está no branch certo antes de construir, senão o gateway registra
> erro de validação a cada conexão:
> ```bash
> git -C Wazuh-MCP-Server checkout fix/spec-compliant-sse-notifications
> ```

### Pull dentro do cluster

Crie uma **conta robô** no Harbor (projeto `mcp-infra`, permissão só de pull) —
não use sua credencial LDAP no cluster:

```bash
kubectl -n mcp-infra create secret docker-registry harbor \
  --docker-server=harbor-internal.dpu.def.br \
  --docker-username='robot$mcp-infra+k8s' \
  --docker-password='<token-do-robo>'
```

Depois vincule ao ServiceAccount padrão do namespace:

```bash
kubectl -n mcp-infra patch serviceaccount default -p '{"imagePullSecrets":[{"name":"harbor"}]}'
```

## 2. Aplicar

```bash
python3 k8s/make-secrets.py && ./k8s/prepare.sh
```

`make-secrets.py` gera `k8s/secrets.yaml` a partir do `.env` da raiz, do `.env`
do Wazuh (variáveis do Indexer) e do `config.toml` do Zabbix. `prepare.sh`
copia os assets do bootstrap e injeta as tags de `images.lock` nos Deployments.

```bash
kubectl apply -f k8s/secrets.yaml && kubectl apply -k k8s/
```

Acompanhe o bootstrap, que registra os três MCPs e cria os perfis:

```bash
kubectl -n mcp-infra logs job/mcp-bootstrap -f
```

Para rodar o bootstrap de novo (Job é imutável, precisa ser removido antes):

```bash
kubectl -n mcp-infra delete job mcp-bootstrap --ignore-not-found && kubectl apply -k k8s/
```

## Ajustes obrigatórios antes do primeiro apply

| Onde | O quê |
|---|---|
| `21-ingress.yaml` | Usa o Secret TLS `secret-tls-dpu-ca`, que precisa ser copiado para o namespace `mcp-infra` (ver abaixo) |
| `20-gateway.yaml` | `SSRF_ALLOWED_NETWORKS` está com os CIDRs padrão de RKE2 (`10.43.0.0/16` services, `10.42.0.0/16` pods). Confirme os do seu cluster |
| `10-postgres.yaml` | `storageClassName` está comentado, usando a default. Descomente se a default não serve para banco |

### TLS: copiar o Secret para o namespace

O cluster não usa cert-manager — o padrão daqui é um Secret TLS pré-existente,
como no ingress do ArgoCD. Secret TLS é **escopado por namespace**, então o
`secret-tls-dpu-ca` precisa existir em `mcp-infra`:

```bash
kubectl get secret secret-tls-dpu-ca -n argo-cd -o yaml | grep -v '^  \(namespace\|resourceVersion\|uid\|creationTimestamp\):' | sed 's/namespace: argo-cd/namespace: mcp-infra/' | kubectl apply -n mcp-infra -f -
```

Confira antes se o certificado cobre `hml-mcp-infra.dpu.def.br`:

```bash
kubectl get secret secret-tls-dpu-ca -n argo-cd -o jsonpath='{.data.tls\.crt}' | base64 -d | openssl x509 -noout -subject -ext subjectAltName
```

Se o SAN não incluir `hml-mcp-infra.dpu.def.br` nem um wildcard `*.dpu.def.br`, o
nginx entrega o certificado padrão dele e o navegador acusa certificado
inválido — o Ingress continua "funcionando", a falha é silenciosa.

Confirmar os CIDRs:

```bash
kubectl -n kube-system get pod -l component=kube-apiserver -o yaml | grep -E 'service-cluster-ip-range|cluster-cidr'
```

## Decisões que valem explicação

**Buffering do nginx desligado.** O transporte MCP streamable-HTTP usa SSE. Com
o buffer do nginx ligado — que é o padrão — a resposta fica presa no proxy e o
cliente trava esperando um evento que nunca chega. As anotações
`proxy-buffering: off` e os timeouts de 3600s no Ingress são o que faz o MCP
funcionar publicado.

**`replicas: 1` no gateway, com `strategy: Recreate`.** A sessão MCP é stateful
e precisa voltar sempre para a mesma réplica. Para escalar, ligue a afinidade
por cookie (bloco comentado no Ingress). O `Recreate` evita duas réplicas
migrando o schema do banco ao mesmo tempo.

**`TOKEN_EXPIRY: 1440`.** O ContextForge rejeita valor acima disso e o pod entra
em CrashLoopBackOff com erro de validação do pydantic — não aumente.

**SSRF continua ligado.** O gateway bloqueia destino em rede privada por
padrão, o que o impediria de alcançar os próprios Services. Liberamos só os
CIDRs do cluster em vez de desligar a proteção: um usuário do gateway não
consegue usá-lo para varrer a rede interna.

**NetworkPolicy como controle principal, SSRF como segundo.** As policies só
funcionam se o CNI as aplicar (Calico, Cilium, Canal). Verifique:

```bash
kubectl -n kube-system get pods | grep -Ei 'calico|cilium|canal'
```

Se não aparecer nada, as policies são ignoradas **em silêncio** e a allowlist de
SSRF passa a ser sua única barreira — nesse caso confira os CIDRs com atenção.

**CronJob de renovação do Wazuh.** O wazuh-mcp não aceita a API key direto no
`Authorization`: ela é trocada em `/auth/token` por um JWT de 24h, e é esse JWT
que o gateway guarda. O CronJob renova a cada 12h. Sem ele o Wazuh some do
gateway em um dia.

## Conectar um cliente

Crie um token escopado ao perfil de triagem na Admin UI
(`https://hml-mcp-infra.dpu.def.br/admin` → Tokens), ou pela API, e aponte o cliente
para o virtual server — não para o gateway inteiro:

```bash
claude mcp add -t http soc-n1 https://hml-mcp-infra.dpu.def.br/servers/<ID-do-soc-n1>/mcp -H "Authorization: Bearer <token>"
```

O ID sai no log do Job de bootstrap.
