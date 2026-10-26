"""Erros do glpi-mcp.

As tools devolvem mensagem de erro em texto para o modelo; nada de traceback
vazando para o cliente MCP. GLPIError carrega o que é útil para o agente
decidir o próximo passo (status HTTP e mensagem do GLPI), e nada além disso.
"""


class GLPIError(Exception):
    """Falha vinda do GLPI (HTTP != 2xx, sessão inválida, itemtype inexistente)."""

    def __init__(self, message: str, *, status: int | None = None, detail: str = ""):
        self.status = status
        self.detail = detail
        super().__init__(message if not status else f"[HTTP {status}] {message}")


class ConfigError(Exception):
    """Configuração incompleta ou contraditória — falha no boot, não em runtime."""


class ReadOnlyError(Exception):
    """Tentativa de escrita com GLPI_MCP_READ_ONLY=true.

    Não deveria acontecer: em read-only as tools de escrita nem são
    registradas. Existe como segunda barreira, no cliente HTTP.
    """
