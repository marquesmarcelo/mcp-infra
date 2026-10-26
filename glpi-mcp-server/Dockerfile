# glpi-mcp-server — imagem de runtime.
#
# Sem compilador no estágio final: as dependências (mcp, httpx, starlette,
# uvicorn) são wheels puras, então o venv é montado no builder e copiado.
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /src
RUN python -m venv /opt/glpi-mcp/venv
ENV PATH="/opt/glpi-mcp/venv/bin:$PATH"

# As dependências mudam bem menos que o código: instalar a partir do
# pyproject sozinho preserva a camada de cache entre builds.
COPY pyproject.toml README.md ./
RUN mkdir -p glpi_mcp && touch glpi_mcp/__init__.py && pip install .

COPY glpi_mcp ./glpi_mcp
RUN pip install --no-deps .


FROM python:3.12-slim AS production

# Usuário sem privilégio e sem shell: o container só precisa abrir socket.
RUN useradd --system --uid 10001 --create-home --home-dir /home/glpi \
        --shell /usr/sbin/nologin glpi

COPY --from=builder /opt/glpi-mcp/venv /opt/glpi-mcp/venv
ENV PATH="/opt/glpi-mcp/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8080 \
    GLPI_MCP_READ_ONLY=true

USER glpi
EXPOSE 8080

# Sonda leve: /health não toca no GLPI. Prontidão real fica em /ready, que é
# o que o Kubernetes usa — no compose um /ready falhando reiniciaria o
# container em looping toda vez que o GLPI ficasse indisponível.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4).status==200 else 1)"

ENTRYPOINT ["python", "-m", "glpi_mcp"]
