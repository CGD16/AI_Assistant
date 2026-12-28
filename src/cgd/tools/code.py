"""Checks source code before it is saved. Nothing of it is executed."""

import ast
import json
import shutil
import subprocess
import sys
import tomllib

# Prints the names it is given for which there is no module, without importing them.
FIND = "import sys, importlib.util as u; print(*(n for n in sys.argv[1:] if not u.find_spec(n)))"


def problem(text: str, suffix: str) -> str | None:
    """Why the text is no valid file of this kind; None if it is, or if that is unknown."""
    try:
        match suffix:
            case ".py":
                ast.parse(text)
            case ".json":
                json.loads(text)
            case ".toml":
                tomllib.loads(text)
            case ".sh" | ".bash":
                return _shell_problem(text)
            case _:
                pass
    except SyntaxError as e:
        return f"Zeile {e.lineno}: {e.msg}: {(e.text or '').strip()[:200]}"
    except (ValueError, RecursionError) as e:
        return str(e)
    return None


def missing_modules(text: str, folder_modules: set[str]) -> list[str]:
    """What a Python program imports, but the Python of the user does not have."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names.update(alias.name.partition(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.partition(".")[0])
    # Some modules of the standard library, such as tkinter, are missing on some systems.
    wanted = sorted(names - folder_modules - set(sys.builtin_module_names))
    python = shutil.which("python3")
    if not wanted or python is None:
        return []
    return _output(python, "-I", "-c", FIND, *wanted).split()


def _shell_problem(text: str) -> str | None:
    try:
        done = subprocess.run(
            ["bash", "-n"], input=text, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stderr.strip()[:300] if done.returncode else None


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if done.returncode else done.stdout
