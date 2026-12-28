from pathlib import Path

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import ToolCall
from cgd.policy.files import FileScope
from cgd.tools import desktop
from cgd.tools.desktop import DesktopTools, OpenApp, OpenFile

CALL = ToolCall("x", {})


@pytest.fixture
def started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)

    def add(file: str, name: str, more: str = "") -> None:
        entry = f"[Desktop Entry]\nType=Application\nExec=x\n{name}\n{more}\n"
        entry += "[Desktop Action a]\nName=Falsch"
        (apps / file).write_text(entry)

    add("org.gnome.Calculator.desktop", "Name=Calculator\nName[de]=Taschenrechner")
    add("firefox.desktop", "Name=Firefox")
    add("nightly.desktop", "Name=Firefox Nightly")
    add("code.desktop", "Name=Code")
    add("codium.desktop", "Name=Codium")
    add("hidden.desktop", "Name=Versteckt", "NoDisplay=true")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(desktop, "_gio", lambda *arguments: calls.append(arguments))  # pyright: ignore
    return calls


@pytest.fixture
def tools(tmp_path: Path) -> DesktopTools:
    (tmp_path / "work").mkdir()
    return DesktopTools(FileScope([], tmp_path / "work", tmp_path / "data"))


@pytest.mark.parametrize("name", ["taschenrechner", "Calculator", " calc ", "TASCHEN"])
def test_finds_an_application_by_its_names(
    tools: DesktopTools, started: list[tuple[str, ...]], name: str
):
    arguments = OpenApp(name=name)
    action = tools.prepare(CALL, arguments)
    assert action.title == "Programm starten: Taschenrechner" and not started
    assert "gestartet" in tools.execute(action, arguments)
    assert started[0][0] == "launch" and started[0][1].endswith("Calculator.desktop")


def test_exact_names_win_and_other_problems_are_explained(
    tools: DesktopTools, started: list[tuple[str, ...]]
):
    assert tools.prepare(CALL, OpenApp(name="Firefox")).title.endswith(": Firefox")
    with pytest.raises(ToolError, match="nicht eindeutig: Code, Codium"):
        tools.prepare(CALL, OpenApp(name="cod"))
    for name in ("Versteckt", "Falsch", "rm -rf ~"):
        with pytest.raises(ToolError, match="nicht installiert.*Taschenrechner"):
            tools.prepare(CALL, OpenApp(name=name))


def test_opens_documents_but_nothing_that_could_run(
    tools: DesktopTools, started: list[tuple[str, ...]], tmp_path: Path
):
    work = tmp_path / "work"
    (work / "a.pdf").touch()
    arguments = OpenFile(path="a.pdf")
    tools.execute(tools.prepare(CALL, arguments), arguments)
    assert started == [("open", str(work.resolve() / "a.pdf"))]
    (work / "programm").touch(mode=0o755)
    for name in ("x.desktop", "x.sh", "x.HTML", "programm"):
        (work / name).touch()
        with pytest.raises(ToolError, match="Code ausführen"):
            tools.prepare(CALL, OpenFile(path=name))
    with pytest.raises(ToolError, match="gibt es nicht"):
        tools.prepare(CALL, OpenFile(path="fehlt.pdf"))
