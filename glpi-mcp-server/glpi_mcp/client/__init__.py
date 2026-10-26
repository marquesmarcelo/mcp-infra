"""Clientes HTTP do GLPI — um por geração de API.

`build()` escolhe a implementação a partir do Settings. As tools nunca sabem
qual das duas está em uso: falam só com a interface de `base.GLPIBackend`.
"""
from __future__ import annotations

from ..config import HL, LEGACY, Settings
from .base import Criterion, GLPIBackend, SearchResult
from .hl import HLClient
from .legacy import LegacyClient

__all__ = ["build", "GLPIBackend", "SearchResult", "Criterion", "LegacyClient", "HLClient"]


def build(settings: Settings) -> GLPIBackend:
    if settings.flavor == LEGACY:
        return LegacyClient(settings)
    if settings.flavor == HL:
        return HLClient(settings)
    raise ValueError(f"flavor desconhecido: {settings.flavor}")
