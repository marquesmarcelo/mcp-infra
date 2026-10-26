"""Configuração — o que decide postura e dialeto antes de qualquer request."""
from __future__ import annotations

import os

import pytest

from glpi_mcp import config
from glpi_mcp.errors import ConfigError


@pytest.fixture(autouse=True)
def limpa_ambiente(monkeypatch):
    # Cada teste monta o ambiente que quer; sobra do shell (ou de outro teste)
    # mudaria o flavor deduzido sem ninguém notar.
    for key in list(os.environ):
        if key.startswith("GLPI") or key in ("MCP_HOST", "MCP_PORT", "LOG_LEVEL"):
            monkeypatch.delenv(key, raising=False)


def test_read_only_e_o_padrao(monkeypatch):
    """A postura segura tem de valer sem ninguém configurar nada."""
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")

    settings = config.load()

    assert settings.read_only is True
    assert settings.allow_delete is False


def test_auto_escolhe_legada_por_app_token(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")

    assert config.load().flavor == config.LEGACY


def test_auto_escolhe_v2_por_credencial_oauth(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_SECRET", "csec")

    assert config.load().flavor == config.HL


def test_auto_com_as_duas_credenciais_exige_escolha(monkeypatch):
    """Adivinhar aqui daria um servidor que fala com a API errada em silêncio."""
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_SECRET", "csec")

    with pytest.raises(ConfigError) as err:
        config.load()
    assert "GLPI_API_FLAVOR" in str(err.value)


@pytest.mark.parametrize("valor,esperado", [
    ("10", config.LEGACY), ("v1", config.LEGACY), ("legacy", config.LEGACY),
    ("11", config.HL), ("v2", config.HL), ("hl", config.HL),
])
def test_flavor_explicito_aceita_apelidos(monkeypatch, valor, esperado):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_API_FLAVOR", valor)
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GLPI_OAUTH_CLIENT_SECRET", "csec")

    assert config.load().flavor == esperado


def test_legada_sem_credencial_de_sessao_falha_no_boot(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_API_FLAVOR", "10")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")

    with pytest.raises(ConfigError) as err:
        config.load()
    assert "GLPI_USER_TOKEN" in str(err.value)


def test_url_sem_esquema_e_recusada(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")

    with pytest.raises(ConfigError):
        config.load()


def test_verify_ssl_aceita_caminho_de_ca_bundle(monkeypatch):
    """CA interna é o caso da DPU; apontar o bundle é melhor que desligar TLS."""
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")
    monkeypatch.setenv("GLPI_VERIFY_SSL", "/etc/ssl/certs/dpu-ca.pem")

    assert config.load().verify_ssl == "/etc/ssl/certs/dpu-ca.pem"


def test_limite_padrao_nao_ultrapassa_o_teto(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")
    monkeypatch.setenv("GLPI_MAX_LIMIT", "10")
    monkeypatch.setenv("GLPI_DEFAULT_LIMIT", "500")

    settings = config.load()

    assert settings.default_limit == 10
    assert settings.max_limit == 10


def test_segredo_nao_aparece_no_resumo_de_boot(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP-SECRETO")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER-SECRETO")

    resumo = str(config.load().redacted())

    assert "SECRETO" not in resumo


def test_avisa_quando_falta_o_app_token_na_api_legada(monkeypatch):
    """A instância do GLPI da DPU exige App-Token e responde
    ERROR_APP_TOKEN_PARAMETERS_MISSING a TODAS as chamadas sem ele. Sem este
    aviso, a falha só apareceria na primeira tool chamada pelo agente."""
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_API_FLAVOR", "10")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")

    settings = config.load()

    assert settings.warnings, "deveria avisar sobre o App-Token ausente"
    assert "GLPI_APP_TOKEN" in settings.warnings[0]


def test_sem_aviso_quando_o_app_token_existe(monkeypatch):
    monkeypatch.setenv("GLPI_URL", "https://glpi.test")
    monkeypatch.setenv("GLPI_APP_TOKEN", "APP")
    monkeypatch.setenv("GLPI_USER_TOKEN", "USER")

    assert config.load().warnings == ()
