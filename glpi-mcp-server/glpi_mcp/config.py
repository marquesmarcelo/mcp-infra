"""Configuração por variável de ambiente.

Duas decisões ficam aqui e valem a pena explicar:

1. `flavor` — GLPI 10 (API legada, apirest.php) e GLPI 11 (API v2, api.php)
   não compartilham autenticação nem formato de busca. A escolha é explícita
   em GLPI_API_FLAVOR; em "auto" ela é deduzida das credenciais presentes,
   sem sondar a rede (probe daria resposta diferente conforme o proxy na
   frente do GLPI).

2. `read_only` — default TRUE, igual ao rancher-mcp deste repo. Em read-only
   as tools de escrita não são sequer registradas, então o gateway nunca as
   descobre e elas não podem entrar em nenhum virtual server por engano.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .errors import ConfigError

LEGACY = "legacy"   # GLPI 10.x — /apirest.php
HL = "hl"           # GLPI 11.x — /api.php/v2 (High-Level API)


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "sim")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} precisa ser inteiro, veio {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    # ── GLPI ────────────────────────────────────────────────────────────────
    url: str
    flavor: str
    verify_ssl: bool | str
    timeout: float

    # API legada (GLPI 10)
    app_token: str
    user_token: str
    username: str
    password: str

    # API v2 (GLPI 11) — OAuth2
    oauth_client_id: str
    oauth_client_secret: str
    oauth_scopes: str
    oauth_user: str
    oauth_password: str
    hl_api_version: str
    hl_routes_override: dict[str, str]

    # ── Postura ─────────────────────────────────────────────────────────────
    read_only: bool
    allow_delete: bool
    allow_ticket_create: bool

    # ── Transporte MCP ──────────────────────────────────────────────────────
    host: str
    port: int
    auth_token: str
    allowed_hosts: tuple[str, ...]
    log_level: str

    # ── Limites ─────────────────────────────────────────────────────────────
    default_limit: int
    max_limit: int

    entity_scope: dict[str, str] = field(default_factory=dict)
    # Avisos coletados no load(); o __main__ os registra depois de configurar
    # o logging. Não são erros: o servidor sobe, mas com ressalva.
    warnings: tuple[str, ...] = ()

    @property
    def is_legacy(self) -> bool:
        return self.flavor == LEGACY

    @property
    def write_exemptions(self) -> frozenset[str]:
        """Escritas permitidas apesar do modo somente-leitura.

        Abrir chamado a partir de um alerta é a operação de triagem mais
        natural do SOC, e é de baixo risco: cria registro novo, não altera
        nem apaga nada existente. Fica como exceção nomeada em vez de
        desligar o read-only inteiro — assim atualizar, encerrar e remover
        continuam fora.
        """
        return frozenset({"ticket_create"}) if self.allow_ticket_create else frozenset()

    def redacted(self) -> dict[str, object]:
        """Resumo para o log de boot. Nunca inclui segredo."""
        return {
            "url": self.url,
            "flavor": self.flavor,
            "verify_ssl": self.verify_ssl,
            "read_only": self.read_only,
            "allow_delete": self.allow_delete,
            "allow_ticket_create": self.allow_ticket_create,
            "auth": "bearer" if self.auth_token else "none",
            "default_limit": self.default_limit,
            "max_limit": self.max_limit,
        }


def _resolve_flavor(explicit: str, *, has_oauth: bool, has_legacy: bool) -> str:
    explicit = (explicit or "auto").strip().lower()
    aliases = {
        "10": LEGACY, "v1": LEGACY, "legacy": LEGACY, "apirest": LEGACY,
        "11": HL, "v2": HL, "hl": HL, "highlevel": HL, "high-level": HL,
    }
    if explicit != "auto":
        if explicit not in aliases:
            raise ConfigError(
                f"GLPI_API_FLAVOR={explicit!r} inválido. Use 10 (GLPI 10, apirest.php) "
                f"ou 11 (GLPI 11, api.php/v2), ou auto."
            )
        return aliases[explicit]

    # auto: deduz da credencial presente. OAuth2 só existe na v2; App-Token só
    # na legada. Ter as duas é ambíguo — exige escolha explícita.
    if has_oauth and has_legacy:
        raise ConfigError(
            "GLPI_API_FLAVOR=auto mas há credencial das duas APIs "
            "(OAuth2 e App-Token/User-Token). Defina GLPI_API_FLAVOR=10 ou 11."
        )
    if has_oauth:
        return HL
    if has_legacy:
        return LEGACY
    raise ConfigError(
        "Nenhuma credencial de GLPI definida. Para GLPI 10 defina "
        "GLPI_APP_TOKEN + (GLPI_USER_TOKEN ou GLPI_USERNAME/GLPI_PASSWORD); "
        "para GLPI 11 defina GLPI_OAUTH_CLIENT_ID/GLPI_OAUTH_CLIENT_SECRET."
    )


def load() -> Settings:
    url = (os.getenv("GLPI_URL") or "").strip().rstrip("/")
    if not url:
        raise ConfigError("GLPI_URL não definido (ex.: https://glpi.example.br)")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"GLPI_URL precisa começar com http:// ou https:// — veio {url!r}")

    app_token = os.getenv("GLPI_APP_TOKEN", "").strip()
    user_token = os.getenv("GLPI_USER_TOKEN", "").strip()
    username = os.getenv("GLPI_USERNAME", "").strip()
    password = os.getenv("GLPI_PASSWORD", "")

    oauth_client_id = os.getenv("GLPI_OAUTH_CLIENT_ID", "").strip()
    oauth_client_secret = os.getenv("GLPI_OAUTH_CLIENT_SECRET", "").strip()

    flavor = _resolve_flavor(
        os.getenv("GLPI_API_FLAVOR", "auto"),
        has_oauth=bool(oauth_client_id and oauth_client_secret),
        has_legacy=bool(app_token or user_token or username),
    )

    if flavor == LEGACY and not (user_token or (username and password)):
        raise ConfigError(
            "GLPI 10 (API legada) precisa de GLPI_USER_TOKEN ou "
            "GLPI_USERNAME + GLPI_PASSWORD para abrir sessão."
        )
    if flavor == HL and not (oauth_client_id and oauth_client_secret):
        raise ConfigError(
            "GLPI 11 (API v2) precisa de GLPI_OAUTH_CLIENT_ID e GLPI_OAUTH_CLIENT_SECRET."
        )

    # verify_ssl aceita bool ou caminho de CA bundle — o GLPI interno costuma
    # ter certificado de CA própria, e apontar o bundle é melhor que desligar.
    raw_verify = (os.getenv("GLPI_VERIFY_SSL") or "true").strip()
    if raw_verify.lower() in ("1", "true", "yes", "on", "sim"):
        verify: bool | str = True
    elif raw_verify.lower() in ("0", "false", "no", "off", "nao", "não"):
        verify = False
    else:
        verify = raw_verify  # caminho para CA bundle

    routes_raw = os.getenv("GLPI_HL_ROUTES", "").strip()
    try:
        routes = json.loads(routes_raw) if routes_raw else {}
    except json.JSONDecodeError as exc:
        raise ConfigError(f"GLPI_HL_ROUTES não é JSON válido: {exc}") from exc
    if not isinstance(routes, dict):
        raise ConfigError('GLPI_HL_ROUTES precisa ser um objeto JSON {"Ticket": "Assistance"}')

    avisos: list[str] = []
    if flavor == LEGACY and not app_token:
        # O App-Token é opcional na especificação do GLPI, mas a maioria das
        # instalações o exige — e sem ele TODA chamada morre em
        # ERROR_APP_TOKEN_PARAMETERS_MISSING, não só algumas. Melhor dizer no
        # boot do que descobrir na primeira tool.
        avisos.append(
            "GLPI_APP_TOKEN não definido. Ele é opcional na especificação, mas "
            "a maioria das instalações o exige — sem ele o GLPI responde "
            "ERROR_APP_TOKEN_PARAMETERS_MISSING a todas as chamadas. "
            "Gere em Configurar → Geral → API → Clientes da API."
        )

    max_limit = _int("GLPI_MAX_LIMIT", 200)
    default_limit = min(_int("GLPI_DEFAULT_LIMIT", 25), max_limit)

    return Settings(
        url=url,
        flavor=flavor,
        verify_ssl=verify,
        timeout=float(_int("GLPI_TIMEOUT", 30)),
        app_token=app_token,
        user_token=user_token,
        username=username,
        password=password,
        oauth_client_id=oauth_client_id,
        oauth_client_secret=oauth_client_secret,
        oauth_scopes=os.getenv("GLPI_OAUTH_SCOPES", "api").strip(),
        oauth_user=os.getenv("GLPI_OAUTH_USER", "").strip(),
        oauth_password=os.getenv("GLPI_OAUTH_PASSWORD", ""),
        hl_api_version=os.getenv("GLPI_HL_API_VERSION", "v2").strip().strip("/"),
        hl_routes_override={str(k): str(v) for k, v in routes.items()},
        read_only=_bool("GLPI_MCP_READ_ONLY", True),
        allow_delete=_bool("GLPI_MCP_ALLOW_DELETE", False),
        allow_ticket_create=_bool("GLPI_MCP_ALLOW_TICKET_CREATE", False),
        host=os.getenv("MCP_HOST", "0.0.0.0"),
        port=_int("MCP_PORT", 8080),
        auth_token=os.getenv("GLPI_MCP_TOKEN", "").strip(),
        allowed_hosts=tuple(
            h.strip() for h in os.getenv("GLPI_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
        ),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        default_limit=default_limit,
        max_limit=max_limit,
        warnings=tuple(avisos),
    )
