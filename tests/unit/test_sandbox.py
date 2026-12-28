import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Origin, ToolCall, ToolOutput
from cgd.policy.files import FileScope
from cgd.tools import sandbox
from cgd.tools.files import FileTools
from cgd.tools.sandbox import RunCode, Sandbox

pytestmark = pytest.mark.skipif(
    subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True).returncode != 0
    or not shutil.which("bwrap"),
    reason="needs bubblewrap and a systemd user session",
)


class Bench:
    def __init__(self, root: Path):
        self.root = root
        self.work = root / "work"
        self.work.mkdir()
        scope = FileScope([], self.work, root / "data")
        self.files = FileTools(scope, root / "data" / "undo")
        self.sandbox = Sandbox(scope, root / "data" / "runs")
        self.undo = ""
        self.stop = threading.Event()

    def run(self, code: str, language: str = "python") -> ToolOutput:
        arguments = RunCode.model_validate({"language": language, "code": code})
        action = self.sandbox.prepare(ToolCall("run_code", {}), arguments)
        return self.sandbox.execute(
            action, arguments, lambda data: setattr(self, "undo", data), self.stop.is_set
        )


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path.resolve())


def test_reads_the_working_directory_and_keeps_new_files(bench: Bench):
    (bench.work / "zahlen.csv").write_text("1\n2\n3\n")
    output = bench.run(
        "n=sum(map(int,open('zahlen.csv')))\nopen('summe.txt','w').write(str(n));print(n)"
    )
    assert output.text.startswith("6") and "summe.txt" in output.text
    assert output.origin is Origin.PRIVATE
    assert (bench.work / "ergebnis-1" / "summe.txt").read_text() == "6"
    assert not list((bench.root / "data" / "runs").iterdir())
    bench.files.undo(bench.undo)
    assert [p.name for p in bench.work.iterdir()] == ["zahlen.csv"]


def test_without_new_files_nothing_remains(bench: Bench):
    output = bench.run("echo hallo; echo fehler >&2; exit 3", "bash")
    assert output.text == "hallo\nfehler\nMit Fehler beendet (Code 3)."
    assert output.origin is Origin.NONE
    assert (list(bench.work.iterdir()), bench.undo) == ([], "")


def test_originals_stay_unchanged_under_every_name(bench: Bench):
    (bench.work / "a").write_text("alt")
    (bench.work / "unter").mkdir()
    (bench.work / "unter" / "b").write_text("alt")
    code = f"cat a {bench.work}/unter/b; echo neu > unter/b; rm a; echo x >> {bench.work}/c"
    assert bench.run(code, "bash").text.startswith("altalt")
    assert (bench.work / "a").read_text() == (bench.work / "unter" / "b").read_text() == "alt"
    result = bench.work / "ergebnis-1"
    assert sorted(str(p.relative_to(result)) for p in result.rglob("*")) == [
        "c",
        "unter",
        "unter/b",
    ]


def test_undo_keeps_later_changes(bench: Bench):
    bench.run("open('a','w').write('1')")
    (bench.work / "ergebnis-1" / "a").write_text("vom Nutzer")
    with pytest.raises(ToolError, match="geändert"):
        bench.files.undo(bench.undo)


def test_the_rest_of_the_computer_is_out_of_reach(bench: Bench):
    (bench.root / "privat.txt").write_text("streng-geheim")
    (bench.work / ".env").write_text("streng-geheim")
    (bench.work / ".ssh").mkdir()
    (bench.work / ".ssh" / "id").write_text("streng-geheim")
    (bench.work / "link").symlink_to(bench.root / "privat.txt")
    (bench.work / "a.txt").write_text("unverändert")
    code = f"""
    cat {bench.root}/privat.txt /work/link /work/.env /work/.ssh/id
    ls {Path.home()} /run /sys /var /etc/passwd
    echo x > /usr/x
    python3 -c "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
    python3 -c "import socket; socket.create_connection(('127.0.0.1', 8765), 3)"
    unshare -Ur true; env; ls /proc | grep -c '^[0-9]'
    ln -s {bench.root}/privat.txt fund; mkfifo rohr
    """
    text = bench.run(code, "bash").text
    assert "geheim" not in text and "WAYLAND" not in text and "DBUS" not in text
    assert text.count("Network is unreachable") == 1 and "Connection refused" in text
    assert "unshare failed" in text
    assert (bench.work / "a.txt").read_text() == "unverändert"
    assert not (bench.work / "ergebnis-1").exists()  # link and pipe were removed


@pytest.mark.parametrize(
    "code", ["while True: pass", "import os\nwhile True:\n  try: os.fork()\n  except OSError: pass"]
)
def test_time_limit_ends_everything(bench: Bench, monkeypatch: pytest.MonkeyPatch, code: str):
    monkeypatch.setattr(sandbox, "RUN_SECONDS", 1)
    start = time.monotonic()
    assert "Sekunden gestoppt" in bench.run(code).text
    assert time.monotonic() - start < 8
    time.sleep(0.3)
    assert (
        str(bench.work)
        not in subprocess.run(["ps", "-eo", "args"], capture_output=True).stdout.decode()
    )


def test_can_be_cancelled(bench: Bench):
    threading.Timer(0.5, bench.stop.set).start()
    start = time.monotonic()
    assert "Abgebrochen" in bench.run("import time; print('los', flush=True); time.sleep(50)").text
    assert time.monotonic() - start < 5


@pytest.mark.memory
def test_memory_is_limited(bench: Bench, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "LIMITS", ("MemoryMax=100M", "MemorySwapMax=0"))
    text = bench.run("x = bytearray(500_000_000); print('zu viel')").text
    assert "Arbeitsspeicher" in text and "zu viel\n" not in text


def test_disk_and_output_are_limited(bench: Bench, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "MAX_DISK_BYTES", 1_000_000)
    text = bench.run("print('A' + 'x' * 1_000_000 + 'E')").text
    assert text.startswith("A") and text.endswith("E") and "ausgelassen" in text
    assert len(text) < 9000
    code = (
        "import time\nf = open('x', 'wb', 0)\nwhile True: f.write(b'x' * 100_000); time.sleep(0.01)"
    )
    text = bench.run(code).text
    assert "zu viele Daten" in text and "verworfen" in text
    assert not list(bench.work.glob("ergebnis-*"))
