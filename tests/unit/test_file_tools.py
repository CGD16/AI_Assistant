import json
import os
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Exposure, ToolCall
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.storage.store import SqliteStore
from cgd.tools import files
from cgd.tools.desktop import DesktopTools
from cgd.tools.files import MAX_READ_CHARS, FileTools
from cgd.tools.memory import MemoryTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.sandbox import Sandbox
from cgd.tools.web import WebTools


class Bench:
    def __init__(self, root: Path):
        self.docs, self.work = root / "docs", root / "work"
        self.docs.mkdir()
        self.work.mkdir()
        self.outside = root / "outside"
        self.outside.mkdir()
        scope = FileScope([self.docs], self.work, root / "data")
        self.tools = ToolRegistry(
            FileTools(scope, root / "data" / "undo"),
            WebTools("http://127.0.0.1:1"),
            Sandbox(scope, root / "data" / "runs"),
            DesktopTools(scope),
            MemoryTools(SqliteStore(root / "data")),
        )
        self.policy = AssistantPolicy(scope)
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
    assert lines[2:] == ["(2 geschützte Einträge ausgeblendet)"]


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
    assert contents == "a/Rechnung.txt:2: Betrag: 5 Euro"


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
     ("read_file", {"path": "\0"}), ("search_files", {"path": "a", "query": "ab"})],
)  # fmt: skip
def test_invalid_calls_are_explained(bench: Bench, name: str, arguments: dict[str, Any]):
    with pytest.raises(ToolError):
        bench.prepare(name, **arguments)
