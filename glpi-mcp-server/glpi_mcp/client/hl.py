"""Cliente da API v2 (High-Level) do GLPI 11.x — /api.php.

Diferenças que moldam o código, todas confirmadas na fonte do GLPI
(`src/Glpi/Api/HL/`):

* **OAuth2** em `POST /api.php/token`, Bearer com validade curta (1h por
  padrão). Token é renovado sozinho antes de expirar e, em 401, uma vez.
* **Rota por namespace**, não por itemtype solto: `/Assistance/Ticket`,
  `/Assets/Computer`, `/Administration/User`, `/Management/Contract`,
  `/Knowledgebase/Article`. O mapa abaixo é estático, mas é refinado na
  primeira chamada pelo OpenAPI que a própria instância publica em
  `/api.php/doc.json` — assim uma instalação com plugin ou versão diferente
  não depende do mapa estar certo.
* **Busca em RSQL** (`filter=status==1;name=ilike=*server*`), por nome de
  campo. `;` é AND e `,` é OR (Glpi\\Api\\HL\\RSQL\\Lexer).
* **PATCH** para atualizar, não PUT. Sub-item de chamado vive sob
  `/{id}/Timeline/{tipo}`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from ..errors import GLPIError
from .base import Criterion, GLPIBackend, SearchResult

log = logging.getLogger(__name__)

# Operador neutro -> RSQL (Glpi\Api\HL\RSQL\Parser).
# `contains`/`beginswith`/`endswith` viram ilike com curinga `*`.
RSQL_OP = {
    "equals": "==",
    "notequals": "!=",
    "contains": "=ilike=",
    "beginswith": "=ilike=",
    "endswith": "=ilike=",
    "lessthan": "=lt=",
    "morethan": "=gt=",
    "isnull": "=isnull=",
    "isnotnull": "=notnull=",
}
WILDCARD = {"contains": "*{}*", "beginswith": "{}*", "endswith": "*{}"}

# Mapa estático itemtype -> namespace. Ponto de partida; o OpenAPI da
# instância manda quando está acessível.
NAMESPACES: dict[str, str] = {
    # Assistance (ITILController)
    "Ticket": "Assistance", "Change": "Assistance", "Problem": "Assistance",
    # Assets (AssetController)
    **{t: "Assets" for t in (
        "Computer", "Monitor", "NetworkEquipment", "Peripheral", "Phone", "Printer",
        "Software", "SoftwareVersion", "SoftwareLicense", "Rack", "Enclosure", "PDU",
        "Unmanaged", "Appliance", "Cartridge", "CartridgeItem", "Consumable",
        "ConsumableItem", "Certificate", "OperatingSystem", "SoftwareCategory",
    )},
    # Administration (AdministrationController)
    **{t: "Administration" for t in (
        "User", "Group", "Entity", "Profile", "UserCategory", "UserTitle", "EventLog",
    )},
    # Management (ManagementController)
    **{t: "Management" for t in (
        "Budget", "Cluster", "Contact", "Contract", "Database", "DatabaseInstance",
        "DataCenter", "Document", "Domain", "DomainRecord", "License", "Line", "Supplier",
    )},
    # Knowledgebase (KnowbaseController) — a rota é /Article, não /KBArticle
    "KBArticle": "Knowledgebase", "Article": "Knowledgebase", "KnowbaseItem": "Knowledgebase",
}
# Itemtype -> segmento de rota, quando diferem.
ROUTE_ALIAS = {"KBArticle": "Article", "KnowbaseItem": "Article"}

# Sub-item neutro -> segmento sob /Timeline.
TIMELINE = {
    "followup": "Followup",
    "task": "Task",
    "solution": "Solution",
    "validation": "Validation",
    "document": "Document",
}


class HLClient(GLPIBackend):
    flavor = "hl"

    def __init__(self, settings):
        super().__init__(settings)
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()
        self._routes: dict[str, str] = dict(NAMESPACES) | settings.hl_routes_override
        self._schemas: dict[str, Any] | None = None
        self._discovered = False

    @property
    def _base(self) -> str:
        return f"/api.php/{self.s.hl_api_version}"

    # ── OAuth2 ──────────────────────────────────────────────────────────────
    async def _fetch_token(self) -> tuple[str, float]:
        body: dict[str, Any] = {
            "client_id": self.s.oauth_client_id,
            "client_secret": self.s.oauth_client_secret,
            "scope": self.s.oauth_scopes,
        }
        if self.s.oauth_user:
            body |= {
                "grant_type": "password",
                "username": self.s.oauth_user,
                "password": self.s.oauth_password,
            }
        else:
            body["grant_type"] = "client_credentials"
        try:
            resp = await self.http.post("/api.php/token", json=body)
        except httpx.HTTPError as exc:
            raise GLPIError(f"não consegui falar com o GLPI em {self.s.url}: {exc}") from exc
        if resp.status_code >= 400:
            raise GLPIError(
                f"OAuth2 recusou o client ({_message(resp)}). Confira "
                f"GLPI_OAUTH_CLIENT_ID/SECRET e o grant habilitado no GLPI.",
                status=resp.status_code,
                detail=resp.text[:400],
            )
        data = resp.json() or {}
        token = data.get("access_token")
        if not token:
            raise GLPIError("/api.php/token não devolveu access_token")
        # Renova com folga: um token que expira no meio do voo vira 401 que o
        # agente lê como falha de permissão.
        ttl = float(data.get("expires_in") or 3600)
        log.info("token OAuth2 do GLPI obtido (ttl=%ss)", int(ttl))
        return token, time.monotonic() + max(ttl - 60, 30)

    async def _token(self) -> str:
        async with self._lock:
            if self._access_token is None or time.monotonic() >= self._expires_at:
                self._access_token, self._expires_at = await self._fetch_token()
            return self._access_token

    async def _drop_token(self) -> None:
        async with self._lock:
            self._access_token = None
            self._expires_at = 0.0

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
        headers = {
            "Authorization": f"Bearer {await self._token()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            resp = await self.http.request(method, path, params=params, json=json_body, headers=headers)
        except httpx.HTTPError as exc:
            raise GLPIError(f"falha de rede falando com o GLPI: {exc}") from exc

        if resp.status_code == 401 and retry:
            log.info("token OAuth2 recusado, renovando")
            await self._drop_token()
            return await self._request(method, path, params=params, json_body=json_body, retry=False)
        if resp.status_code >= 400:
            raise GLPIError(_message(resp), status=resp.status_code, detail=resp.text[:400])
        return resp

    # ── descoberta de rotas ─────────────────────────────────────────────────
    async def _discover(self) -> None:
        """Refina o mapa de namespaces com o OpenAPI da própria instância.

        Best-effort de propósito: se o /doc.json não abrir (desabilitado,
        proxy, versão diferente), seguimos com o mapa estático. Falhar aqui
        derrubaria o servidor inteiro por causa de documentação.
        """
        if self._discovered:
            return
        self._discovered = True
        try:
            resp = await self._request("GET", "/api.php/doc.json")
            spec = resp.json() or {}
        except Exception as exc:  # noqa: BLE001 - descoberta é opcional
            log.warning("não consegui ler /api.php/doc.json (%s); uso o mapa estático", exc)
            return

        found = 0
        for raw_path in (spec.get("paths") or {}):
            parts = [p for p in str(raw_path).strip("/").split("/") if p]
            # Interessa /{Namespace}/{Itemtype} — dois segmentos literais,
            # sem placeholder. Versão na frente é opcional.
            if parts and parts[0].startswith("v"):
                parts = parts[1:]
            if len(parts) != 2 or any("{" in p for p in parts):
                continue
            namespace, itemtype = parts
            if itemtype not in self._routes and namespace[:1].isupper():
                self._routes[itemtype] = namespace
                found += 1
        self._schemas = (spec.get("components") or {}).get("schemas") or {}
        log.info("OpenAPI lido: %s rota(s) nova(s), %s schema(s)", found, len(self._schemas or {}))

    async def _path(self, itemtype: str, *suffix: str) -> str:
        await self._discover()
        namespace = self._routes.get(itemtype)
        if not namespace:
            known = ", ".join(sorted(self._routes)[:20])
            raise GLPIError(
                f"não sei em que namespace da API v2 fica {itemtype!r}. Defina em "
                f"GLPI_HL_ROUTES (ex.: {{\"{itemtype}\": \"Assets\"}}). Conhecidos: {known}…"
            )
        segment = ROUTE_ALIAS.get(itemtype, itemtype)
        tail = "/".join(str(s) for s in suffix if s not in (None, ""))
        return f"{self._base}/{namespace}/{segment}" + (f"/{tail}" if tail else "")

    # ── operações ───────────────────────────────────────────────────────────
    async def ping(self) -> dict[str, Any]:
        resp = await self._request("GET", "/api.php/session")
        body = resp.json() or {}
        session = body.get("session") if isinstance(body.get("session"), dict) else body
        return {
            "flavor": self.flavor,
            "api": f"{self.s.url}{self._base}",
            "user": session.get("user") or session.get("glpiname") or session.get("name"),
            "entity": session.get("active_entity") or session.get("glpiactive_entity_name"),
            "profile": session.get("active_profile") or session.get("profile"),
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
        params: dict[str, Any] = {"start": offset, "limit": limit}
        rsql = _rsql(criteria or [])
        if rsql:
            params["filter"] = rsql
        if sort:
            params["sort"] = f"{sort}:{'DESC' if str(order).upper() == 'DESC' else 'ASC'}"

        resp = await self._request("GET", await self._path(itemtype), params=params)
        body = resp.json()
        if isinstance(body, list):
            rows, total = body, _content_range_total(resp) or len(body)
        else:
            body = body or {}
            rows = body.get("results") or body.get("data") or []
            total = int(body.get("total") or _content_range_total(resp) or len(rows))

        # A API v2 devolve o objeto inteiro; `fields` recorta do lado de cá
        # para não estourar o contexto do agente com 80 colunas por linha.
        if fields:
            wanted = [str(f) for f in fields]
            rows = [{k: r.get(k) for k in wanted if k in r} for r in rows if isinstance(r, dict)]
        return SearchResult(rows=rows, total=total, offset=offset, itemtype=itemtype,
                            truncated=total > offset + len(rows))

    async def get_item(self, itemtype: str, item_id: int, **opts: Any) -> dict[str, Any]:
        resp = await self._request("GET", await self._path(itemtype, int(item_id)))
        return resp.json() or {}

    async def sub_items(
        self, itemtype: str, item_id: int, subtype: str, *, limit: int | None = None, offset: int = 0
    ) -> SearchResult:
        path = await self._path(itemtype, int(item_id), "Timeline", _timeline(subtype))
        resp = await self._request("GET", path, params={"start": offset, "limit": self.clamp(limit)})
        body = resp.json()
        rows = body if isinstance(body, list) else ((body or {}).get("results") or [])
        total = int((body or {}).get("total", 0)) if isinstance(body, dict) else len(rows)
        return SearchResult(rows=rows, total=total or len(rows), offset=offset, itemtype=subtype)

    async def create_item(
        self, itemtype: str, data: dict[str, Any], *, operation: str = ""
    ) -> dict[str, Any]:
        self._guard_write(operation)
        resp = await self._request("POST", await self._path(itemtype), json_body=data)
        return _created(resp)

    async def update_item(self, itemtype: str, item_id: int, data: dict[str, Any]) -> dict[str, Any]:
        self._guard_write()
        resp = await self._request("PATCH", await self._path(itemtype, int(item_id)), json_body=data)
        return _body_or_ok(resp, item_id)

    async def delete_item(self, itemtype: str, item_id: int, *, purge: bool = False) -> dict[str, Any]:
        self._guard_write()
        resp = await self._request(
            "DELETE",
            await self._path(itemtype, int(item_id)),
            params={"force": "true"} if purge else None,
        )
        return _body_or_ok(resp, item_id)

    async def add_sub_item(
        self, itemtype: str, item_id: int, subtype: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        self._guard_write()
        path = await self._path(itemtype, int(item_id), "Timeline", _timeline(subtype))
        resp = await self._request("POST", path, json_body=data)
        return _created(resp)

    async def field_catalog(self, itemtype: str) -> dict[str, Any]:
        """Campos do itemtype, tirados do schema OpenAPI da instância.

        Sem OpenAPI, cai para a introspecção de um item real — pior (só vê os
        campos preenchidos naquele registro) mas melhor que devolver nada.
        """
        await self._discover()
        for name, schema in (self._schemas or {}).items():
            if name.lower() in (itemtype.lower(), ROUTE_ALIAS.get(itemtype, "").lower()):
                props = (schema or {}).get("properties") or {}
                return {
                    "itemtype": itemtype,
                    "source": "openapi",
                    "count": len(props),
                    "fields": sorted(
                        ({"field": k, "type": (v or {}).get("type") or "", "name": (v or {}).get("description") or k}
                         for k, v in props.items()),
                        key=lambda f: f["field"],
                    ),
                }
        sample = await self.search(itemtype, limit=1)
        row = sample.rows[0] if sample.rows else {}
        return {
            "itemtype": itemtype,
            "source": "amostra de 1 registro (OpenAPI indisponível)",
            "count": len(row),
            "fields": sorted(
                ({"field": k, "type": type(v).__name__, "name": k} for k, v in row.items()),
                key=lambda f: f["field"],
            ),
        }


# ── auxiliares ──────────────────────────────────────────────────────────────
def _timeline(subtype: str) -> str:
    key = str(subtype).strip().lower()
    if key not in TIMELINE:
        raise GLPIError(f"sub-item {subtype!r} inválido. Use: {', '.join(TIMELINE)}")
    return TIMELINE[key]


def _quote(value: Any) -> str:
    """Valor RSQL. Aspas quando há caractere que o lexer usaria como sintaxe."""
    text = "" if value is None else str(value)
    if text == "" or any(c in text for c in ' ;,()="\''):
        return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return text


def _rsql(criteria: list[Criterion]) -> str:
    out = ""
    for i, crit in enumerate(criteria):
        if crit.op in ("under", "notunder"):
            raise GLPIError(
                f"operador {crit.op!r} só existe na API legada (GLPI 10); "
                f"na v2 filtre pela entidade explicitamente"
            )
        op = RSQL_OP[crit.op]
        if crit.op in ("isnull", "isnotnull"):
            expr = f"{crit.field}{op}"
        else:
            raw = WILDCARD.get(crit.op, "{}").format("" if crit.value is None else crit.value)
            expr = f"{crit.field}{op}{_quote(raw)}"
        if i:
            # `;` = AND, `,` = OR. RSQL não tem negação de junção: AND NOT
            # vira AND sobre o operador invertido, que o chamador já escolheu.
            out += ";" if crit.link.startswith("AND") else ","
        out += expr
    return out


def _content_range_total(resp: httpx.Response) -> int:
    raw = resp.headers.get("Content-Range", "")
    if "/" in raw:
        try:
            return int(raw.rsplit("/", 1)[-1])
        except ValueError:
            return 0
    return 0


def _created(resp: httpx.Response) -> dict[str, Any]:
    """POST na v2 responde 201 com Location e, às vezes, corpo vazio."""
    out: dict[str, Any] = {}
    if resp.content:
        try:
            body = resp.json()
            out = body if isinstance(body, dict) else {"result": body}
        except ValueError:
            out = {}
    location = resp.headers.get("Location", "")
    if location and "id" not in out:
        tail = location.rstrip("/").rsplit("/", 1)[-1]
        if tail.isdigit():
            out["id"] = int(tail)
    out.setdefault("location", location)
    return out


def _body_or_ok(resp: httpx.Response, item_id: int) -> dict[str, Any]:
    if resp.content:
        try:
            body = resp.json()
            if isinstance(body, dict):
                return body
        except ValueError:
            pass
    return {"id": int(item_id), "ok": True, "status": resp.status_code}


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return (resp.text or resp.reason_phrase or "erro no GLPI")[:200]
    if isinstance(body, dict):
        for key in ("detail", "message", "error_description", "error", "title"):
            if body.get(key):
                return str(body[key])[:400]
        return json.dumps(body)[:400]
    if isinstance(body, list) and body:
        return " — ".join(str(p) for p in body if p)[:400]
    return str(body)[:200]
