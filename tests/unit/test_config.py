from pathlib import Path

import pytest

from cgd import config
from cgd.config import Settings
from cgd.domain.models import Profile


def test_environment_overrides_file_overrides_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    file = tmp_path / "config.toml"
    file.write_text('model = "file"\nassistant_name = "Friday"\n[profiles.chat]\ntemperature = 0.1')
    monkeypatch.setattr(config, "USER_CONFIG", file)
    monkeypatch.setenv("CGD_MODEL", "env")
    settings = Settings()
    assert (settings.model, settings.assistant_name) == ("env", "Friday")
    assert settings.profile(Profile.CHAT).temperature == 0.1
    assert settings.profile(Profile.REASON).max_thinking_tokens > 0
