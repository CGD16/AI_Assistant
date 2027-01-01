from pathlib import Path

import pytest

from cgd import config
from cgd.tools import control
from cgd.tools import shortcuts as own
from cgd.tools.window_keys import USUAL, Shortcut


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests neither depend on the shortcuts of this computer nor speak to its programs."""

    def usual(name: Shortcut, known: tuple[str, ...]) -> str:
        return USUAL[name]

    def unmeasured(name: str = "") -> dict[str, str]:
        return {}

    real = control._output  # pyright: ignore

    def output(*command: str) -> str:
        return "" if command[0] == "busctl" else real(*command)

    monkeypatch.setattr(control, "shortcut_for", usual)
    bound = {"super+s": own.Shortcut("toggle-quick-settings")}
    monkeypatch.setattr(control, "shortcuts", lambda: bound)
    monkeypatch.setattr(control, "measured", unmeasured)
    monkeypatch.setattr(control, "_output", output)  # pyright: ignore


@pytest.fixture(autouse=True)
def no_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "USER_CONFIG", tmp_path / "missing.toml")
    monkeypatch.setenv("CGD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CGD_READ_DIRS", "[]")
    monkeypatch.setenv("CGD_WRITE_DIRS", "[]")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("CGD_WRITE_DIR", str(tmp_path / "workspace"))
