"""Reads files that are not plain text. The parsing itself happens in `extract.py`.

Parsers for such formats are large and regularly have security holes, and the files often come
from strangers. They therefore run in a sandbox that sees this one file and has no network.
"""

import base64
import json
import logging
import shutil
import subprocess
import sys
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from cgd.domain.errors import ToolError
from cgd.policy.files import display

log = logging.getLogger(__name__)

MAX_BYTES = 200_000_000
SECONDS = 45
MEDIA = frozenset(
    {
        ".mp3",
        ".m4a",
        ".wav",
        ".ogg",
        ".opus",
        ".flac",
        ".aac",
        ".mp4",
        ".mkv",
        ".mov",
        ".avi",
        ".webm",
    }
)
CACHED = 12
PROGRAM = Path(__file__).with_name("extract.py")
SYSTEM_FILES = ("ld.so.cache", "alternatives", "fonts")
# These look like text, but are easier to understand after extracting them.
AS_DOCUMENT = frozenset({".ipynb", ".eml"})
STARTS = (b"%PDF", b"{\\rtf", b"\x1f\x8b", b"BZh", b"\xfd7zXZ")
# Only these are opened when searching for text; opening every photo would take too long.
SEARCHABLE = frozenset(
    {
        ".pdf", ".docx", ".docm", ".doc", ".rtf", ".odt", ".xlsx", ".xlsm", ".xls", ".ods",
        ".pptx", ".pptm", ".ppt", ".odp", ".epub", ".eml", ".ipynb",
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Document:
    text: str
    images: tuple[bytes, ...] = ()


class DocumentReader:
    def __init__(self) -> None:
        # Reading a long document in parts, or searching twice, should not parse it again.
        self._cache: OrderedDict[tuple[str, int, int, int], Document] = OrderedDict()

    def read(self, path: Path, page: int = 0) -> Document:
        info = path.stat()
        key = (str(path), info.st_mtime_ns, info.st_size, page)
        if known := self._cache.pop(key, None):
            self._cache[key] = known
            return known
        if info.st_size > MAX_BYTES:
            raise ToolError(f"{display(path)} ist zu groß zum Lesen.")
        document = _extract(path, page)
        self._cache[key] = document
        while len(self._cache) > CACHED:
            self._cache.popitem(last=False)
        return document


def is_document(path: Path) -> bool:
    if path.suffix.lower() in AS_DOCUMENT:
        return True
    with path.open("rb") as file:
        head = file.read(8192)
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False  # text in UTF-16
    return head.startswith(STARTS) or b"\0" in head


def _extract(path: Path, page: int) -> Document:
    if path.suffix.lower() in MEDIA:
        raise ToolError(f"{display(path)}: Audio und Video kann ich noch nicht auswerten.")
    if shutil.which("bwrap") is None:
        raise ToolError("Dafür muss bubblewrap (bwrap) installiert sein.")
    command = [
        "bwrap", "--unshare-user", "--unshare-all", "--disable-userns", "--die-with-parent",
        "--new-session", "--clearenv", "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin",
        "--setenv", "LANG", "C.UTF-8", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--size", "1000000000", "--tmpfs", "/tmp",
    ]  # fmt: skip
    for name in SYSTEM_FILES:
        command += ["--ro-bind-try", f"/etc/{name}", f"/etc/{name}"]
    for folder in _python_folders():
        command += ["--ro-bind", folder, folder]
    command += ["--ro-bind", str(PROGRAM), "/extract.py", "--ro-bind", str(path), "/input"]
    command += ["--chdir", "/tmp", "--", sys.executable, "-I", "/extract.py", "/input"]
    try:
        run = subprocess.run(
            [*command, path.suffix.lower(), str(page)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=SECONDS,
        )
    except subprocess.TimeoutExpired as e:
        raise ToolError(f"{display(path)}: Das Lesen dauert zu lange.") from e
    try:
        result = json.loads(run.stdout)
    except ValueError as e:
        log.warning("Extracting failed: %s", run.stderr.decode(errors="replace")[-500:])
        raise ToolError(f"{display(path)} ließ sich nicht lesen, vielleicht beschädigt.") from e
    if error := result.get("error"):
        raise ToolError(f"{display(path)}: {error}")
    return Document(result["text"], tuple(map(base64.b64decode, result.get("images", ()))))


def _python_folders() -> list[str]:
    """The Python environment, usually in the home directory and reached through links."""
    folders = [sys.base_prefix, sys.prefix]
    program = Path(sys.executable)
    while program.is_symlink():
        program = program.parent / program.readlink()
        folders.append(str(program.parent.parent))
    return list(dict.fromkeys(folders))
