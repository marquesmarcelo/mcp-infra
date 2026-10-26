"""Entrypoint: python -m glpi_mcp."""
from __future__ import annotations

import asyncio
import logging
import sys

from . import __version__, app as app_module, config
from .errors import ConfigError


def _logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # httpx loga cada request em INFO, com URL — em busca isso vira ruído e
    # ainda carrega valor de filtro para o log.
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def _boot_probe(backend) -> dict:
    """Ping de boot, num loop descartável.

    O pool do httpx fica preso ao event loop onde o cliente nasceu. Como este
    loop morre antes do uvicorn abrir o dele, o cliente é fechado aqui: a
    propriedade `http` o recria sozinha na primeira chamada real.
    """
    try:
        return await backend.ping()
    finally:
        await backend.aclose()


def main() -> int:
    try:
        settings = config.load()
    except ConfigError as exc:
        print(f"ERRO de configuração: {exc}", file=sys.stderr)
        return 2

    _logging(settings.log_level)
    log = logging.getLogger("glpi_mcp")
    log.info("glpi-mcp-server %s — %s", __version__, settings.redacted())
    for aviso in settings.warnings:
        log.warning(aviso)
    if settings.read_only:
        log.info("modo somente-leitura: as tools de escrita não serão registradas")

    asgi, backend, registered = app_module.build(settings)
    for kind, names in registered.items():
        if names:
            log.info("%s: %s", kind, ", ".join(names))

    # Sonda de boot: credencial errada aparece agora, no log do deploy, e não
    # na primeira chamada do agente. Não é fatal — o GLPI pode estar subindo
    # junto, e /ready segura o tráfego até ele responder.
    try:
        log.info("GLPI respondeu: %s", asyncio.run(_boot_probe(backend)))
    except Exception as exc:  # noqa: BLE001
        log.warning("GLPI não respondeu no boot (%s). Servindo mesmo assim; /ready fica 503.", exc)

    import uvicorn

    uvicorn.run(
        asgi,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
