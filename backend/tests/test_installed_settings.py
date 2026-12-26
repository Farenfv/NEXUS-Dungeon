import pytest

from app import generation
from app import defaults
from tests.test_story import new_adv


def test_new_adventures_use_installed_context_without_changing_saved_windows(client, monkeypatch):
    first = new_adv(client)
    monkeypatch.setenv('NEXUS_INSTALLED_CONTEXT', '4096')
    second = new_adv(client)
    assert client.get(f'/api/adventures/{first}').json()['context_tokens'] == 122880
    assert client.get(f'/api/adventures/{second}').json()['context_tokens'] == 4096


@pytest.mark.parametrize('value', ['-1', '0', 'x', '262145'])
def test_invalid_installed_context_uses_normal_default(monkeypatch, value):
    monkeypatch.setenv('NEXUS_INSTALLED_CONTEXT', value)
    assert defaults.context_window() == 122880


def test_packaged_ollama_override_accepts_only_numeric_loopback_port(monkeypatch):
    monkeypatch.setenv('NEXUS_OLLAMA_URL', 'http://127.0.0.1:49001')
    assert generation.ollama_url() == 'http://127.0.0.1:49001'
    monkeypatch.setenv('NEXUS_OLLAMA_URL', 'https://example.com')
    assert generation.ollama_url() == 'http://127.0.0.1:11434'
