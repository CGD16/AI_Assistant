"""Runs code written by the model, isolated by bubblewrap and limited by systemd."""

import hashlib
import json
import os
import selectors
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO, Annotated, Literal

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.files import FileScope, display
from cgd.tools.arguments import Arguments

RUN_SECONDS = 60
MAX_OUTPUT_BYTES = 4000  # kept from the beginning and from the end
MAX_DISK_BYTES = 500_000_000
LIMITS = ("MemoryMax=4G", "MemorySwapMax=0", "TasksMax=256", "CPUQuota=800%")
COMMANDS = {"python": ("python3", "-I", "-"), "bash": ("bash", "-s")}
SYSTEM_FILES = ("ld.so.cache", "alternatives", "fonts", "localtime")


class RunCode(Arguments):
    """Run a Python 3 or Bash program in a sandbox without internet and return its output.

    The program starts in the working directory, so its files can be read and written by their
    names. The originals stay unchanged: new and changed files are kept in a new result folder.
    Runs for at most 60 seconds.
    """

    language: Literal["python", "bash"]
    code: Annotated[str, Field(min_length=1, max_length=50_000)]


class Sandbox:
    def __init__(self, scope: FileScope, runs_dir: Path):
        self._scope = scope
        self._runs = runs_dir
        self._work = scope.write_dir

    def prepare(self, call: ToolCall, arguments: RunCode) -> Action:
        for program in ("bwrap", "systemd-run"):
            if shutil.which(program) is None:
                raise ToolError(f"Die Sandbox braucht {program}, das hier nicht installiert ist.")
        numbers = [n for p in self._work.glob("ergebnis-*") if (n := p.name[9:]).isdecimal()]
        folder = self._work / f"ergebnis-{max(map(int, numbers), default=0) + 1}"
        title = f"Programm ausführen ({arguments.language.capitalize()}, ohne Internet)"
        return Action(call, Risk.REVERSIBLE, title, arguments.code, writes=(folder,), creates=True)

    def execute(
        self,
        action: Action,
        arguments: RunCode,
        save_undo: Callable[[str], None],
        cancelled: Callable[[], bool],
    ) -> ToolOutput:
        folder = action.writes[0]
        hidden = list(self._secrets())
        # What the program can see may appear in its output.
        origin = Origin.PRIVATE if any(self._work.iterdir()) else Origin.NONE
        if folder.exists():
            raise ToolError(f"{display(folder)} gibt es schon.")
        self._runs.mkdir(parents=True, exist_ok=True, mode=0o700)
        with TemporaryDirectory(dir=self._runs) as name:
            changes, internal = Path(name, "changes"), Path(name, "internal")
            changes.mkdir()
            internal.mkdir()
            command = self._command(changes, internal, hidden, COMMANDS[arguments.language])
            text = run_limited(command, arguments.code.encode(), cancelled, changes)
            for path in internal.iterdir():
                path.chmod(0o700)  # created by the file system without any permissions
            _keep_files(changes)
            if _size(changes) > MAX_DISK_BYTES:
                text += "\n\nDie geschriebenen Dateien wurden verworfen."
            elif any(changes.iterdir()):
                save_undo(_undo(folder, tree_state(changes)))
                shutil.move(changes, folder)
        if folder.exists():
            names = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
            more = f" und {len(names) - 20} weitere" if len(names) > 20 else ""
            listed = f"{', '.join(names[:20])}{more}"
            text += f"\n\nNeue oder geänderte Dateien, gespeichert in {display(folder)}: {listed}"
        return ToolOutput(text, origin)

    def _secrets(self) -> Iterator[Path]:
        for root, folders, files in self._work.walk():
            for name in (*folders, *files):
                path = root / name
                if not path.is_symlink() and self._scope.refusal(path):
                    yield path
            folders[:] = [f for f in folders if not self._scope.refusal(root / f)]

    def _command(
        self, changes: Path, internal: Path, hidden: list[Path], program: tuple[str, ...]
    ) -> list[str]:
        command = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
        command += [part for limit in LIMITS for part in ("-p", limit)]
        command += [
            "--", "bwrap", "--unshare-user", "--unshare-all", "--disable-userns",
            "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--proc", "/proc", "--dev", "/dev", "--size", "1000000000", "--tmpfs", "/tmp",
            "--overlay-src", str(self._work), "--overlay", str(changes), str(internal), "/work",
            "--symlink", "/work", str(self._work),
        ]  # fmt: skip
        for name in SYSTEM_FILES:
            command += ["--ro-bind-try", f"/etc/{name}", f"/etc/{name}"]
        for path in hidden:
            inside = str(Path("/work") / path.relative_to(self._work))
            command += ["--tmpfs", inside] if path.is_dir() else ["--ro-bind", "/dev/null", inside]
        environment = {"PATH": "/usr/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "MPLBACKEND": "Agg"}
        for name, value in environment.items():
            command += ["--setenv", name, value]
        if self._work.is_relative_to(Path.home()):
            inside = Path("/tmp") / self._work.relative_to(Path.home())
            command += ["--symlink", "/work", str(inside)]
        return [*command, "--chdir", "/work", "--", *program]


def run_limited(
    command: list[str],
    code: bytes,
    cancelled: Callable[[], bool],
    folder: Path | None = None,
    seconds: int = 0,
) -> str:
    """Pass `code` to a program and return its output. `folder` may not become too large."""
    seconds = seconds or RUN_SECONDS
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    assert process.stdin and process.stdout
    output = _Output()
    problem = ""
    deadline = time.monotonic() + seconds
    pending = memoryview(code)
    with process, selectors.DefaultSelector() as ready:
        for stream, event in (
            (process.stdin, selectors.EVENT_WRITE),
            (process.stdout, selectors.EVENT_READ),
        ):
            os.set_blocking(stream.fileno(), False)
            ready.register(stream, event)
        try:
            next_check = 0.0
            while process.stdout in {key.fileobj for key in ready.get_map().values()}:
                for key, _ in ready.select(timeout=0.2):
                    if key.fileobj is process.stdout:
                        if data := os.read(key.fd, 65536):
                            output.add(data)
                        else:
                            ready.unregister(process.stdout)
                        continue
                    try:
                        pending = pending[os.write(key.fd, pending) :]
                    except BrokenPipeError:
                        pending = pending[:0]
                    if not pending:
                        ready.unregister(process.stdin)
                        _close(process.stdin)
                now = time.monotonic()
                if cancelled():
                    problem = "Abgebrochen."
                elif now > deadline:
                    problem = f"Nach {seconds} Sekunden gestoppt."
                elif folder and now > next_check:
                    next_check = now + 0.5
                    if _size(folder) > MAX_DISK_BYTES:
                        problem = "Gestoppt: Das Programm hat zu viele Daten geschrieben."
                if problem:
                    break
        finally:
            process.kill()  # also ends everything inside, see --die-with-parent
            _close(process.stdin)
    # The kernel kills the program, or systemd ends all of it because of that.
    if not problem and process.returncode in (137, 143, -9, -15):
        problem = "Gestoppt: wahrscheinlich zu viel Arbeitsspeicher verbraucht."
    elif not problem and process.returncode:
        problem = f"Mit Fehler beendet (Code {process.returncode})."
    return "\n".join(filter(None, (output.text(), problem))) or "(keine Ausgabe)"


def _close(stream: IO[bytes]) -> None:
    with suppress(BrokenPipeError):
        stream.close()


class _Output:
    """Beginning and end of an output of any length."""

    def __init__(self) -> None:
        self._head = b""
        self._tail = b""
        self._length = 0

    def add(self, data: bytes) -> None:
        self._length += len(data)
        free = MAX_OUTPUT_BYTES - len(self._head)
        self._head += data[:free]
        self._tail = (self._tail + data[free:])[-MAX_OUTPUT_BYTES:]

    def text(self) -> str:
        missing = self._length - len(self._head) - len(self._tail)
        gap = f"\n[… {missing} Bytes ausgelassen …]\n".encode() if missing else b""
        return (self._head + gap + self._tail).decode(errors="replace").strip()


def _size(folder: Path) -> int:
    total = 0
    for root, _, files in folder.walk():
        for name in files:
            try:
                total += (root / name).lstat().st_blocks * 512
            except OSError:
                continue
    return total


def _keep_files(folder: Path) -> None:
    """Remove links, which could lead outside, and markers of files that were deleted."""
    for root, folders, files in folder.walk(top_down=False):
        root.chmod(0o755)
        for name in (*folders, *files):
            path = root / name
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                path.unlink()
        if root != folder and not any(root.iterdir()):
            root.rmdir()


def tree_state(folder: Path) -> str:
    """Changes when a file below the folder is added, removed or modified."""
    entries = [
        (str(p.relative_to(folder)), p.lstat().st_size, p.lstat().st_mtime_ns)
        for p in sorted(folder.rglob("*"))
        if not p.is_dir()
    ]
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def _undo(folder: Path, state: str) -> str:
    return json.dumps({"kind": "folder", "path": str(folder), "state": state})
