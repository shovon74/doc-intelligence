import pytest

from app.core import runtime_config
from app.core.config import settings


@pytest.fixture(autouse=True)
def _cfg_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    runtime_config.clear()
    yield
    runtime_config.clear()


@pytest.mark.unit
def test_ui_config_overrides_env_and_persists(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    assert settings.has_gemini is False
    runtime_config.save("gemini", "gemini-2.5-pro", "AIza-test")
    assert settings.has_gemini and settings.GEMINI_API_KEY == "AIza-test"
    assert settings.GEMINI_MODEL == "gemini-2.5-pro"
    assert settings.LLM_PROVIDER == "gemini" and settings.EMBEDDING_PROVIDER == "gemini"


@pytest.mark.unit
def test_api_key_is_encrypted_on_disk(tmp_path):
    runtime_config.save("openai", "gpt-4o-mini", "sk-very-secret-123")
    raw = (tmp_path / "llm.json").read_text()
    assert "sk-very-secret-123" not in raw and '"enc:v1:' in raw
    assert settings.OPENAI_API_KEY == "sk-very-secret-123"


@pytest.mark.unit
def test_plain_text_file_from_older_version_is_reencrypted(tmp_path):
    import json
    (tmp_path / "llm.json").write_text(json.dumps(
        {"provider": "openai", "keys": {"openai": "sk-old-plain"}, "models": {}}))
    assert settings.OPENAI_API_KEY == "sk-old-plain"
    assert "sk-old-plain" not in (tmp_path / "llm.json").read_text()
    runtime_config.clear()


@pytest.mark.unit
def test_key_from_another_encryption_key_is_dropped(monkeypatch):
    monkeypatch.setenv("CONFIG_ENCRYPTION_KEY", "first-key-" + "a" * 30)
    runtime_config.save("openai", "gpt-4o-mini", "sk-x")
    monkeypatch.setenv("CONFIG_ENCRYPTION_KEY", "second-key-" + "b" * 30)
    runtime_config._cache = None
    assert "openai" not in runtime_config.load()["keys"]


@pytest.mark.unit
def test_switch_provider_keeps_other_key():
    runtime_config.save("gemini", "g", "gk")
    runtime_config.save("openai", "gpt-4o-mini", "ok")
    assert settings.LLM_PROVIDER == "openai" and settings.OPENAI_API_KEY == "ok"
    runtime_config.save("gemini", "g", None)             # keep stored key
    assert settings.GEMINI_API_KEY == "gk"
