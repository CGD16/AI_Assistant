"""Looks at the state of the computer and runs shell commands that the user has approved."""

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.files import FileScope, is_secret, outermost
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
        return Action(call, Risk.DESTRUCTIVE, "Befehl ausführen", command, command=command)

    def execute(self, action: Action, cancelled: Callable[[], bool]) -> ToolOutput:
        if action.inspects:
            return ToolOutput(_status(), Origin.PRIVATE)
        text = run_limited(
            [*self._isolated(), "bash", "-s"],
            action.command.encode(),
            cancelled,
            seconds=COMMAND_SECONDS,
        )
        return ToolOutput(text, Origin.PRIVATE)

    def _isolated(self) -> list[str]:
        """The system can only be read, and of the home directory only the permitted folders exist.

        Without /run, the command cannot ask other programs to do something for it.
        """
        home = str(Path.home())
        command = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
        command += [part for limit in LIMITS for part in ("-p", limit)]
        command += [
            "--", "bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--disable-userns", "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
        ]  # fmt: skip
        hidden = ("/run", "/tmp", "/var/tmp", "/mnt", "/media", "/home", "/root", home)
        for place in dict.fromkeys(hidden):
            if Path(place).is_dir() and not Path(place).is_symlink():
                command += ["--tmpfs", place]
        names = "/run/systemd/resolve"
        command += ["--ro-bind-try", names, names]
        # The outer folders first, so that they do not cover the inner ones.
        for folder in sorted({*self._scope.read_dirs, *self._scope.write_dirs}):
            if folder.is_dir():
                kind = "--bind" if folder in self._scope.write_dirs else "--ro-bind"
                command += [kind, str(folder), str(folder)]
        for path in self._secrets():
            command += (
                ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]
            )
        environment = {"PATH": "/usr/bin:/usr/sbin", "HOME": home, "LANG": "C.UTF-8"}
        for name, value in environment.items():
            command += ["--setenv", name, value]
        return [*command, "--chdir", str(self._scope.write_dir), "--"]

    def _secrets(self) -> Iterator[Path]:
        for top in outermost(self._scope.read_dirs):
            for root, folders, files in os.walk(top):
                closed: set[str] = set()
                for name in (*folders, *files):
                    # Only the name counts: the user has permitted the folders above.
                    if _is_secret(name) or (
                        name.startswith(".") and self._scope.is_hidden(Path(root, name))
                    ):
                        closed.add(name)
                        path = Path(root, name)
                        if path.exists() and not path.is_symlink():
                            yield path
                folders[:] = [f for f in folders if f not in closed]
            if self._scope.private_dir.is_relative_to(top) and self._scope.private_dir.exists():
                yield self._scope.private_dir


@lru_cache(maxsize=100_000)
def _is_secret(name: str) -> bool:
    return is_secret(Path(name))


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
