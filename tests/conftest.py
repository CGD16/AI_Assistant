from pathlib import Path

import pytest

from cgd import config


@pytest.fixture(autouse=True)
def no_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "USER_CONFIG", tmp_path / "missing.toml")
    monkeypatch.setenv("CGD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CGD_READ_DIRS", "[]")
    monkeypatch.setenv("CGD_WRITE_DIRS", "[]")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("CGD_WRITE_DIR", str(tmp_path / "workspace"))
