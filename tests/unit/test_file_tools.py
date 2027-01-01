import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Exposure, ToolCall
from cgd.llm.fake import FakeEmbedder
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import Plugins
from cgd.storage.store import SqliteStore
from cgd.tools import files
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import DesktopTools
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.files import MAX_READ_CHARS, FileTools, SearchFiles
from cgd.tools.memory import MemoryTools
from cgd.tools.recall import RecallTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.sandbox import Sandbox
from cgd.tools.schedule import ScheduleTools
from cgd.tools.system import RunCommand, SystemTools
from cgd.tools.web import WebTools


class Bench:
    def __init__(self, root: Path):
        self.docs, self.work = root / "docs", root / "work"
        self.docs.mkdir()
        self.work.mkdir()
        self.outside = root / "outside"
        self.outside.mkdir()
        scope = FileScope([self.docs], self.work, root / "data")
        plugins = Plugins(root / "plugins.json")
        self.tools = ToolRegistry(
            FileTools(scope, root / "data" / "undo"),
            WebTools("http://127.0.0.1:1"),
            Sandbox(scope, root / "data" / "runs"),
            DesktopTools(scope),
            MemoryTools(store := SqliteStore(root / "data")),
            SystemTools(scope),
            ControlTools(FakeDesktop(), plugins, ActionLog(root / "log"), 3),
            RecallTools(store, FakeEmbedder(is_installed=False), scope),
            ScheduleTools(store),
        )
        self.policy = AssistantPolicy(scope, plugins)
        self.undo_data = ""

    def prepare(self, name: str, **arguments: Any) -> Action:
        arguments = {k: str(v) if isinstance(v, Path) else v for k, v in arguments.items()}
        return self.tools.prepare(ToolCall(name, arguments))

    def execute(self, action: Action) -> str:
        assert self.policy.decide(action, Exposure()).outcome != "deny"
        return self.tools.execute(
            action, lambda data: setattr(self, "undo_data", data), lambda: False
        ).text

    def run(self, name: str, **arguments: Any) -> str:
        return self.execute(self.prepare(name, **arguments))

    def undo(self) -> str:
        return self.tools.undo(self.undo_data)

    def files(self) -> dict[str, str]:
        return {
            str(p.relative_to(self.work)): p.read_text() if p.is_file() else "/"
            for p in sorted(self.work.rglob("*"))
        }


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path.resolve())


def test_list_hides_secrets_and_links_out_of_scope(bench: Bench):
    (bench.docs / "b.txt").write_text("x")
    (bench.docs / "Ordner").mkdir()
    (bench.docs / ".env").write_text("x")
    (bench.docs / "link").symlink_to(bench.outside)
    lines = bench.run("list_directory", path=bench.docs).splitlines()
    assert lines[0] == "Ordner/" and lines[1].startswith("b.txt")
    assert lines[2] == "(1 geschützte Einträge ausgeblendet)"
    assert lines[3].startswith("(1 verbotene Einträge ausgeblendet")


@pytest.mark.parametrize("limit", [5_000_000, 100])  # above it, files are read line by line
def test_long_files_are_read_completely_in_parts(
    bench: Bench, limit: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(files, "MAX_TEXT_BYTES", limit)
    lines = [f"Zeile {i} " + "x" * 80 for i in range(1, 301)]
    (bench.docs / "lang.txt").write_text("\n".join(lines))
    seen: list[str] = []
    start = 1
    while start:
        head, *part = bench.run(
            "read_file", path=bench.docs / "lang.txt", start_line=start
        ).splitlines()
        seen += part
        start = int(head.split("start_line=")[1].rstrip(".]")) if "start_line" in head else 0
    assert seen == lines
    with pytest.raises(ToolError, match="nur 300 Zeilen"):
        bench.run("read_file", path=bench.docs / "lang.txt", start_line=301)


def test_unusual_files(bench: Bench):
    (bench.docs / "eine-zeile").write_text("y" * 50_000)
    assert len(bench.run("read_file", path=bench.docs / "eine-zeile")) < MAX_READ_CHARS + 200
    (bench.docs / "alt.txt").write_bytes("Grüße".encode("cp1252"))
    assert "Grüße" in bench.run("read_file", path=bench.docs / "alt.txt")
    (bench.docs / "bild").write_bytes(b"\x89PNG\0\0")
    os.mkfifo(bench.docs / "rohr")
    for name in ("bild", "rohr", "fehlt", "."):
        with pytest.raises(ToolError):
            bench.run("read_file", path=bench.docs / name)


def test_search_finds_names_and_contents_but_no_secrets(bench: Bench):
    (bench.docs / "a").mkdir()
    (bench.docs / "a" / "Rechnung.txt").write_text("eins\nBetrag: 5 Euro\n")
    (bench.docs / ".env").write_text("betrag=geheim")
    (bench.docs / "node_modules").mkdir()
    (bench.docs / "node_modules" / "x").write_text("Betrag")
    (bench.docs / "kreis").symlink_to(bench.docs)
    names = bench.run("search_files", path=bench.docs, query="rechnung", search_in="names")
    assert names == "a/Rechnung.txt"
    contents = bench.run("search_files", path=bench.docs, query="BETRAG", search_in="contents")
    found, note = contents.split("\n")
    assert found == "a/Rechnung.txt:2: Betrag: 5 Euro"
    assert "1 verbotene Einträge ausgeblendet" in note


def test_a_keyword_finds_folders_first(bench: Bench):
    names = ["Uni/FAU/Semester 10/AI", "Projekte/05 - Makeup_Removel/data", "Arbeit/Freelancer"]
    for name in (*names, "Projekte/06 - Pendler Assistent", "Einkäufe"):
        (bench.docs / name).mkdir(parents=True)
        (bench.docs / name / "x.y").touch()
    (bench.docs / "Freelancer").mkdir()
    (bench.docs / "Uni/FAU/.env.example").touch()
    (bench.docs / "Uni/fau.txt").write_text("x")
    (bench.docs / "faunistik.md").write_text("x")
    (bench.docs / "makeup-removal.md").write_text("x")

    def find(query: str) -> list[str]:
        return bench.run("search_files", path=bench.docs, query=query).splitlines()

    assert find("FAU") == ["Uni/FAU/", "Uni/fau.txt", "faunistik.md"]
    assert find("fau ai") == ["Uni/FAU/Semester 10/AI/"]
    assert find("makeup removel") == ["Projekte/05 - Makeup_Removel/"]
    assert find("Pendlerassistent") == ["Projekte/06 - Pendler Assistent/"]
    assert find("Freelanzer") == ["Arbeit/Freelancer/", "Freelancer/ (leer)"]
    assert find("einkaeufe") == ["Einkäufe/"]
    (bench.docs / "Uni/.env").touch()
    assert "verbotene" in find("Uni .env")[-1]
    assert find("FAU .env.example") == ["Uni/FAU/.env.example"]
    assert find("Freelancer") == ["Arbeit/Freelancer/", "Freelancer/ (leer)"]
    assert find("gibtesnicht") == ["Keine offenen Treffer."]


def test_a_search_everywhere_gives_whole_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    data = tmp_path / "Daten"
    for name in ("Desktop/FAU", ".config/FAU", "Daten/FAU", "x/.git/FAU"):
        (tmp_path / name).mkdir(parents=True)
    scope = FileScope([tmp_path], tmp_path / "work", data, [tmp_path])
    tools = FileTools(scope, data / "undo")
    arguments = SearchFiles(query="fau")
    action = tools.prepare(ToolCall("search_files", {}), arguments)
    assert tools.execute(action, arguments, lambda _: None).text == "~/Desktop/FAU/ (leer)"


def test_create_and_undo_removes_new_folders(bench: Bench):
    action = bench.prepare("write_file", path="neu/tief/a.txt", content="Hallo")
    assert "Neue Datei" in action.title and action.detail == "Hallo"
    assert bench.files() == {}
    bench.execute(action)
    assert bench.files()["neu/tief/a.txt"] == "Hallo"
    bench.undo()
    assert bench.files() == {}


def test_replace_shows_difference_keeps_mode_and_can_be_undone(bench: Bench):
    path = bench.work / "skript.sh"
    path.write_text("eins\nzwei\n")
    path.chmod(0o750)
    action = bench.prepare("write_file", path=path, content="eins\ndrei\n")
    assert "-zwei" in action.detail and "+drei" in action.detail
    bench.execute(action)
    assert (path.read_text(), path.stat().st_mode & 0o777) == ("eins\ndrei\n", 0o750)
    bench.undo()
    assert (path.read_text(), path.stat().st_mode & 0o777) == ("eins\nzwei\n", 0o750)


def test_copy_and_move_can_be_undone(bench: Bench):
    source = bench.docs / "a.pdf"
    source.write_bytes(b"\0PDF")
    bench.run("copy_file", source=source, target="ablage/a.pdf")
    assert (bench.work / "ablage" / "a.pdf").read_bytes() == source.read_bytes()
    bench.undo()
    assert bench.files() == {} and source.exists()

    (bench.work / "ordner").mkdir()
    (bench.work / "ordner" / "b").write_text("b")
    before = bench.files()
    bench.run("move_path", source="ordner", target="archiv/2026/ordner")
    assert bench.files()["archiv/2026/ordner/b"] == "b"
    bench.undo()
    assert bench.files() == before


def test_nothing_is_overwritten_by_copy_or_move(bench: Bench):
    for name in ("a", "b"):
        (bench.work / name).write_text(name)
    for tool in ("copy_file", "move_path"):
        with pytest.raises(ToolError, match="gibt es schon"):
            bench.run(tool, source="a", target="b")
    assert bench.files() == {"a": "a", "b": "b"}


def test_undo_keeps_later_changes(bench: Bench):
    bench.run("write_file", path="a", content="von CGD")
    (bench.work / "a").write_text("von mir")
    with pytest.raises(ToolError, match="bleibt deshalb so"):
        bench.undo()
    assert bench.files() == {"a": "von mir"}


@pytest.mark.parametrize("change", ["content", "appeared", "link"])
def test_changes_between_approval_and_execution_are_noticed(bench: Bench, change: str):
    path = bench.work / "a"
    if change == "content":
        path.write_text("alt")
    action = bench.prepare("write_file", path="a", content="neu")
    if change == "link":
        path.symlink_to(bench.outside / "ziel")
    else:
        path.write_text("inzwischen anders")
    with pytest.raises(ToolError):
        bench.execute(action)
    assert not (bench.outside / "ziel").exists()


@pytest.mark.parametrize(
    "path", ["../outside/x", "link/x", "/etc/passwd", "~/.bashrc", ".ssh/x", "a/../../outside/x"]
)
def test_escapes_are_refused(bench: Bench, path: str):
    (bench.work / "link").symlink_to(bench.outside)
    (bench.outside / "x").write_text("geheimer Inhalt")
    for action in (
        bench.prepare("write_file", path=path, content="x"),
        bench.prepare("read_file", path=path),
        bench.prepare("copy_file", source=path, target="kopie"),
        bench.prepare("move_path", source=path, target="kopie"),
    ):
        assert bench.policy.decide(action, Exposure()).outcome == "deny"
        assert "geheimer Inhalt" not in action.detail


def test_undo_cannot_leave_the_working_directory(bench: Bench):
    record = {"kind": "moved", "source": "/etc/x", "target": str(bench.work), "inode": 0}
    with pytest.raises(ToolError, match="darf nicht geändert"):
        bench.tools.undo(json.dumps(record))


@pytest.mark.parametrize(
    ("name", "arguments"),
    [("shell", {}), ("read_file", {}), ("read_file", {"path": "a", "x": 1}),
     ("read_file", {"path": "\0"}), ("search_files", {"path": "a", "query": "a"})],
)  # fmt: skip
def test_invalid_calls_are_explained(bench: Bench, name: str, arguments: dict[str, Any]):
    with pytest.raises(ToolError):
        bench.prepare(name, **arguments)


def test_editing_a_passage(bench: Bench):
    (bench.work / "a.py").write_text("x = 1\ny = 1\n")
    action = bench.prepare("edit_file", path="a.py", old_text="x = 1", new_text="x = 2")
    assert action.replaces and "+x = 2" in action.detail
    bench.execute(action)
    assert bench.files()["a.py"] == "x = 2\ny = 1\n"
    bench.undo()
    assert bench.files()["a.py"] == "x = 1\ny = 1\n"
    for old in ("= 1", "fehlt"):
        with pytest.raises(ToolError, match="Die Stelle kommt"):
            bench.prepare("edit_file", path="a.py", old_text=old, new_text="")
    with pytest.raises(ToolError, match="außerhalb"):
        bench.prepare("edit_file", path=bench.docs / "x", old_text="a", new_text="b")


def test_deleting_uses_the_trash_and_can_be_undone(bench: Bench, tmp_path: Path):
    trash = tmp_path / "share" / "Trash"
    for name in ("ordner/ä b.txt", "a.txt"):
        bench.run("write_file", path=name, content=name)
    before = bench.files()
    bench.run("delete_paths", paths=["ordner", "ordner/ä b.txt", "a.txt"])
    assert bench.files() == {} and (trash / "files/ordner/ä b.txt").exists()
    assert "Path=" in (trash / "info/a.txt.trashinfo").read_text()
    bench.undo()
    assert bench.files() == before and not list((trash / "info").iterdir())
    # The same name again does not replace what is already in the trash.
    bench.run("delete_paths", paths=["a.txt"])
    bench.run("write_file", path="a.txt", content="zwei")
    bench.run("delete_paths", paths=["a.txt"])
    assert len(list((trash / "files").iterdir())) == 2
    bench.undo()
    assert bench.files()["a.txt"] == "zwei"
    action = bench.prepare("delete_paths", paths=["a.txt"])
    (bench.work / "a.txt").write_text("geändert")
    with pytest.raises(ToolError, match="nichts gelöscht"):
        bench.execute(action)


def test_new_folders(bench: Bench):
    bench.run("create_folder", path="neu/tief")
    assert (bench.work / "neu/tief").is_dir()
    with pytest.raises(ToolError, match="gibt es schon"):
        bench.prepare("create_folder", path="neu")
    bench.undo()
    assert not (bench.work / "neu/tief").exists()


def test_tables_and_names_that_are_no_text(bench: Bench):
    bench.run(
        "write_file", path="t.xlsx", content="Posten;Preis\nMilch;1,50\n007;3\nSumme;=SUM(B2:B3)"
    )
    text = bench.run("read_file", path="t.xlsx")
    assert "Milch" in text and "1.5" in text and "007" in text
    with pytest.raises(ToolError, match="nicht ändern"):
        bench.prepare("write_file", path="t.xlsx", content="x")
    with pytest.raises(ToolError, match="nicht erstellen"):
        bench.prepare("write_file", path="bild.png", content="x")


@pytest.mark.skipif(shutil.which("soffice") is None, reason="needs LibreOffice")
@pytest.mark.parametrize("suffix", [".docx", ".pdf", ".odt"])
def test_documents(bench: Bench, suffix: str):
    content = "# Grüße\n\n- eins\n\n| A | B |\n|---|---|\n| x | y |\n\n![](file:///etc/hostname)"
    bench.run("write_file", path=f"brief{suffix}", content=content)
    text = bench.run("read_file", path=f"brief{suffix}")
    assert "Grüße" in text and "eins" in text and "#" not in text


def test_system_status(bench: Bench):
    status = bench.run("system_status")
    assert "Arbeitsspeicher" in status and "Speicherplatz" in status


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="needs bubblewrap")
def test_commands_only_reach_permitted_folders(bench: Bench):
    (bench.docs / "a.txt").write_text("lesbar")
    (bench.docs / ".env").write_text("geheim")
    (bench.outside / "b.txt").write_text("fremd")
    script = f"""cat {bench.docs}/a.txt; cat {bench.docs}/.env {bench.outside}/b.txt
        echo neu > c.txt; echo x > {bench.docs}/d.txt; ls -A ~ /run; echo x > /etc/cgd"""
    text = bench.run("run_command", command=script)
    assert "lesbar" in text and "geheim" not in text and "fremd" not in text
    assert bench.files()["c.txt"] == "neu\n"
    assert not (bench.docs / "d.txt").exists() and ".ssh" not in text


def test_commands_do_not_see_the_hidden_entries_of_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    work = tmp_path / "work"
    for folder in (work, tmp_path / ".var", tmp_path / "Bilder"):
        folder.mkdir()
    (tmp_path / ".var/a").write_text("geheim")
    (tmp_path / ".zshrc").write_text("geheim")
    (tmp_path / "Bilder/a.txt").write_text("lesbar")
    tools = SystemTools(FileScope([tmp_path], work, tmp_path / ".data", [tmp_path]))
    script = "cd ~; cat Bilder/a.txt .var/a .zshrc; echo x >> .zshrc; echo neu > Bilder/b.txt"
    action = tools.prepare(ToolCall("run_command", {}), RunCommand(command=script))
    text = tools.execute(action, lambda: False).text
    assert "lesbar" in text and "geheim" not in text
    assert (tmp_path / ".zshrc").read_text() == "geheim"
    assert (tmp_path / "Bilder/b.txt").read_text() == "neu\n"


@pytest.mark.parametrize(
    ("name", "good", "bad"),
    [
        ("a.py", "with open('x') as f:\n    pass\n", "mit f = open('x')\n"),
        ("a.json", '{"a": 1}', "{a: 1}"),
        ("a.toml", "a = 1", "a = "),
        ("a.sh", "if true; then echo; fi", "if true; then echo"),
    ],
)
def test_broken_code_is_not_saved(bench: Bench, name: str, good: str, bad: str):
    with pytest.raises(ToolError, match="Nicht gespeichert"):
        bench.prepare("write_file", path=name, content=bad)
    bench.run("write_file", path=name, content=good)
    with pytest.raises(ToolError, match="Nicht gespeichert"):
        bench.prepare("edit_file", path=name, old_text=good, new_text=bad)
    # Somebody else's broken file can still be changed.
    (bench.work / name).write_text(bad)
    bench.run("write_file", path=name, content=bad + bad)


def test_missing_modules_are_mentioned(bench: Bench):
    (bench.work / "helfer.py").touch()
    code = "import os, helfer\nimport gibtesnicht.x\nfrom json import dumps\n"
    assert "Python fehlt: gibtesnicht." in bench.run("write_file", path="a.py", content=code)
