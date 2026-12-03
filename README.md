# mcp-infra

Conjunto de MCP servers de rede/SOC publicados atrás de um **gateway MCP**
([ContextForge](https://github.com/IBM/mcp-context-forge), Apache 2.0).

```
Cliente (Claude Code / IDE / agente SOC)
     │  http://127.0.0.1:4444/servers/<id>/mcp   (JWT por usuário)
     ▼
 mcpgateway ──► zabbix-mcp   :8080/mcp  ──► Zabbix API
   (RBAC,   ──► wazuh-mcp    :3000/mcp  ──► Wazuh Manager
   auditoria,──► rancher-mcp  :8080/mcp  ──► Rancher / Steve
   rate limit)──► glpi-mcp    :8080/mcp  ──► GLPI (chamados, inventário)
            ──► netbox-mcp  :8000/mcp  ──► NetBox (DCIM/IPAM)
            ──► huawei-<svc>:8080/mcp  ──► Huawei Cloud (9 serviços)
```

Os MCP servers **não publicam porta no host** — vivem só na rede
`mcp-internal`. As credenciais de Zabbix/Wazuh/Rancher/GLPI/NetBox ficam em
cada
server; o gateway conhece apenas identidade de usuário. Se o endpoint do
gateway vazar, o raio de alcance continua limitado ao que o perfil daquele
usuário expõe.

## Upstreams

Este repositório contém **apenas a camada de infraestrutura** do mcp-infra: a
configuração do gateway ContextForge, os manifestos k8s, o `docker-compose`, os
scripts de bootstrap/credenciais e a allowlist de ferramentas. Os MCP servers em
si são projetos de terceiros, **não versionados aqui** — cada um é clone de um
repositório público, e o que este repo guarda são os `000*.patch` com as
modificações aplicadas sobre eles.

Projetos usados, com os commits em que esta infra foi validada:

| Componente | Upstream | Licença | Commit | Patch local |
|---|---|---|---|---|
| Gateway MCP | [IBM/mcp-context-forge](https://github.com/IBM/mcp-context-forge) | Apache-2.0 | imagem `v1.0.8` | — |
| Zabbix | [initMAX/zabbix-mcp-server](https://github.com/initMAX/zabbix-mcp-server) | **AGPL-3.0** | `c3b93d5` (main) | — |
| Wazuh | [gensecaihq/Wazuh-MCP-Server](https://github.com/gensecaihq/Wazuh-MCP-Server) | MIT | `2ce080a` | `0001`, `0002` |
| Rancher | [mrostamii/rancher-mcp-server](https://github.com/mrostamii/rancher-mcp-server) | Apache-2.0 | `a2ccf84` (main) | — |
| Huawei Cloud | [huaweicloud-samples/iaas-mcp-server](https://github.com/huaweicloud-samples/iaas-mcp-server) | Apache-2.0 | `034d0aa` | `0003` |
| NetBox | [netboxlabs/netbox-mcp-server](https://github.com/netboxlabs/netbox-mcp-server) | Apache-2.0 | imagem `1.5.0` | — |
| OpenVAS | [CyberSecAuto-Labs/OpenVAS-MCP](https://github.com/CyberSecAuto-Labs/OpenVAS-MCP) | Apache-2.0 | `f39db27` (main) | — |
| RAGFlow | [infiniflow/ragflow](https://github.com/infiniflow/ragflow) | Apache-2.0 | `7cb4e30` (main) | — |

O GLPI MCP server (`glpi-mcp-server/`) é desenvolvido neste repositório e vai
versionado normalmente.

O **NetBox MCP também não é clonado**: a NetBox Labs publica imagem oficial
multi-arch no Docker Hub a cada release, assinada com cosign e com SLSA
provenance. Não passa pelo `build-push.sh` (só pela lista de `--mirror`, caso os
nós não alcancem o Docker Hub) e não precisou de patch: ao contrário de Wazuh e
Huawei, já traz bearer próprio (`MCP_AUTH_TOKEN`) e é read-only por construção —
não há tool de escrita no código, nada a destravar.

O ContextForge **não é clonado** — roda como imagem (`ghcr.io/ibm/mcp-context-forge`),
e toda a configuração dele está versionada aqui: serviço no [docker-compose.yml](docker-compose.yml),
manifesto em [k8s/20-gateway.yaml](k8s/20-gateway.yaml) e as variáveis no `.env.example`.

> O cliente Zabbix é AGPL-3.0. Como ele roda sem modificações e não é
> redistribuído dentro deste repo, a atribuição acima aponta para o fonte
> original; se vocês passarem a modificá-lo, a obrigação de publicar o fonte
> da versão em rede recai sobre esse fork.

### Recriar os clones

Depois de clonar este repo, antes do `build-push.sh`:

```bash
git clone https://github.com/initMAX/zabbix-mcp-server.git
git clone https://github.com/mrostamii/rancher-mcp-server.git
git clone https://github.com/CyberSecAuto-Labs/OpenVAS-MCP.git openvas-mcp-server
git clone https://github.com/infiniflow/ragflow.git
```

Os dois que precisam de patch:

```bash
git clone https://github.com/gensecaihq/Wazuh-MCP-Server.git
git -C Wazuh-MCP-Server am ../0001-*.patch ../0002-*.patch
```

```bash
git clone https://github.com/huaweicloud-samples/iaas-mcp-server.git huawei-mcp-server
git -C huawei-mcp-server apply ../0003-*.patch
```

O `build-push.sh` verifica se os patches estão aplicados e avisa antes de
construir, então um clone sem patch não passa silenciosamente.

## Subir

```bash
cp .env.example .env
```

Gere os segredos e cole no `.env`:

```bash
for v in JWT_SECRET_KEY AUTH_ENCRYPTION_SECRET POSTGRES_PASSWORD ZABBIX_MCP_TOKEN WAZUH_AUTH_SECRET_KEY WAZUH_MCP_API_KEY GLPI_MCP_TOKEN; do echo "$v=$(openssl rand -hex 32)"; done
```

Preencha também `WAZUH_*`, `RANCHER_MCP_*`, `GLPI_*` e `PLATFORM_ADMIN_PASSWORD`.
As credenciais do Zabbix ficam em `zabbix-mcp-server/config.toml`
(seção `[zabbix.production]`) — o `ZABBIX_MCP_TOKEN` do `.env` é só o bearer
entre gateway e zabbix-mcp.

```bash
docker compose up -d --build
```

```bash
./bootstrap.sh
```

O `bootstrap.sh` registra os servers no gateway, espera a descoberta de tools
e cria dois **virtual servers**:

| Perfil    | Conteúdo                                                    |
|-----------|-------------------------------------------------------------|
| `soc-n1`  | só tools de leitura (alertas, eventos, hosts, chamados)     |
| `soc-ops` | todas as tools, incluindo ações                             |

A separação é feita por [classify-tools.py](classify-tools.py) e materializada
em **`soc-n1.allowlist`** — uma linha por tool. Na primeira execução o script
grava um rascunho heurístico; a partir daí **o arquivo é a autoridade**, não a
heurística. Revise, edite, rode `./bootstrap.sh` de novo.

A heurística classifica por segmento do nome, cobrindo as convenções em uso
(`host_create` do Zabbix, `harvester_vm_action` do Rancher, `get_wazuh_alerts`
do Wazuh, `BatchStopServers` da Huawei), verbos colados ao objeto
(`usermacro_createglobal`, `token_generate`)
e executores genéricos de duas fases (`action_prepare`/`action_confirm`, que
sozinhos executam qualquer escrita). Como segundo sinal, independente do nome,
ela também marca tools cuja **descrição** sugere efeito colateral — essas o
bootstrap lista na tela para você auditar, sem excluir automaticamente.

Modificadores antes do verbo (`Batch`, `Nova`, `Bulk`) são descartados antes da
análise — sem isso `BatchStopServers` esconde o `stop` no meio e passa por
leitura. Verbo de leitura na frente (`Show`, `List`, `Get`) encerra a questão,
mesmo que o último segmento pareça escrita: em `NovaShowServerAction` o
"action" é o objeto consultado.

Para conferir que uma mudança no vocabulário não reabriu um buraco antigo:

```bash
./classify-tools.py --self-test
```

Para apagar e regerar o rascunho do zero: `rm soc-n1.allowlist && ./bootstrap.sh`.

### GLPI: qual API e o que fica exposto

O [glpi-mcp-server](glpi-mcp-server/README.md) é o único server desta stack
escrito aqui. Ele fala com as duas gerações da API do GLPI, e a escolha é sua:

```ini
GLPI_API_FLAVOR=10        # /apirest.php   — App-Token + User-Token
GLPI_API_FLAVOR=11        # /api.php/v2    — OAuth2 client
GLPI_API_FLAVOR=auto      # deduz pela credencial preenchida
```

Em `auto` com credencial das duas, ele recusa o boot em vez de escolher por
conta própria — falar com a API errada em silêncio seria pior que não subir.

`GLPI_MCP_READ_ONLY=true` é o padrão e é mais forte que uma recusa em runtime:
as tools de escrita **não são registradas**, então o gateway não as descobre e
elas não podem entrar em nenhum perfil por um deslize na allowlist. Abrir a
trava expõe atualização e encerramento de chamado ao `soc-ops`; remoção de
item pede ainda `GLPI_MCP_ALLOW_DELETE=true`.

Com uma exceção nomeada:

```ini
GLPI_MCP_ALLOW_TICKET_CREATE=true   # abrir chamado continua valendo em read-only
```

Abrir chamado a partir de um alerta é triagem, não operação, e é a escrita de
menor risco que existe: **cria registro novo, não altera nem apaga nada**. Por
isso ela é uma exceção com nome próprio em vez de motivo para desligar o
read-only inteiro — `ticket_update`, `ticket_solution_add`, `ticket_assign` e
`item_delete` seguem indisponíveis. O rótulo da operação é conferido também no
cliente HTTP: uma escrita que não se identifique não passa, mesmo que alguém
registre a tool por engano.

Como `ticket_create` termina em verbo de escrita, a heurística do
`classify-tools.py` continua marcando-a como escrita — ela está na
`soc-n1.allowlist` por decisão explícita, e o `bootstrap.sh` a lista a cada
execução no aviso *"tools na allowlist que parecem ESCRITA — audite"*. O aviso
é o ponto: a exceção fica visível toda vez.

Os nomes de campo do GLPI variam por itemtype, por idioma da instalação e por
plugin. Em vez de embutir um mapa que envelhece, o server expõe
`glpi-field-catalog-list` — o agente descobre os campos e monta o filtro.

### Huawei Cloud: 9 serviços, uma imagem

O [huawei-mcp-server](huawei-mcp-server/README-mcp-infra.md) é o clone do
projeto de samples da Huawei com cinco correções nossas — inclusive a de um
`cce.json` com vírgula sobrando, que era a única spec inválida das 174 e
impedia o serviço de Kubernetes de subir.

O upstream publica um servidor por produto. Empacotamos **uma imagem só**:
`HUAWEI_MCP_SERVICE` escolhe qual sobe, e os specs de todos viajam juntos.
Trocar de serviço é mudar variável, não reconstruir.

| Serviço | Tools de leitura | | Serviço | Tools de leitura |
|---|---|---|---|---|
| `ecs` computação | 43 | | `cce` Kubernetes | 69 |
| `vpc` rede | 64 | | `elb` balanceador | 51 |
| `ces` métricas | 28 | | `lts` logs | 26 |
| `eip` IP elástico | 24 | | `swr` registry | 23 |
| `evs` disco | 14 | | **total** | **342** |

`HUAWEI_MCP_READ_ONLY=true` é o padrão, e aqui a trava é **determinística**:
cada operação do OpenAPI declara o verbo HTTP em `x-method`, e o que não for
GET/HEAD não vira tool. Nenhuma heurística de nome no caminho — a diferença
entre `ListCloudServers` e `BatchStopServers` é produção de pé ou no chão.

O `project_id` é obrigatório em 76% das operações e o agente não tem como
adivinhá-lo — ele é por conta e por região. O
[set-huawei-credentials.sh](set-huawei-credentials.sh) descobre e grava:

```bash
./set-huawei-credentials.sh
```

Ele pede AK/SK sem ecoar, sobe um container descartável, consulta o IAM de
verdade e só escreve no `.env` se a credencial for aceita — junto com o
`project_id` da região.

Isso **não substitui a política do IAM**. A trava esconde as tools; ela não
impede que o AK/SK escreva por outro caminho. Use um usuário IAM só de leitura.

As descrições das tools vêm em chinês — é como o upstream publica. O modelo
lida bem; quem auditar a lista no gateway é que vai ler chinês.

### Allowlist com glob

Com a Huawei são 342 tools a mais. Listar uma a uma seria uma revisão que
ninguém faz de verdade, então uma linha da allowlist agora pode ser um padrão:

```
huawei-ecs-*        # glob: alcança só o que a heurística já vê como leitura
glpi-ticket-create  # nome exato: decisão humana, vale contra a heurística
```

A diferença entre as duas formas é a trava. O **nome exato** é decisão humana e
vale mesmo se a heurística discordar — é assim que a abertura de chamado entra
no perfil de triagem. O **glob** é conveniência, e só alcança o que a heurística
já considera leitura. Sem essa assimetria, um `huawei-*` viraria porta aberta no
dia em que alguém trocasse `HUAWEI_MCP_READ_ONLY` para false.

Para curar de verdade, troque o glob pelos nomes que interessam.

### Token do Wazuh expira em 24h

O wazuh-mcp não aceita a API key direto no `Authorization`: ela é trocada em
`/auth/token` por um JWT de 24h, e é esse JWT que o gateway guarda. Agende a
renovação, senão o Wazuh some do gateway depois de um dia:

```bash
(crontab -l 2>/dev/null; echo "0 */12 * * * /home/marcelo/mcp-infra/refresh-wazuh-token.sh >> /tmp/mcp-infra-refresh.log 2>&1") | crontab -
```

### Senha do admin

O ContextForge exige, para conta privilegiada: **mínimo 22 caracteres**, com
maiúscula, minúscula e caractere especial, sem padrões comuns ou sequenciais e
sem derivar do e-mail. O `.env` só semeia o admin no primeiro boot — depois
disso a troca é pela UI, e ela é obrigatória no primeiro login.

## Conectar um cliente

```bash
export MCP_TOKEN=$(docker compose exec -T mcpgateway python3 -m mcpgateway.utils.create_jwt_token -u "$PLATFORM_ADMIN_EMAIL" -e 10080 | tail -n1)
```

```bash
claude mcp add -t http soc-n1 http://127.0.0.1:4444/servers/<ID>/mcp -H "Authorization: Bearer $MCP_TOKEN"
```

O `bootstrap.sh` imprime os IDs no final.

## Antes de expor para o time

- `SECURE_COOKIES=true` e um terminador TLS na frente do `:4444`.
- `GATEWAY_BIND=0.0.0.0` só depois do TLS estar no lugar.
- Trocar o JWT compartilhado por SSO (`EMAIL_AUTH_ENABLED` já está ligado;
  o ContextForge suporta Entra ID, Keycloak, Okta, OIDC genérico).
- Ligar OTel no serviço `mcpgateway` (bloco comentado no compose) para ter
  trilha de auditoria de cada tool call fora do container.
- `RANCHER_MCP_READ_ONLY=true` e `GLPI_MCP_READ_ONLY=true` já são o default
  aqui. Só mude com intenção.
