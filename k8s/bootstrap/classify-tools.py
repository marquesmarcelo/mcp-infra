#!/usr/bin/env python3
# GERADO por k8s/prepare.sh a partir de ../../classify-tools.py — NÃO EDITE.
# Edite o da raiz e rode ./k8s/prepare.sh de novo.
"""
Classifica as tools federadas em leitura x escrita para montar o perfil soc-n1.

Entrada : JSON das tools (array) em stdin.
Saída   : JSON com ids/nomes classificados em stdout.
Efeito  : na primeira execução grava a allowlist em soc-n1.allowlist.
          Cada linha é um nome exato ou um glob; glob só alcança o que a
          heurística já considera leitura (ver comentário abaixo).
          Se o arquivo já existe, ELE MANDA — a heurística vira só um aviso.
          É esse arquivo que você revisa; a heurística só faz o primeiro rascunho.

Convenções cobertas:
  Zabbix   objeto_verbo   -> host_create, host_massadd, event_acknowledge
  Rancher  objeto_verbo   -> harvester_vm_action, helm_repo_list
  Wazuh    verbo_objeto   -> get_wazuh_alerts, restart_agent
  Huawei   VerboObjeto    -> ListCloudServers, BatchStopServers, NovaDeleteServer
                             (PascalCase, com modificador antes do verbo)
"""
import fnmatch, json, re, sys, os

ALLOWLIST = sys.argv[1] if len(sys.argv) > 1 else "soc-n1.allowlist"

# Verbo no ÚLTIMO segmento: convenção objeto_verbo.
WRITE_LAST = {
    "create","update","delete","remove","add","set","put","patch","edit","write",
    "massadd","massupdate","massremove","import","push","send","upload",
    "exec","execute","run","invoke","call","apply","deploy","install","uninstall",
    "upgrade","rollback","restart","start","stop","kill","scale","drain","cordon",
    "evict","rotate","reset","clear","purge","truncate","replace","move","copy",
    "acknowledge","ack","close","assign","enable","disable","block","unblock",
    "isolate","quarantine","action","login","logout",
    # Verbos de nuvem: aparecem nas APIs da Huawei/OpenStack e não estavam
    # cobertos. Sem eles, AttachServerVolume e MigrateServer passavam por
    # leitura.
    "attach","detach","associate","disassociate","bind","unbind",
    "migrate","reboot","resize","expand","shrink","modify","change",
    "register","unregister","subscribe","unsubscribe","publish",
    "terminate","destroy","release","renew","unsubscribe","recycle",
    "lock","unlock","clone","restore","accept","reject","transfer",
    "reinstall","retype","associate","upload","download",
    "link","unlink","configure","attach","detach",
    # Executores genéricos em duas fases (Zabbix action_prepare/action_confirm):
    # sozinhos permitem executar QUALQUER escrita. Nunca podem ir para triagem.
    "prepare","confirm","cancel","submit","approve","revoke","grant",
}
# Verbo no PRIMEIRO segmento: convenção verbo_objeto. Lista mais estreita de
# propósito — "action_get" e "trigger_get" do Zabbix são OBJETOS, não verbos.
WRITE_FIRST = WRITE_LAST - {"action","call","close","clear","login","logout"}

def segments(name: str):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)      # camelCase -> snake
    return [p for p in re.split(r"[_\-.]+", s.lower()) if p]

# Verbo colado no objeto, sem separador: usermacro_createglobal, token_generate.
# Lista curada de propósito — "set"/"add" ficam de fora porque pegariam
# "settings"/"address" e excluiriam tools de leitura legítimas.
WRITE_PREFIXES = (
    "create","delete","update","remove","massadd","massupdate","massremove",
    "import","generate","revoke","grant","execute","restart","terminate","destroy",
)

# Modificadores que antecedem o verbo sem serem verbo. Descartá-los é o que
# faz BatchStopServers e NovaDeleteServer caírem na regra de primeiro segmento.
# A lista é curta e fechada de propósito: cada entrada aqui é uma palavra que
# nunca é o objeto da operação.
MODIFIERS = ("batch", "bulk", "multi", "nova", "async", "neutron", "cinder")

# Verbo de leitura na primeira posição encerra a questão, mesmo que o último
# segmento pareça um verbo de escrita: em NovaShowServerAction o "action" é o
# OBJETO consultado, não a operação. Lista curta e sem ambiguidade — nenhuma
# destas palavras tem sentido de escrita em API alguma.
READ_FIRST = ("show", "list", "get", "count", "describe", "query")

def is_write(name: str, gateway: str = "") -> bool:
    seg = segments(name)
    if not seg:
        return True                                        # na dúvida, escreve

    # Exceção por gateway: no GLPI o perfil de triagem PODE escrever —
    # comentar, registrar solução, atribuir. É a ferramenta de trabalho do
    # analista, não um sistema onde escrita muda produção. Remoção continua
    # fora, aqui e em qualquer lugar.
    if gateway.lower() in WRITE_ALLOWED_GATEWAYS and not DESTRUCTIVE.search(name):
        return False

    # Prefixo de domínio aplicado pelo próprio servidor: glpi_delete_ticket,
    # wazuh_get_alerts. Ele empurra o verbo para o meio e faz `delete` passar
    # por leitura. O slug do gateway já vem no payload, então não é preciso
    # manter lista de prefixos — quem sabe o nome do domínio é o gateway.
    if gateway and len(seg) > 1:
        for parte in segments(gateway):
            if seg and seg[0] == parte:
                seg = seg[1:]

    # Descarta modificadores à esquerda: "batch_stop_servers" -> "stop_servers".
    # Nunca esvazia a lista — um nome que só tenha modificador continua sendo
    # avaliado como está.
    head = 0
    while head < len(seg) - 1 and seg[head] in MODIFIERS:
        head += 1
    core = seg[head:]

    if core[0] in READ_FIRST:
        return False

    if core[-1] in WRITE_LAST or core[0] in WRITE_FIRST:
        return True
    return core[-1].startswith(WRITE_PREFIXES)

# --self-test: trava os casos que já enganaram a heurística uma vez. Roda sem
# rede e sem gateway — é o que confere que uma mudança no vocabulário não
# reabriu um buraco antigo.
CASOS = [
    # (nome, é_escrita?, por quê)
    ("host_get",                False, "Zabbix objeto_verbo, leitura"),
    ("host_create",             True,  "Zabbix objeto_verbo, escrita"),
    ("action_get",              False, "'action' aqui é OBJETO do Zabbix, não verbo"),
    ("trigger_get",             False, "idem: 'trigger' é objeto"),
    ("action_prepare",          True,  "executor genérico de duas fases"),
    ("action_confirm",          True,  "idem"),
    ("get_wazuh_alerts",        False, "Wazuh verbo_objeto, leitura"),
    ("restart_agent",           True,  "Wazuh, escrita"),
    ("usermacro_createglobal",  True,  "verbo colado ao objeto"),
    ("harvester_vm_action",     True,  "Rancher, ação"),
    ("helm_repo_list",          False, "Rancher, leitura"),
    ("ListCloudServers",        False, "Huawei PascalCase, leitura"),
    ("BatchStopServers",        True,  "verbo no meio, atrás de modificador"),
    ("BatchRebootServers",      True,  "idem"),
    ("NovaDeleteServer",        True,  "modificador de compatibilidade OpenStack"),
    ("AttachServerVolume",      True,  "verbo de nuvem que faltava no vocabulário"),
    ("MigrateServer",           True,  "idem"),
    ("ChangeServerOsWithCloudInit", True, "idem"),
    ("NovaShowServerAction",    False, "'action' no fim, mas Show é leitura"),
    ("ticket_search",           False, "GLPI, leitura"),
    ("ticket_create",           True,  "GLPI, escrita (exceção fica na allowlist)"),
]

# Casos em que o servidor prefixa o próprio nome do domínio. Sem descartar o
# prefixo, o verbo fica no meio e `delete` passa por leitura.
CASOS_COM_GATEWAY = [
    ("glpi", "glpi_delete_ticket",  True,  "prefixo de domínio antes do verbo"),
    ("glpi", "glpi_create_ticket",  True,  "idem"),
    ("glpi", "glpi_add_followup",   True,  "idem"),
    ("glpi", "glpi_list_tickets",   False, "prefixo antes de verbo de leitura"),
    ("glpi", "glpi_get_ticket",     False, "idem"),
    ("wazuh", "get_wazuh_alerts",   False, "prefixo NO MEIO não atrapalha"),
    ("zabbix", "action_get",        False, "sem prefixo: 'action' segue sendo objeto"),
]

if "--self-test" in sys.argv:
    todos = [("", n, e, m) for n, e, m in CASOS] + CASOS_COM_GATEWAY
    falhas = [(g, n, e, m) for g, n, e, m in todos if is_write(n, g) != e]
    for g, n, e, m in falhas:
        print(f"FALHOU {n} (gateway={g or '-'}): esperado "
              f"{'escrita' if e else 'leitura'} — {m}")
    print(f"{len(todos) - len(falhas)}/{len(todos)} casos ok")
    sys.exit(1 if falhas else 0)

# Exceção deliberada: no GLPI o perfil de triagem PODE escrever — comentar,
# registrar solução, atribuir. É a ferramenta de trabalho do analista, não um
# sistema de infraestrutura onde escrita significa mudar produção.
# Continua valendo para o resto: Zabbix, Wazuh, Rancher e RAGFlow seguem
# somente leitura no soc-n1.
WRITE_ALLOWED_GATEWAYS = {"glpi"}

# Nem tudo do GLPI entra: remoção continua fora, em qualquer gateway.
DESTRUCTIVE = re.compile(r"(^|[_\-])(delete|remove|purge|drop|destroy)([_\-]|$)", re.I)

tools = json.load(sys.stdin)
for t in tools:
    t["_orig"] = t.get("originalName") or t.get("name") or ""
    t["_write"] = is_write(t["_orig"], t.get("gatewaySlug") or "")

heur_read = [t for t in tools if not t["_write"]]

if os.path.exists(ALLOWLIST):
    entradas = {l.strip() for l in open(ALLOWLIST) if l.strip() and not l.startswith("#")}
    # Uma linha pode ser um nome exato ou um glob (huawei-ecs-*). O glob existe
    # para gateways com centenas de tools, onde listar uma a uma seria uma
    # revisão que ninguém faz de verdade.
    #
    # A diferença entre os dois é deliberada e é a trava de segurança:
    #   nome exato  -> decisão humana, vale mesmo se a heurística discordar
    #                  (é assim que ticket_create entra no perfil de triagem)
    #   glob        -> conveniência, e só alcança o que a heurística já
    #                  considera leitura
    # Sem isso, um `huawei-*` viraria porta aberta no dia em que alguém
    # trocasse HUAWEI_MCP_READ_ONLY para false — a allowlist não tem como
    # saber a postura do servidor do outro lado.
    exatos = {e for e in entradas if not any(c in e for c in "*?[")}
    globs = sorted(entradas - exatos)

    def permitido(t):
        if t["name"] in exatos:
            return True
        if t["_write"]:
            return False
        return any(fnmatch.fnmatchcase(t["name"], g) for g in globs)

    readonly = [t for t in tools if permitido(t)]
    source = "allowlist" + (f" ({len(globs)} padrão(ões) glob)" if globs else "")
else:
    readonly = heur_read
    with open(ALLOWLIST, "w") as f:
        f.write("# soc-n1 — tools expostas ao perfil de triagem (somente leitura).\n")
        f.write("# Rascunho gerado por heurística. REVISE: uma linha por tool.\n")
        f.write("# Remova o que não deve estar aqui e rode ./bootstrap.sh de novo.\n")
        f.write("# Apague este arquivo para regerar o rascunho do zero.\n")
        for t in sorted(readonly, key=lambda x: x["name"]):
            f.write(t["name"] + "\n")
    source = "heurística (rascunho gravado em %s)" % ALLOWLIST

RISKY_DESC = re.compile(
    r"\b(execute[sd]?|executing|write action|permanently|irreversib|"
    r"creates?|deletes?|removes?|modif\w*|overwrit\w*|restarts?)\b", re.I)

ro_names = {t["name"] for t in readonly}
print(json.dumps({
    "source": source,
    "all_ids": [t["id"] for t in tools],
    "readonly_ids": [t["id"] for t in readonly],
    "readonly_count": len(readonly),
    "write_count": len(tools) - len(readonly),
    # Tools na allowlist que a heurística considera escrita — o ponto a auditar.
    # Na allowlist mas a heurística de nome diz escrita.
    "suspicious": sorted(t["name"] for t in tools if t["name"] in ro_names and t["_write"]),
    # Na allowlist e a DESCRIÇÃO sugere efeito colateral. Segundo sinal,
    # independente do nome — é aqui que aparece a tool com nome inocente.
    "desc_flagged": sorted(t["name"] for t in tools
                           if t["name"] in ro_names and not t["_write"]
                           and RISKY_DESC.search(t.get("description") or "")),
    "excluded": sorted(t["name"] for t in tools if t["name"] not in ro_names),
    # Escrita admitida no soc-n1 por exceção de gateway — audite esta lista.
    "write_exempt": sorted(t["name"] for t in tools if t.get("_exempt")),
}))
