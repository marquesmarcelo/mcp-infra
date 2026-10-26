"""Registro das tools MCP.

O gate de escrita é aqui, e é por registro — não por checagem em runtime.
Com GLPI_MCP_READ_ONLY=true a tool de escrita nunca é registrada: o gateway
não a descobre, ela não aparece em /tools, e portanto não há como cair num
virtual server por engano de allowlist. Recusar em runtime seria fraco
demais para este projeto, onde o perfil `soc-n1` é montado a partir do que o
gateway enxerga.

A convenção de nome (`glpi_<objeto>_<verbo>`) não é estética: o
classify-tools.py do mcp-infra separa leitura de escrita pelo último
segmento do nome. `ticket_get` cai no perfil de triagem,
`ticket_create` não.
"""
from __future__ import annotations

import inspect
import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from ..client.base import GLPIBackend
from ..config import Settings
from ..errors import GLPIError, ReadOnlyError

log = logging.getLogger(__name__)

READ, WRITE, DELETE = "read", "write", "delete"
# Escrita de entrada: cria registro novo, não altera nem apaga o que existe.
# Sobrevive ao modo somente-leitura quando explicitamente liberada, porque
# abrir chamado a partir de um alerta é operação de triagem, não de operação.
INTAKE = "intake"


@dataclass
class Ctx:
    """Dependências que as tools usam. Preenchido uma vez, no boot."""

    backend: GLPIBackend
    settings: Settings


ctx: Ctx | None = None


def deps() -> Ctx:
    if ctx is None:
        raise RuntimeError("registry.register() não foi chamado")
    return ctx


@dataclass
class Spec:
    name: str
    kind: str
    fn: Callable[..., Any]


_SPECS: list[Spec] = []


def tool(name: str, kind: str = READ) -> Callable[[Callable], Callable]:
    """Declara uma tool. A docstring da função vira a descrição no MCP."""

    def decorate(fn: Callable) -> Callable:
        if kind not in (READ, WRITE, DELETE, INTAKE):
            raise ValueError(f"kind inválido: {kind}")
        _SPECS.append(Spec(name=name, kind=kind, fn=_wrap(name, fn)))
        return fn

    return decorate


def _wrap(name: str, fn: Callable) -> Callable:
    """Serializa a saída e normaliza o erro.

    Erro do GLPI e erro de uso viram mensagem que o modelo consegue usar para
    corrigir a chamada. Erro inesperado vira mensagem genérica — o traceback
    fica no log do servidor, não na resposta do cliente.

    A assinatura é copiada à mão em vez de functools.wraps: wraps deixaria
    __wrapped__ apontando para a função original, e o FastMCP leria dali o
    retorno `dict`, passando a exigir structured output e a validar esta
    string JSON contra um schema de objeto. Os parâmetros são os mesmos (é
    deles que sai o input schema); o retorno declarado é o real, `str`.
    """

    async def run(*args: Any, **kwargs: Any) -> str:
        try:
            result = await fn(*args, **kwargs)
        except (GLPIError, ReadOnlyError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - fronteira com o cliente MCP
            log.exception("falha inesperada em %s", name)
            raise ToolError(f"falha interna em {name}: {type(exc).__name__}") from exc
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    signature = inspect.signature(fn)
    run.__name__ = getattr(fn, "__name__", name)
    run.__qualname__ = getattr(fn, "__qualname__", name)
    run.__module__ = getattr(fn, "__module__", __name__)
    run.__doc__ = inspect.getdoc(fn)
    run.__signature__ = signature.replace(return_annotation=str)
    run.__annotations__ = {**getattr(fn, "__annotations__", {}), "return": str}
    return run


class ToolError(Exception):
    """Erro já formatado para o cliente MCP."""


def register(mcp: Any, backend: GLPIBackend, settings: Settings) -> dict[str, list[str]]:
    """Registra as tools permitidas pela postura atual. Devolve o que entrou."""
    global ctx
    ctx = Ctx(backend=backend, settings=settings)

    # Importa os módulos pelo efeito colateral do @tool.
    from . import admin, assets, core, itil, knowledge  # noqa: F401

    allowed = {READ}
    if settings.allow_ticket_create:
        allowed.add(INTAKE)
    if not settings.read_only:
        allowed.update({WRITE, INTAKE})
        if settings.allow_delete:
            allowed.add(DELETE)

    registered: dict[str, list[str]] = {READ: [], WRITE: [], DELETE: [], INTAKE: []}
    skipped: list[str] = []
    for spec in sorted(_SPECS, key=lambda s: s.name):
        if spec.kind not in allowed:
            skipped.append(spec.name)
            continue
        mcp.add_tool(
            spec.fn,
            name=spec.name,
            description=inspect.getdoc(spec.fn) or "",
        )
        registered[spec.kind].append(spec.name)

    log.info(
        "tools registradas: %s leitura, %s abertura, %s escrita, %s remoção "
        "(%s ocultas pela postura)",
        len(registered[READ]), len(registered[INTAKE]), len(registered[WRITE]),
        len(registered[DELETE]), len(skipped),
    )
    if settings.read_only and registered[INTAKE]:
        log.info(
            "exceção ao somente-leitura ativa (GLPI_MCP_ALLOW_TICKET_CREATE): %s",
            ", ".join(registered[INTAKE]),
        )
    if skipped:
        log.info("ocultas: %s", ", ".join(skipped))
    return registered
