import json

import pytest

from swoopr import settings


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("SWOOPR_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_defaults_and_roundtrip(cfg):
    assert settings.load()["voice"]["language"] == "en"
    settings.set_value("voice.language", "de")
    settings.set_value("provider.base_url", "https://openrouter.ai/api/v1")
    settings.set_value("provider.models.planner", "some/model")
    assert settings.get("voice.language") == "de"
    assert settings.get("provider.models.planner") == "some/model"
    assert settings.get("nope.x", "d") == "d"
    assert json.loads((cfg / "settings.json").read_text())["voice"]["language"] == "de"


def test_permissions(cfg):
    settings.set_permission("input", "allowed")
    assert settings.get_permission("input") == "allowed"
    with pytest.raises(settings.SettingsError):
        settings.set_permission("input", "maybe")


def test_no_secrets_written(cfg):
    for key in ("provider.api_key", "token", "provider.models.secret_x"):
        with pytest.raises(settings.SettingsError):
            settings.set_value(key, "sk-abc")
    with pytest.raises(settings.SettingsError):
        settings.save({"provider": {"api_key": "sk-abc"}})
    assert "sk-abc" not in (cfg / "settings.json").read_text() if (
        cfg / "settings.json").exists() else True


def test_corrupt_file_is_tolerated(cfg):
    (cfg / "settings.json").write_text("{nope")
    assert settings.load()["voice"]["engine"] == "local"
    settings.set_value("voice.engine", "cloud")
    assert settings.get("voice.engine") == "cloud"


def test_coercion(cfg):
    settings.set_value("x.flag", "true")
    settings.set_value("x.n", "3")
    assert settings.get("x.flag") is True and settings.get("x.n") == 3
