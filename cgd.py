"""Starts CGD from this folder: python cgd.py

Other commands work as well, for example: python cgd.py chat, python cgd.py --help
"""

import importlib
import os
import sys
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NEEDED = ("fastapi", "trafilatura", "faster_whisper", "piper_tts", "PySide6.QtWebEngineWidgets")


def load_package():
    """This file has the same name as the package in src and would otherwise hide it."""
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]
    sys.path.insert(0, str(ROOT / "src"))
    sys.modules.pop("cgd", None)
    importlib.invalidate_caches()
    return importlib.import_module("cgd")


def is_ready():
    try:
        return sys.version_info[:2] == (3, 13) and all(map(find_spec, NEEDED))
    except ModuleNotFoundError:  # the package that should contain it is missing
        return False


def main():
    if not is_ready():
        python = ROOT / ".venv" / "bin" / "python"
        if Path(sys.prefix) == ROOT / ".venv" or not python.exists():
            sys.exit(
                "Es fehlen Bibliotheken. Installiere sie im Projektordner mit:\n"
                "  uv sync\noder mit conda:\n"
                "  conda activate cgd && python -m pip install -e ."
            )
        # Works from any terminal, also without an activated environment.
        os.execv(python, [str(python), str(ROOT / "cgd.py"), *sys.argv[1:]])
    load_package()
    from cgd.app import main as start  # type: ignore

    sys.argv = ["cgd", *(sys.argv[1:] or ["app"])]
    start()


if __name__ == "__main__":
    main()
else:
    load_package()
