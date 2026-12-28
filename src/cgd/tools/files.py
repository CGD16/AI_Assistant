"""File tools. Whether a call is permitted is decided elsewhere, see `cgd.policy`."""

import difflib
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.files import FileScope, display, resolve
from cgd.tools.arguments import Arguments
from cgd.tools.documents import SEARCHABLE, DocumentReader, is_document
from cgd.tools.sandbox import tree_state

MAX_TEXT_BYTES = 5_000_000  # larger files are read line by line, but not searched
COUNT_SECONDS = 15
MAX_COPY_BYTES = 500_000_000
MAX_READ_CHARS = 8000
MAX_ENTRIES = 200
MAX_HITS = 40
SEARCH_SECONDS = 10
SKIPPED_DIRS = frozenset({"node_modules", ".venv", "venv", "__pycache__", ".cache", ".tox"})

SaveUndo = Callable[[str], None]
PathText = Annotated[str, Field(min_length=1, max_length=4096)]


class ListDirectory(Arguments):
    """List the files and folders in a directory."""

    path: PathText


class ReadFile(Arguments):
    """Read any file: text, PDF, Word, Excel, PowerPoint, e-book, e-mail, database, and images.

    Images and scanned pages are shown to you directly. Long texts are returned in parts;
    continue with start_line.
    """

    path: PathText
    start_line: int = Field(default=1, ge=1)
    page: Annotated[
        int, Field(ge=0, description="Show PDF or Office pages from this one on as images")
    ] = 0


class SearchFiles(Arguments):
    """Search a directory and its subdirectories for file names or for text inside files."""

    path: PathText
    query: Annotated[str, Field(min_length=2, max_length=200, description="Text, no wildcards")]
    search_in: Literal["names", "contents"]


class WriteFile(Arguments):
    """Create a text file, or replace the whole content of an existing one."""

    path: PathText
    content: Annotated[str, Field(max_length=200_000)]


class CopyFile(Arguments):
    """Copy one file into the working directory. The target must include the file name."""

    source: PathText
    target: PathText


class MovePath(Arguments):
    """Move or rename a file or folder within the working directory. The target must be new."""

    source: PathText
    target: PathText


class FileTools:
    def __init__(self, scope: FileScope, backup_dir: Path):
        self._scope = scope
        self._backups = backup_dir
        self._documents = DocumentReader()

    # Preparing: validate and describe, change nothing

    def prepare(self, call: ToolCall, arguments: Arguments) -> Action:
        match arguments:
            case ListDirectory(path=path):
                p = self._path(path)
                return Action(call, Risk.READ, f"Ordner ansehen: {display(p)}", reads=(p,))
            case ReadFile(path=path):
                p = self._path(path)
                return Action(call, Risk.READ, f"Datei lesen: {display(p)}", reads=(p,))
            case SearchFiles(path=path, query=query):
                p = self._path(path)
                title = f"Suche nach „{query}“ in {display(p)}"
                return Action(call, Risk.READ, title, reads=(p,))
            case WriteFile(path=path, content=content):
                return self._prepare_write(call, self._path(path), content)
            case CopyFile(source=source, target=target):
                s, t = self._path(source), self._path(target)
                self._require_possible(s, t)
                title = f"Kopieren: {display(s)} → {display(t)}"
                return Action(
                    call, Risk.REVERSIBLE, title, reads=(s,), writes=(t,), expected=_state(s)
                )
            case MovePath(source=source, target=target):
                s, t = self._path(source), self._path(target)
                self._require_possible(s, t)
                title = f"Verschieben: {display(s)} → {display(t)}"
                return Action(call, Risk.REVERSIBLE, title, writes=(s, t), expected=_state(s))
            case _:
                raise ToolError("Unbekanntes Werkzeug.")

    def _require_possible(self, source: Path, target: Path) -> None:
        """Do not ask the user to approve what cannot work. Says nothing about refused paths."""
        if self._scope.refusal(source) or self._scope.refusal(target, write=True):
            return
        if not source.exists():
            raise ToolError(f"{display(source)} gibt es nicht.")
        _require_new(target)

    def _prepare_write(self, call: ToolCall, path: Path, content: str) -> Action:
        # Without permission, not even the preview may look at the file.
        permitted = self._scope.refusal(path, write=True) is None
        if not (permitted and path.exists()):
            title, detail, state = f"Neue Datei: {display(path)}", content, ""
        else:
            if not path.is_file():
                raise ToolError(f"{display(path)} ist keine Datei.")
            old = _read_text(path).splitlines()
            changes = difflib.unified_diff(old, content.splitlines(), "vorher", "nachher", "", "")
            title = f"Datei ändern: {display(path)}"
            detail, state = "\n".join(line.rstrip("\n") for line in changes), _state(path)
        return Action(
            call, Risk.REVERSIBLE, title, detail or "(kein Unterschied)", writes=(path,),
            expected=state,
        )  # fmt: skip

    def _path(self, text: str) -> Path:
        """Relative paths refer to the working directory."""
        if "\0" in text:
            raise ToolError("Ungültiger Pfad.")
        try:
            return resolve(self._scope.write_dir / Path(text).expanduser())
        except (OSError, RuntimeError) as e:
            raise ToolError(f"Ungültiger Pfad: {text}") from e

    # Executing

    def execute(self, action: Action, arguments: Arguments, save_undo: SaveUndo) -> ToolOutput:
        if isinstance(arguments, ReadFile):
            _require_unmoved(action)
            return self._read(action.reads[0], arguments)
        text = self._execute(action, arguments, save_undo)
        return ToolOutput(text, Origin.NONE if action.writes else Origin.PRIVATE)

    def _execute(self, action: Action, arguments: Arguments, save_undo: SaveUndo) -> str:
        _require_unmoved(action)
        match arguments:
            case ListDirectory():
                return self._list(action.reads[0])
            case SearchFiles(query=query, search_in=where):
                return self._search(action.reads[0], query, contents=where == "contents")
            case WriteFile(content=content):
                return self._write(action, content.encode(), save_undo)
            case CopyFile():
                return self._copy(action, save_undo)
            case MovePath():
                return self._move(action, save_undo)
            case _:
                raise ToolError("Unbekanntes Werkzeug.")

    def _read(self, path: Path, arguments: ReadFile) -> ToolOutput:
        _require_file(path)
        if arguments.page or is_document(path):
            document = self._documents.read(path, arguments.page)
            if document.images:
                note = "(Nur für diese Antwort sichtbar. Für spätere Fragen dazu erneut lesen.)"
                return ToolOutput(f"{document.text}\n{note}", Origin.PRIVATE, (), document.images)
            text = document.text
        else:
            if path.stat().st_size > MAX_TEXT_BYTES:
                text = _part_of_large(path, arguments.start_line)
                return ToolOutput(text, Origin.PRIVATE)
            text = _read_text(path)
        return ToolOutput(_part_of(text, arguments.start_line), Origin.PRIVATE)

    def _list(self, path: Path) -> str:
        if not path.is_dir():
            raise ToolError(f"{display(path)} ist kein Ordner.")
        lines: list[str] = []
        hidden = 0
        for entry in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if self._scope.refusal(resolve(entry)):
                hidden += 1
            elif entry.is_dir():
                lines.append(f"{entry.name}/")
            else:
                info = entry.lstat()
                changed = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.st_mtime))
                lines.append(f"{entry.name}  ({_size(info.st_size)}, geändert {changed})")
        result = "\n".join(lines[:MAX_ENTRIES]) or "(leer)"
        if len(lines) > MAX_ENTRIES:
            result += f"\n… und {len(lines) - MAX_ENTRIES} weitere Einträge"
        if hidden:
            result += f"\n({hidden} geschützte Einträge ausgeblendet)"
        return result

    def _search(self, root: Path, query: str, *, contents: bool) -> str:
        if not root.is_dir():
            raise ToolError(f"{display(root)} ist kein Ordner.")
        deadline = time.monotonic() + SEARCH_SECONDS
        needle = query.casefold()
        hits: list[str] = []
        note = ""
        for path in self._search_order(root, contents=contents):
            if time.monotonic() > deadline:
                note = "\n(Zeitlimit erreicht, die Suche ist unvollständig. Suche in Unterordnern.)"
                break
            if len(hits) >= MAX_HITS:
                note = "\n(Es gibt weitere Treffer. Suche genauer.)"
                break
            name = path.relative_to(root)
            if not contents:
                if needle in path.name.casefold():
                    hits.append(f"{name}/" if path.is_dir() else str(name))
            elif path.is_file():
                hits.extend(f"{name}:{hit}" for hit in self._matching_lines(path, needle))
        return ("\n".join(hits[:MAX_HITS]) or "Keine Treffer.") + note

    def _search_order(self, root: Path, *, contents: bool) -> Iterator[Path]:
        """Documents last, because opening them takes much longer than reading text."""
        documents: list[Path] = []
        for path in self._walk(root):
            if contents and path.suffix.lower() in SEARCHABLE:
                documents.append(path)
            else:
                yield path
        yield from documents

    def _matching_lines(self, path: Path, needle: str) -> Iterator[str]:
        try:
            if path.suffix.lower() in SEARCHABLE and is_document(path):
                text = self._documents.read(path).text
            else:
                text = _read_text(path)
        except (ToolError, OSError):
            return
        found = 0
        for number, line in enumerate(text.splitlines(), 1):
            if needle in line.casefold():
                yield f"{number}: {line.strip()[:200]}"
                found += 1
                if found == 5:
                    return

    def _walk(self, root: Path) -> Iterator[Path]:
        """Everything below `root` that may be read. Symbolic links are not followed."""
        pending = [root]
        while pending:
            directory = pending.pop()
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                continue
            for path in entries:
                if path.is_symlink() or self._scope.refusal(path):
                    continue
                if path.is_dir():
                    if path.name in SKIPPED_DIRS:
                        continue
                    pending.append(path)
                yield path

    def _write(self, action: Action, data: bytes, save_undo: SaveUndo) -> str:
        path = action.writes[0]
        _require_state(path, action.expected)
        written = hashlib.sha256(data).hexdigest()
        with _temporary(self._scope.write_dir) as temporary:
            temporary.write_bytes(data)
            if not action.expected:
                self._place(temporary, path, written, save_undo)
                return f"{display(path)} wurde angelegt ({_size(len(data))})."
            backup = self._new_backup()
            shutil.copy2(path, backup)
            shutil.copymode(path, temporary)
            save_undo(_undo("replaced", path=path, backup=backup, content=written))
            temporary.replace(path)
        return f"{display(path)} wurde geändert ({_size(len(data))})."

    def _copy(self, action: Action, save_undo: SaveUndo) -> str:
        source, target = action.reads[0], action.writes[0]
        if not source.is_file():
            raise ToolError(f"{display(source)} ist keine Datei.")
        if source.stat().st_size > MAX_COPY_BYTES:
            raise ToolError(f"{display(source)} ist zu groß.")
        _require_state(source, action.expected)
        with _temporary(self._scope.write_dir) as temporary:
            shutil.copy2(source, temporary)
            self._place(temporary, target, _content(temporary), save_undo)
        return f"{display(source)} wurde nach {display(target)} kopiert."

    def _move(self, action: Action, save_undo: SaveUndo) -> str:
        source, target = action.writes
        _require_state(source, action.expected)
        if target.is_relative_to(source):
            raise ToolError("Ein Ordner kann nicht in sich selbst verschoben werden.")
        _require_new(target)
        folders = _missing_parents(target)
        inode = source.lstat().st_ino
        save_undo(_undo("moved", source=source, target=target, inode=inode, folders=folders))
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename(source, target)
        return f"{display(source)} wurde nach {display(target)} verschoben."

    def _place(self, temporary: Path, target: Path, content: str, save_undo: SaveUndo) -> None:
        _require_new(target)
        save_undo(_undo("created", path=target, content=content, folders=_missing_parents(target)))
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename(temporary, target)

    def _new_backup(self) -> Path:
        self._backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self._backups / uuid4().hex

    # Undoing. Nothing that was changed afterwards is overwritten or removed.

    def undo(self, data: str) -> str:
        record = json.loads(data)
        match record["kind"]:
            case "created":
                path = self._changeable(record["path"])
                _require_content(path, record["content"])
                # Kept as a backup, because undoing must not destroy anything either.
                shutil.move(path, self._new_backup())
                _remove_empty(record["folders"])
                return f"{display(path)} wurde wieder entfernt."
            case "replaced":
                path = self._changeable(record["path"])
                _require_content(path, record["content"])
                with _temporary(self._scope.write_dir) as temporary:
                    shutil.copy2(record["backup"], temporary)
                    temporary.replace(path)
                return f"{display(path)} hat wieder den vorherigen Inhalt."
            case "moved":
                source = self._changeable(record["source"])
                target = self._changeable(record["target"])
                if not target.exists() or target.lstat().st_ino != record["inode"]:
                    raise ToolError(f"{display(target)} ist nicht mehr dort.")
                _require_new(source)
                source.parent.mkdir(parents=True, exist_ok=True)
                _rename(target, source)
                _remove_empty(record["folders"])
                return f"{display(source)} ist wieder am alten Ort."
            case "folder":
                path = self._changeable(record["path"])
                if not path.is_dir():
                    raise ToolError(f"{display(path)} gibt es nicht mehr.")
                if tree_state(path) != record["state"]:
                    raise ToolError(f"{display(path)} wurde inzwischen geändert und bleibt so.")
                shutil.move(path, self._new_backup())
                return f"{display(path)} wurde wieder entfernt."
            case _:
                raise ToolError("Diese Änderung lässt sich nicht rückgängig machen.")

    def forget(self, data: str) -> None:
        backup = json.loads(data).get("backup")
        if backup and Path(backup).parent == self._backups:
            Path(backup).unlink(missing_ok=True)

    def _changeable(self, text: str) -> Path:
        path = Path(text)
        if resolve(path) != path or self._scope.refusal(path, write=True):
            raise ToolError(f"{display(path)} darf nicht geändert werden.")
        return path


def _undo(kind: str, **values: object) -> str:
    return json.dumps({"kind": kind, **values}, default=str)


class _temporary:  # noqa: N801
    """A file name in the working directory, so that renaming it into place is atomic."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".cgd-", dir=directory)
        os.close(descriptor)
        self._path = Path(name)
        self._path.chmod(0o644)

    def __enter__(self) -> Path:
        return self._path

    def __exit__(self, *_: object) -> None:
        self._path.unlink(missing_ok=True)


def _rename(source: Path, target: Path) -> None:
    """Rename without replacing an existing file, even one that appeared just now."""
    if source.is_file() and not source.is_symlink():
        os.link(source, target)
        source.unlink()
    else:
        source.rename(target)


def _missing_parents(path: Path) -> list[str]:
    """Folders that will be created for `path`, the deepest first."""
    return [str(p) for p in path.parents if not p.exists()]


def _remove_empty(folders: list[str]) -> None:
    for folder in folders:
        try:
            Path(folder).rmdir()
        except OSError:
            return


def _state(path: Path) -> str:
    """Changes whenever the file or folder is replaced or modified; empty if it is missing."""
    try:
        info = path.stat()
    except OSError:
        return ""
    return f"{info.st_ino}-{info.st_size}-{info.st_mtime_ns}"


def _require_state(path: Path, expected: str) -> None:
    if _state(path) != expected:
        raise ToolError(f"{display(path)} hat sich inzwischen geändert.")


def _require_new(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise ToolError(f"{display(path)} gibt es schon.")


def _content(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _require_content(path: Path, expected: str) -> None:
    if not path.is_file():
        raise ToolError(f"{display(path)} gibt es nicht mehr.")
    if _content(path) != expected:
        raise ToolError(f"{display(path)} wurde inzwischen geändert und bleibt deshalb so.")


def _require_unmoved(action: Action) -> None:
    for path in (*action.reads, *action.writes):
        if resolve(path) != path:
            raise ToolError(f"{display(path)} hat sich seit der Prüfung geändert.")


def _require_file(path: Path) -> None:
    if not path.exists():
        raise ToolError(f"{display(path)} gibt es nicht.")
    if path.is_dir():
        raise ToolError(f"{display(path)} ist ein Ordner.")
    if not path.is_file():
        raise ToolError(f"{display(path)} ist keine normale Datei.")


def _read_text(path: Path) -> str:
    _require_file(path)
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise ToolError(f"{display(path)} ist zu groß ({_size(path.stat().st_size)}).")
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data[:8192] or data.startswith(b"%PDF"):
        raise ToolError(
            f"{display(path)} ist keine Textdatei und lässt sich nicht als Text ändern."
        )
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _part_of(text: str, start: int) -> str:
    lines = text.splitlines()
    if not lines:
        return "(kein Text)"
    return _shown(_fitting(lines[start - 1 :]), start, len(lines))


def _part_of_large(path: Path, start: int) -> str:
    """Without loading the file into memory, which may have gigabytes."""
    with path.open("rb") as file:
        head = file.read(65536)
    encoding = "utf-8-sig"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        try:
            head[: head.rfind(b"\n") + 1].decode(encoding)
        except UnicodeDecodeError:
            encoding = "cp1252"
    deadline = time.monotonic() + COUNT_SECONDS
    count = 0
    with path.open(encoding=encoding, errors="replace") as file:

        def counted() -> Iterator[str]:
            nonlocal count
            # The limit is for files that consist of a single, enormous line.
            for line in iter(partial(file.readline, 1_000_000), ""):
                count += 1
                yield line.rstrip("\n")

        lines = counted()
        part = _fitting(islice(lines, start - 1, None))
        for _ in lines:
            if count % 10_000 == 0 and time.monotonic() > deadline:
                return _shown(part, start, count, "mehr als ")
    return _shown(part, start, count)


def _fitting(lines: Iterable[str]) -> list[str]:
    part: list[str] = []
    used = 0
    for line in lines:
        used += len(line) + 1
        if used > MAX_READ_CHARS:
            return part or [line[:MAX_READ_CHARS] + " … (Zeile gekürzt)"]
        part.append(line)
    return part


def _shown(part: list[str], start: int, total: int, at_least: str = "") -> str:
    if start > total:
        raise ToolError(f"Die Datei hat nur {total} Zeilen.")
    end = start + len(part) - 1
    more = "" if end >= total else f" Weiter mit start_line={end + 1}."
    return f"[Zeilen {start} bis {end} von {at_least}{total}.{more}]\n" + "\n".join(part)


def _size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"
