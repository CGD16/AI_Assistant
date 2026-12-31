"""Looks at the state of the computer and runs shell commands that the user has approved."""

import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.commands import hosts_in
from cgd.policy.files import FileScope, display, is_secret_name, outermost, resolve
from cgd.tools.arguments import Arguments
from cgd.tools.sandbox import LIMITS, run_limited

COMMAND_SECONDS = 120


class SystemStatus(Arguments):
    """Show the state of this computer: disk space, memory, processor, graphics card, battery,
    uptime and the running programs that use the most memory."""


class RunCommand(Arguments):
    """Run a shell command (Bash) on the user's real folders, with internet access.

    Only for what no other tool can do, such as converting files or testing a connection. It has
    no administrator rights, cannot install software and does not reach other programs.
    """

    command: Annotated[str, Field(min_length=1, max_length=10_000)]
    hosts: Annotated[list[str], Field(max_length=10)] = Field(
        default_factory=list[str],
        description="In an opened project: internet hosts it needs, such as pypi.org. "
        "Without them, it runs offline.",
    )


class SystemTools:
    def __init__(self, scope: FileScope):
        self._scope = scope

    def prepare(self, call: ToolCall, arguments: SystemStatus | RunCommand) -> Action:
        if isinstance(arguments, SystemStatus):
            return Action(call, Risk.READ, "Zustand des Computers prüfen", inspects=True)
        for program in ("bwrap", "systemd-run"):
            if shutil.which(program) is None:
                raise ToolError(f"Befehle brauchen {program}, das hier nicht installiert ist.")
        command = arguments.command
        project = self._scope.project_folder
        if project is None or _leaves(command, project):
            return Action(call, Risk.DESTRUCTIVE, "Befehl ausführen", command, command=command)
        hosts = tuple(dict.fromkeys([*map(_host, arguments.hosts), *hosts_in(command)]))
        reach = f"Internet: {', '.join(hosts)}" if hosts else "ohne Internet"
        title = f"Befehl im Projekt {display(project)} ({reach})"
        return Action(
            call, Risk.DESTRUCTIVE, title, command, command=command, folder=project, hosts=hosts
        )  # fmt: skip

    def opened(self, grant: Grant | None) -> "SystemTools":
        return SystemTools(self._scope.opened(grant))

    def execute(self, action: Action, cancelled: Callable[[], bool]) -> ToolOutput:
        if action.inspects:
            return ToolOutput(_status(), Origin.PRIVATE)
        text = run_limited(
            [*(self._in_project(action) if action.folder else self._isolated()), "bash", "-s"],
            action.command.encode(),
            cancelled,
            seconds=COMMAND_SECONDS,
        )
        return ToolOutput(text, Origin.PRIVATE)

    def _in_project(self, action: Action) -> list[str]:
        """Only the project exists, with its credentials, and the internet only if it was named."""
        folder = action.folder
        assert folder
        command = _limited()
        hidden = [] if action.hosts else ["--unshare-net"]
        command += [*hidden, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        command += _emptied()
        command += ["--bind", str(folder), str(folder)]
        for path in self._closed(folder):
            if path.name == ".git":
                # To look at the history. What Git would execute later must not be changed.
                command += ["--ro-bind", str(path), str(path)]
            else:
                command += _hiding(path)
        return [*command, *_environment(), "--chdir", str(folder), "--"]

    def _closed(self, folder: Path) -> Iterator[Path]:
        for root, folders, files in os.walk(folder):
            closed = {n for n in (*folders, *files) if self._scope.refusal(Path(root, n))}
            for name in closed:
                path = Path(root, name)
                if path.exists() and not path.is_symlink():
                    yield path
            folders[:] = [f for f in folders if f not in closed and f != "node_modules"]

    def _isolated(self) -> list[str]:
        """The system can only be read, and of the home directory only the permitted folders exist.

        Without /run, the command cannot ask other programs to do something for it.
        """
        command = [*_limited(), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        command += _emptied()
        # The outer folders first, so that they do not cover the inner ones.
        for folder in sorted({*self._scope.read_dirs, *self._scope.write_dirs}):
            if folder.is_dir():
                kind = "--bind" if folder in self._scope.write_dirs else "--ro-bind"
                command += [kind, str(folder), str(folder)]
        for path in self._secrets():
            command += _hiding(path)
        return [*command, *_environment(), "--chdir", str(self._scope.write_dir), "--"]

    def _secrets(self) -> Iterator[Path]:
        for top in outermost(self._scope.read_dirs):
            for root, folders, files in os.walk(top):
                closed: set[str] = set()
                for name in (*folders, *files):
                    # Only the name counts: the user has permitted the folders above.
                    if is_secret_name(name) or (
                        name.startswith(".") and self._scope.is_hidden(Path(root, name))
                    ):
                        closed.add(name)
                        path = Path(root, name)
                        if path.exists() and not path.is_symlink():
                            yield path
                folders[:] = [f for f in folders if f not in closed]
            if self._scope.private_dir.is_relative_to(top) and self._scope.private_dir.exists():
                yield self._scope.private_dir


def _limited() -> list[str]:
    command = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    command += [part for limit in LIMITS for part in ("-p", limit)]
    return command + [
        "--", "bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
        "--disable-userns", "--die-with-parent", "--new-session", "--clearenv",
    ]  # fmt: skip


def _emptied() -> list[str]:
    home = str(Path.home())
    command: list[str] = []
    for place in dict.fromkeys(
        ("/run", "/tmp", "/var/tmp", "/mnt", "/media", "/home", "/root", home)
    ):
        if Path(place).is_dir() and not Path(place).is_symlink():
            command += ["--tmpfs", place]
    names = "/run/systemd/resolve"
    return [*command, "--ro-bind-try", names, names]


def _hiding(path: Path) -> list[str]:
    return ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]


def _environment() -> list[str]:
    values = {"PATH": "/usr/bin:/usr/sbin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}
    return [part for name, value in values.items() for part in ("--setenv", name, value)]


def _host(text: str) -> str:
    """Also from an address, and without a port."""
    return text.strip().lower().rpartition("://")[2].partition("/")[0].partition(":")[0]


def _leaves(command: str, project: Path) -> bool:
    """Whether a command names something of the user outside the project. It then runs like
    without the grant, and asks."""
    home = Path.home()
    text = command.replace("${HOME}", "~").replace("$HOME", "~")
    for found in re.findall(r"(?<![\w.])(?:~|/home/)[^\s;|&<>'\"()]*", text):
        path = resolve(Path(found.replace("~", str(home), 1)))
        if not path.is_relative_to(project):
            return True
    return False


def _status() -> str:
    lines = [f"System: {_release()}, Linux {os.uname().release}"]
    uptime = int(float(Path("/proc/uptime").read_text().split()[0]))
    lines.append(f"Eingeschaltet seit: {uptime // 86400} Tagen, {uptime % 86400 // 3600} Stunden")
    load = os.getloadavg()[0]
    lines.append(
        f"Prozessor: {os.cpu_count()} Kerne, Auslastung zuletzt {_busy():.0%} (Last {load:.1f})"
    )
    pairs = (line.split() for line in Path("/proc/meminfo").read_text().splitlines())
    memory = {name.rstrip(":"): int(value) * 1024 for name, value, *_ in pairs}
    total, free = memory["MemTotal"], memory["MemAvailable"]
    lines.append(f"Arbeitsspeicher: {_gb(total - free)} von {_gb(total)} belegt")
    seen: set[int] = set()
    for name, place in (("System", Path("/")), ("Persönliche Daten", Path.home())):
        if (device := place.stat().st_dev) in seen:
            continue
        seen.add(device)
        disk = shutil.disk_usage(place)
        lines.append(f"Speicherplatz {name}: {_gb(disk.free)} von {_gb(disk.total)} frei")
    for battery in sorted(Path("/sys/class/power_supply").glob("BAT*")):
        level, state = ((battery / name).read_text().strip() for name in ("capacity", "status"))
        lines.append(f"Akku: {level} % ({state})")
    query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    if gpu := _output("nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader"):
        lines.append(f"Grafikkarte (Name, Auslastung, Speicher belegt, gesamt, °C): {gpu}")
    lines.append("Größte Programme (Arbeitsspeicher):")
    lines += [f"- {name}: {_gb(size)}" for name, size in _largest()]
    return "\n".join(lines)


def _release() -> str:
    pairs = (line.partition("=") for line in Path("/etc/os-release").read_text().splitlines())
    return next((value.strip('"') for key, _, value in pairs if key == "PRETTY_NAME"), "Linux")


def _busy() -> float:
    def ticks() -> tuple[int, int]:
        values = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
        return sum(values[:8]), values[3] + values[4]

    total, idle = ticks()
    time.sleep(0.3)
    later, later_idle = ticks()
    return 1 - (later_idle - idle) / max(1, later - total)


def _largest() -> list[tuple[str, int]]:
    sizes: dict[str, int] = {}
    for line in _output("ps", "-eo", "rss=,comm=").splitlines():
        size, _, name = line.strip().partition(" ")
        sizes[name.strip()] = sizes.get(name.strip(), 0) + int(size) * 1024
    return sorted(sizes.items(), key=lambda pair: -pair[1])[:8]


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if done.returncode else done.stdout.strip()


def _gb(size: float) -> str:
    return f"{size / 1e9:.1f} GB"
