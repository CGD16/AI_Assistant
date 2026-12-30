from pathlib import Path

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import ToolCall
from cgd.policy.files import FileScope
from cgd.tools import control, desktop
from cgd.tools.desktop import DesktopTools, OpenApp, OpenFile, OpenUrl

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
    add("firefox.desktop", "Name=Firefox", "Categories=Network;WebBrowser;")
    add("nightly.desktop", "Name=Firefox Nightly")
    add("code.desktop", "Name=Code", "Categories=TextEditor;IDE;")
    add("codium.desktop", "Name=Codium")
    add("com.brave.Browser.desktop", "Name=Brave", "Categories=WebBrowser;")
    add("own.desktop", "Name=Nightly", "NoDisplay=true")
    add("hidden.desktop", "Name=Versteckt", "NoDisplay=true")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(desktop, "_default_browser", lambda: "firefox")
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
    for name in ("x.desktop", "x.AppImage", "programm"):
        (work / name).touch()
        with pytest.raises(ToolError, match="Code ausführen"):
            tools.prepare(CALL, OpenFile(path=name))
    with pytest.raises(ToolError, match="gibt es nicht"):
        tools.prepare(CALL, OpenFile(path="fehlt.pdf"))


def test_the_suitable_application_is_chosen(
    tools: DesktopTools,
    started: list[tuple[str, ...]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    work = (tmp_path / "work").resolve()
    (work / "a.sh").touch(mode=0o755)
    (work / "a.html").touch()
    (work / "a.md").touch()

    def opened(path: str, app: str = "") -> tuple[str, str, bool]:
        arguments = OpenFile(path=path, app=app)
        action = tools.prepare(CALL, arguments)
        tools.execute(action, arguments)
        command, target, *_ = started[-1]
        return command, Path(target).name, action.is_active

    assert opened("a.sh") == ("launch", "code.desktop", False)
    assert opened("a.html") == ("launch", "firefox.desktop", True)
    assert opened("a.html", "Code") == ("launch", "code.desktop", False)
    assert opened("a.md") == ("open", "a.md", False)
    assert opened("a.md", "Firefox") == ("launch", "firefox.desktop", False)
    with pytest.raises(ToolError, match="ausführen statt anzeigen"):
        opened("a.sh", "Taschenrechner")
    assert tools.prepare(CALL, OpenApp(name="Browser")).title.endswith(": Firefox")
    assert tools.prepare(CALL, OpenApp(name="Editor")).title.endswith(": Code")
    monkeypatch.setattr(desktop, "_default_browser", lambda: "own")
    assert tools.prepare(CALL, OpenApp(name="Browser")).title.endswith(": Nightly")
    page = OpenUrl(url="heise.de")
    tools.execute(tools.prepare(CALL, page), page)
    assert started[-1] == ("open", "https://heise.de")


def test_a_browser_that_added_a_hidden_entry_is_the_one_in_the_menu(
    tmp_path: Path, started: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch
):
    folder = tmp_path / "lib" / "nightly"
    folder.mkdir(parents=True)
    for name in ("nightly", "nightly-bin"):
        (folder / name).write_text("#!/bin/sh")
        (folder / name).chmod(0o755)
    apps = tmp_path / "share" / "applications"
    entry = "[Desktop Entry]\nType=Application\nName={}\nExec={}\nCategories=WebBrowser;\n{}"
    visible = entry.format("Firefox Nightly", folder / "nightly", "")
    (apps / "nightly.desktop").write_text(visible)
    hidden = entry.format("Nightly", folder / "nightly-bin", "NoDisplay=true")
    (apps / "userapp-Nightly-1.desktop").write_text(hidden)
    monkeypatch.setattr(desktop, "_default_browser", lambda: "userapp-Nightly-1")
    browser = desktop.usual_browser()
    assert browser and browser.name == "Firefox Nightly"
    monkeypatch.setattr(control, "_units", list[str])
    monkeypatch.setattr(control, "_processes", set[str])
    assert not control.is_running(browser)
    monkeypatch.setattr(control, "_program_folders", lambda: {folder})
    assert control.is_running(browser), "whatever name it was started under"
