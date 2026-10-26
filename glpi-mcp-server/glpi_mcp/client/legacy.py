"""Cliente da API legada do GLPI 10.x — /apirest.php.

Três particularidades desta API moldam o código:

1. **Sessão com estado.** `initSession` devolve um Session-Token que morre por
   inatividade (sessão PHP). Não há refresh: quando o GLPI responde 401 a
   sessão é reaberta e o request é repetido uma vez.

2. **Busca por ID numérico.** `/search/Ticket` não aceita nome de campo — só o
   ID da "search option" daquele itemtype, que varia por itemtype e por
   plugin instalado. `listSearchOptions` é consultado e cacheado para
   traduzir nome -> ID na ida e ID -> nome na volta. Sem isso a tool seria
   inutilizável por um agente, que não tem como saber que status é o campo 12.

3. **Nome de campo é localizado.** Num GLPI em pt-BR a search option 1 se
   chama "Título". Por isso a resolução aceita três formas: o ID numérico, o
   `uid` estável (`Ticket.status`) e o nome exibido.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from ..errors import GLPIError
from .base import Criterion, GLPIBackend, SearchResult

log = logging.getLogger(__name__)

API = "/apirest.php"

# Operador neutro -> searchtype da API legada.
SEARCHTYPE = {
    "equals": "equals",
    "notequals": "notequals",
    "contains": "contains",
    "beginswith": "beginswith",
    "endswith": "endswith",
    "lessthan": "lessthan",
    "morethan": "morethan",
    "under": "under",
    "notunder": "notunder",
    "isnull": "equals",     # GLPI trata NULL como equals ""
    "isnotnull": "notequals",
}

# Sub-item neutro -> (itemtype real, molde do payload).
# O GLPI não é uniforme aqui: followup e solution são polimórficos
# (items_id + itemtype), task é ligada direto por tickets_id.
SUBITEMS = {
    "followup": ("ITILFollowup", "polymorphic"),
    "task": ("TicketTask", "direct"),
    "solution": ("ITILSolution", "polymorphic"),
    "validation": ("TicketValidation", "direct"),
    "document": ("Document_Item", "polymorphic"),
}

DIRECT_FK = {"Ticket": "tickets_id", "Problem": "problems_id", "Change": "changes_id"}


class LegacyClient(GLPIBackend):
    flavor = "legacy"

    def __init__(self, settings):
        super().__init__(settings)
        self._session_token: str | None = None
        self._lock = asyncio.Lock()
        self._options: dict[str, dict[str, Any]] = {}   # itemtype -> catálogo

    # ── sessão ──────────────────────────────────────────────────────────────
    def _auth_header(self) -> str:
        if self.s.user_token:
            return f"user_token {self.s.user_token}"
        import base64

        raw = f"{self.s.username}:{self.s.password}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    async def _init_session(self) -> str:
        headers = {"Authorization": self._auth_header(), "Content-Type": "application/json"}
        if self.s.app_token:
            headers["App-Token"] = self.s.app_token
        try:
            resp = await self.http.get(f"{API}/initSession", headers=headers)
        except httpx.HTTPError as exc:
            raise GLPIError(f"não consegui falar com o GLPI em {self.s.url}: {exc}") from exc
        if resp.status_code >= 400:
            raise GLPIError(_message(resp), status=resp.status_code, detail=resp.text[:400])
        token = (resp.json() or {}).get("session_token")
        if not token:
            raise GLPIError("initSession não devolveu session_token", status=resp.status_code)
        log.info("sessão GLPI aberta")
        return token

    async def _token(self) -> str:
        async with self._lock:
            if self._session_token is None:
                self._session_token = await self._init_session()
            return self._session_token

    async def _drop_session(self) -> None:
        async with self._lock:
            self._session_token = None

    async def aclose(self) -> None:
        # killSession é cortesia: sem ele a sessão fica ocupando slot no GLPI
        # até expirar. Falha aqui não pode impedir o shutdown.
        if self._session_token and self._http is not None:
            try:
                await self._request("GET", f"{API}/killSession", retry=False)
            except Exception as exc:  # noqa: BLE001 - shutdown best-effort
                log.debug("killSession falhou no shutdown: %s", exc)
        # O token acabou de ser invalidado no servidor: guardá-lo renderia um
        # 401 na próxima chamada, caso o cliente volte a ser usado.
        self._session_token = None
        await super().aclose()

    # ── transporte ──────────────────────────────────────────────────────────
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Any = None,
        json_body: Any = None,
        retry: bool = True,
    ) -> httpx.Response:
        headers = {"Session-Token": await self._token(), "Content-Type": "application/json"}
        if self.s.app_token:
            headers["App-Token"] = self.s.app_token
        try:
            resp = await self.http.request(method, path, params=params, json=json_body, headers=headers)
        except httpx.HTTPError as exc:
            raise GLPIError(f"falha de rede falando com o GLPI: {exc}") from exc

        # 401 aqui quase sempre é sessão expirada por inatividade, não credencial
        # ruim — reabre uma vez e repete. Se falhar de novo, é credencial.
        if resp.status_code == 401 and retry:
            log.info("sessão GLPI expirada, reabrindo")
            await self._drop_session()
            return await self._request(method, path, params=params, json_body=json_body, retry=False)

        if resp.status_code >= 400:
            raise GLPIError(_message(resp), status=resp.status_code, detail=resp.text[:400])
        return resp

    # ── catálogo de campos ──────────────────────────────────────────────────
    async def _search_options(self, itemtype: str) -> dict[str, Any]:
        """{id: {name, uid, datatype}} do itemtype, cacheado no processo.

        O catálogo muda só quando alguém instala plugin ou mexe em campo
        customizado — cachear pela vida do processo é seguro e evita um
        request extra por busca.
        """
        if itemtype in self._options:
            return self._options[itemtype]
        resp = await self._request("GET", f"{API}/listSearchOptions/{itemtype}")
        raw = resp.json() or {}
        opts: dict[str, Any] = {}
        for key, val in raw.items():
            if not key.isdigit() or not isinstance(val, dict):
                continue      # "common" e afins são cabeçalhos de seção
            opts[key] = {
                "id": int(key),
                "name": val.get("name") or key,
                "uid": val.get("uid") or "",
                "datatype": val.get("datatype") or "",
                "table": val.get("table") or "",
            }
        if not opts:
            raise GLPIError(f"listSearchOptions/{itemtype} não devolveu campo algum")
        self._options[itemtype] = opts
        return opts

    async def _field_id(self, itemtype: str, name: str) -> int:
        """Resolve nome de campo -> ID da search option.

        Aceita ID numérico, uid completo (Ticket.status), sufixo do uid
        (status) e nome exibido, nessa ordem. Colisão de sufixo resolve pelo
        menor ID, que é o campo nativo — plugin sempre entra depois.
        """
        name = str(name).strip()
        if name.isdigit():
            return int(name)
        opts = await self._search_options(itemtype)
        low = name.lower()

        for match in (
            lambda o: o["uid"].lower() == low,
            lambda o: o["uid"].lower().rsplit(".", 1)[-1] == low,
            lambda o: o["name"].lower() == low,
        ):
            hits = sorted((o for o in opts.values() if match(o)), key=lambda o: o["id"])
            if hits:
                return hits[0]["id"]

        sample = ", ".join(sorted({o["uid"].rsplit(".", 1)[-1] for o in opts.values()})[:15])
        raise GLPIError(
            f"campo {name!r} não existe em {itemtype}. Use field_catalog_list "
            f"para ver os campos. Alguns: {sample}"
        )

    async def field_catalog(self, itemtype: str) -> dict[str, Any]:
        opts = await self._search_options(itemtype)
        return {
            "itemtype": itemtype,
            "count": len(opts),
            "fields": sorted(
                (
                    {
                        "id": o["id"],
                        "name": o["name"],
                        "field": o["uid"].rsplit(".", 1)[-1] if o["uid"] else "",
                        "uid": o["uid"],
                        "type": o["datatype"],
                    }
                    for o in opts.values()
                ),
                key=lambda f: f["id"],
            ),
        }

    async def _label_row(self, itemtype: str, row: dict[str, Any]) -> dict[str, Any]:
        """Troca as chaves numéricas do /search pelo nome do campo."""
        opts = await self._search_options(itemtype)
        out: dict[str, Any] = {}
        for key, val in row.items():
            opt = opts.get(str(key).split("_", 1)[-1]) if not str(key).isdigit() else opts.get(str(key))
            if opt:
                label = opt["uid"].rsplit(".", 1)[-1] or opt["name"]
                # Colisão (campo nativo x plugin com mesmo sufixo): mantém o
                # primeiro e sufixa o segundo com o ID, sem perder dado.
                out[label if label not in out else f"{label}#{opt['id']}"] = val
            else:
                out[str(key)] = val
        return out

    # ── operações ───────────────────────────────────────────────────────────
    async def ping(self) -> dict[str, Any]:
        resp = await self._request("GET", f"{API}/getFullSession")
        session = (resp.json() or {}).get("session", {})
        return {
            "flavor": self.flavor,
            "api": f"{self.s.url}{API}",
            "user": session.get("glpiname") or session.get("glpiID"),
            "entity": session.get("glpiactive_entity_name"),
            "profile": (session.get("glpiactiveprofile") or {}).get("name"),
        }

    async def search(
        self,
        itemtype: str,
        *,
        criteria: list[Criterion] | None = None,
        fields: list[str] | None = None,
        limit: int | None = None,
        offset: int = 0,
        sort: str | None = None,
        order: str = "DESC",
    ) -> SearchResult:
        limit = self.clamp(limit)
        offset = max(int(offset or 0), 0)
        params: list[tuple[str, str]] = [
            ("range", f"{offset}-{offset + limit - 1}"),
            ("order", "DESC" if str(order).upper() == "DESC" else "ASC"),
        ]
        for i, crit in enumerate(criteria or []):
            fid = await self._field_id(itemtype, crit.field)
            value = crit.value
            if crit.op in ("isnull", "isnotnull"):
                value = ""
            params += [
                (f"criteria[{i}][field]", str(fid)),
                (f"criteria[{i}][searchtype]", SEARCHTYPE[crit.op]),
                (f"criteria[{i}][value]", "" if value is None else str(value)),
            ]
            if i:
                params.append((f"criteria[{i}][link]", crit.link))
        for i, name in enumerate(fields or []):
            params.append((f"forcedisplay[{i}]", str(await self._field_id(itemtype, name))))
        if sort:
            params.append(("sort", str(await self._field_id(itemtype, sort))))

        resp = await self._request("GET", f"{API}/search/{itemtype}", params=params)
        body = resp.json() or {}
        rows = [await self._label_row(itemtype, r) for r in (body.get("data") or [])]
        total = int(body.get("totalcount") or len(rows))
        return SearchResult(
            rows=rows, total=total, offset=offset, itemtype=itemtype,
            truncated=total > offset + len(rows),
        )

    async def get_item(self, itemtype: str, item_id: int, **opts: Any) -> dict[str, Any]:
        params = {
            # Sem expand_dropdowns o GLPI devolve só o ID da FK: "status": 2,
            # "users_id_recipient": 41. Expandido vira texto, que é o que o
            # agente consegue usar sem uma segunda volta ao servidor.
            "expand_dropdowns": "true" if opts.get("expand_dropdowns", True) else "false",
            "get_hateoas": "false",
        }
        if opts.get("with_devices"):
            params["with_devices"] = "true"
        resp = await self._request("GET", f"{API}/{itemtype}/{int(item_id)}", params=params)
        return resp.json() or {}

    async def sub_items(
        self, itemtype: str, item_id: int, subtype: str, *, limit: int | None = None, offset: int = 0
    ) -> SearchResult:
        real, _ = _subitem(subtype)
        limit = self.clamp(limit)
        resp = await self._request(
            "GET",
            f"{API}/{itemtype}/{int(item_id)}/{real}",
            params={"range": f"{offset}-{offset + limit - 1}", "expand_dropdowns": "true"},
        )
        body = resp.json()
        rows = body if isinstance(body, list) else (body.get("data") or [])
        total = _content_range_total(resp) or len(rows)
        return SearchResult(rows=rows, total=total, offset=offset, itemtype=real,
                            truncated=total > offset + len(rows))

    async def create_item(
        self, itemtype: str, data: dict[str, Any], *, operation: str = ""
    ) -> dict[str, Any]:
        self._guard_write(operation)
        resp = await self._request("POST", f"{API}/{itemtype}", json_body={"input": data})
        return _first(resp.json())

    async def update_item(self, itemtype: str, item_id: int, data: dict[str, Any]) -> dict[str, Any]:
        self._guard_write()
        payload = {"input": {**data, "id": int(item_id)}}
        resp = await self._request("PUT", f"{API}/{itemtype}/{int(item_id)}", json_body=payload)
        return _first(resp.json())

    async def delete_item(self, itemtype: str, item_id: int, *, purge: bool = False) -> dict[str, Any]:
        self._guard_write()
        resp = await self._request(
            "DELETE",
            f"{API}/{itemtype}/{int(item_id)}",
            params={"force_purge": "true" if purge else "false"},
        )
        return _first(resp.json() if resp.content else {"ok": True})

    async def add_sub_item(
        self, itemtype: str, item_id: int, subtype: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        self._guard_write()
        real, shape = _subitem(subtype)
        payload = dict(data)
        if shape == "polymorphic":
            payload.update({"items_id": int(item_id), "itemtype": itemtype})
        else:
            fk = DIRECT_FK.get(itemtype)
            if not fk:
                raise GLPIError(f"{subtype} não se aplica a {itemtype}")
            payload[fk] = int(item_id)
        resp = await self._request("POST", f"{API}/{real}", json_body={"input": payload})
        return _first(resp.json())


# ── auxiliares ──────────────────────────────────────────────────────────────
def _subitem(subtype: str) -> tuple[str, str]:
    key = str(subtype).strip().lower()
    if key not in SUBITEMS:
        raise GLPIError(f"sub-item {subtype!r} inválido. Use: {', '.join(SUBITEMS)}")
    return SUBITEMS[key]


def _first(body: Any) -> dict[str, Any]:
    """A API legada devolve ora objeto, ora lista de um elemento."""
    if isinstance(body, list):
        return body[0] if body and isinstance(body[0], dict) else {"result": body}
    return body if isinstance(body, dict) else {"result": body}


def _content_range_total(resp: httpx.Response) -> int:
    raw = resp.headers.get("Content-Range", "")
    if "/" in raw:
        try:
            return int(raw.rsplit("/", 1)[-1])
        except ValueError:
            return 0
    return 0


def _message(resp: httpx.Response) -> str:
    """Extrai a mensagem de erro do GLPI, que vem como ["ERROR_X", "texto"]."""
    try:
        body = resp.json()
    except ValueError:
        return (resp.text or resp.reason_phrase or "erro no GLPI")[:200]
    if isinstance(body, list) and body:
        parts = [str(p) for p in body if p]
        return " — ".join(parts)[:400] or "erro no GLPI"
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:400]
    return str(body)[:200]
