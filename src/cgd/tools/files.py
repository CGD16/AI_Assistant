"""File tools. Whether a call is permitted is decided elsewhere, see `cgd.policy`."""

import copy
import difflib
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy import vault
from cgd.policy.files import FileScope, display, is_secret_name, resolve
from cgd.tools.arguments import Arguments
from cgd.tools.code import missing_modules, problem
from cgd.tools.compose import COMPOSED, NOT_TEXT, compose
from cgd.tools.documents import SEARCHABLE, DocumentReader, is_document
from cgd.tools.names import ranked
from cgd.tools.sandbox import tree_state

MAX_TEXT_BYTES = 5_000_000  # larger files are read line by line, but not searched
COUNT_SECONDS = 15
MAX_COPY_BYTES = 500_000_000
MAX_READ_CHARS = 8000
MAX_ENTRIES = 200
MAX_FOLDERS = 20_000  # of a project, searched for credentials
MAX_HITS = 40
SEARCH_SECONDS = 10
SKIPPED_DIRS = frozenset(
    {
        "node_modules", ".venv", "venv", "__pycache__", ".cache", ".tox", "site-packages",
        "miniconda3", "anaconda3", "miniforge3",
    }
)  # fmt: skip

WITHHELD = "geschützte Einträge ausgeblendet"  # a grant for the session may open them
FORBIDDEN = "verbotene Einträge ausgeblendet: .env (nur mit Projekt-Freigabe) oder SSH"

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
    """Find folders and files by a keyword from their name, or search for text inside files.

    Subfolders are included. With "names", spelling does not have to be exact, several words may be
    spread over the path, and the best matches come first.
    """

    path: Annotated[
        str,
        Field(min_length=1, max_length=4096, description='"~" searches everywhere'),
    ] = "~"
    query: Annotated[str, Field(min_length=2, max_length=200, description="Text, no wildcards")]
    search_in: Literal["names", "contents"] = "names"


class WriteFile(Arguments):
    """Create a file, or replace the whole content of an existing text file.

    For .docx, .odt and .pdf, write the content as Markdown; for .xlsx, as CSV with formulas such
    as =SUM(B2:B9). It is converted. Missing folders are created.
    """

    path: PathText
    content: Annotated[str, Field(max_length=200_000)]


class EditFile(Arguments):
    """Replace one passage of an existing text file, which must occur in it exactly once."""

    path: PathText
    old_text: Annotated[str, Field(min_length=1, max_length=50_000)]
    new_text: Annotated[str, Field(max_length=50_000)]


class CreateFolder(Arguments):
    """Create an empty folder."""

    path: PathText


class DeletePaths(Arguments):
    """Move files or folders to the trash. Name everything to be deleted in one call."""

    paths: Annotated[list[PathText], Field(min_length=1, max_length=100)]


class CopyFile(Arguments):
    """Copy one file. The target must be new and include the file name."""

    source: PathText
    target: PathText


class MovePath(Arguments):
    """Move or rename a file or folder. The target must be new and include the name."""

    source: PathText
    target: PathText


class FileTools:
    def __init__(
        self,
        scope: FileScope,
        backup_dir: Path,
        trash_dir: Path | None = None,
        volatile_dir: Path | None = None,
    ):
        """`volatile_dir` is in memory and takes the backups of sensitive files, if there is one."""
        self._scope = scope
        data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
        self._trash = trash_dir or Path(data) / "Trash"
        self._backups = backup_dir
        self._volatile = volatile_dir
        self._documents = DocumentReader()

    @property
    def scope(self) -> FileScope:
        return self._scope

    def opened(self, grant: Grant | None) -> "FileTools":
        """The same tools, for the protected files that the user has opened as well."""
        tools = copy.copy(self)
        tools._scope = self._scope.opened(grant)
        return tools

    def secrets(self) -> dict[str, str]:
        """The values that must not be shown while a project is open, with their references."""
        project = self._scope.project_folder
        found: dict[str, str] = {}
        if project is None:
            return found
        for number, (root, folders, files) in enumerate(project.walk()):
            if number > MAX_FOLDERS:
                break
            folders[:] = [f for f in folders if f not in SKIPPED_DIRS]
            for name in files:
                path = root / name
                if is_secret_name(name) and not path.is_symlink() and self._scope.is_masked(path):
                    with suppress(ToolError, OSError):
                        found |= vault.secrets_in(read_text(path))
        return found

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
            case EditFile(path=path):
                return self._prepare_edit(call, self._path(path), arguments)
            case CreateFolder(path=path):
                p = self._path(path)
                if self._scope.refusal(p, write=True) is None:
                    _require_new(p)
                title = f"Neuer Ordner: {display(p)}"
                return Action(call, Risk.REVERSIBLE, title, writes=(p,), creates=True)
            case DeletePaths(paths=paths):
                return self._prepare_delete(call, list(dict.fromkeys(map(self._path, paths))))
            case CopyFile(source=source, target=target):
                s, t = self._path(source), self._path(target)
                self._require_possible(s, t)
                title = f"Kopieren: {display(s)} → {display(t)}"
                return Action(
                    call, Risk.REVERSIBLE, title, reads=(s,), writes=(t,), expected=_state(s),
                    creates=True,
                )  # fmt: skip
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
        content = self._restored(path, content)
        # Without permission, not even the preview may look at the file.
        permitted = self._scope.refusal(path, write=True) is None
        is_new = not (permitted and path.exists())
        suffix = path.suffix.lower()
        if permitted and suffix in NOT_TEXT:
            raise ToolError(
                f"Dateien mit der Endung {suffix} kann ich nicht erstellen. "
                "Möglich sind Textformate, .docx, .odt, .pdf und .xlsx."
            )
        old_text = "" if is_new or suffix in COMPOSED else read_text(path)
        # A file that was already broken may be repaired in several steps.
        was_valid = is_new or problem(old_text, suffix) is None
        if permitted and was_valid and (error := problem(content, suffix)):
            raise ToolError(
                f"Nicht gespeichert, der Inhalt ist fehlerhaft. {error}\n"
                "Berichtige das und rufe das Werkzeug noch einmal auf."
            )
        if is_new:
            title, detail, state = f"Neue Datei: {display(path)}", content, ""
        elif suffix in COMPOSED:
            raise ToolError(
                f"{display(path)} gibt es schon und lässt sich nicht ändern. "
                "Lege eine neue Datei mit anderem Namen an."
            )
        else:
            old = old_text.splitlines()
            changes = difflib.unified_diff(old, content.splitlines(), "vorher", "nachher", "", "")
            title = f"Datei ändern: {display(path)}"
            detail, state = "\n".join(line.rstrip("\n") for line in changes), _state(path)
        return Action(
            call, Risk.REVERSIBLE, title, detail or "(kein Unterschied)", writes=(path,),
            expected=state, creates=is_new, replaces=not is_new,
        )  # fmt: skip

    def _prepare_edit(self, call: ToolCall, path: Path, arguments: EditFile) -> Action:
        if reason := self._scope.refusal(path, write=True):
            if not self._scope.is_protected(path):
                raise ToolError(reason)
            # The policy says so, and that the user can open it.
            title = f"Datei ändern: {display(path)}"
            return Action(call, Risk.REVERSIBLE, title, writes=(path,), replaces=True)
        return self._prepare_write(call, path, self._edited(path, arguments))

    def _prepare_delete(self, call: ToolCall, paths: list[Path]) -> Action:
        # Inside a folder that is deleted as well, nothing is left to do.
        paths = [p for p in paths if not any(o in p.parents for o in paths)]
        lines: list[str] = []
        for path in paths:
            if self._scope.refusal(path, write=True) is None:
                if not path.exists():
                    raise ToolError(f"{display(path)} gibt es nicht.")
                inside = sum(len(files) for _, _, files in path.walk()) if path.is_dir() else 0
                lines.append(display(path) + (f"/ (Ordner, {inside} Dateien)" if inside else ""))
        many = f"{len(paths)} Dateien oder Ordner"
        title = f"In den Papierkorb: {display(paths[0]) if len(paths) == 1 else many}"
        return Action(
            call, Risk.DESTRUCTIVE, title, "\n".join(lines), writes=tuple(paths),
            expected="|".join(map(_state, paths)),
        )  # fmt: skip

    def _path(self, text: str) -> Path:
        """Relative paths refer to the working directory."""
        if "\0" in text:
            raise ToolError("Ungültiger Pfad.")
        try:
            return self._scope.locate(text)
        except (OSError, RuntimeError) as e:
            raise ToolError(f"Ungültiger Pfad: {text}") from e

    # Executing

    def execute(self, action: Action, arguments: Arguments, save_undo: SaveUndo) -> ToolOutput:
        if isinstance(arguments, ReadFile):
            _require_unmoved(action)
            return self._read(action.reads[0], arguments)
        text = self._execute(action, arguments, save_undo)
        origin = Origin.NONE if action.writes else Origin.PRIVATE
        return ToolOutput(text, origin, is_withheld=not action.writes and WITHHELD in text)

    def _execute(self, action: Action, arguments: Arguments, save_undo: SaveUndo) -> str:
        _require_unmoved(action)
        match arguments:
            case ListDirectory():
                return self._list(action.reads[0])
            case SearchFiles(query=query, search_in=where):
                return self._search(action.reads[0], query, contents=where == "contents")
            case WriteFile(content=content):
                content = self._restored(action.writes[0], content)
                suffix = action.writes[0].suffix.lower()
                data = compose(content, suffix) if suffix in COMPOSED else content.encode()
                return self._write(action, data, save_undo) + _hint(action.writes[0], content)
            case EditFile():
                text = self._edited(action.writes[0], arguments)
                return self._write(action, text.encode(), save_undo)
            case CreateFolder():
                return self._create_folder(action.writes[0], save_undo)
            case DeletePaths():
                return self._delete(action, save_undo)
            case CopyFile():
                return self._copy(action, save_undo)
            case MovePath():
                return self._move(action, save_undo)
            case _:
                raise ToolError("Unbekanntes Werkzeug.")

    def _restored(self, path: Path, text: str) -> str:
        """With the real values in place of references, which only the same file can have."""
        if not vault.REFERENCE.search(text):
            return text
        if not self._scope.is_masked(path):
            raise ToolError(
                "Verweise wie ‹geheim:NAME› gehören nur in die Datei, aus der sie stammen. "
                "Programme lesen den Wert aus der Umgebung oder aus der .env."
            )
        return vault.restore(text, read_text(path) if path.exists() else "")

    def _edited(self, path: Path, arguments: EditFile) -> str:
        old, new = (self._restored(path, t) for t in (arguments.old_text, arguments.new_text))
        arguments = arguments.model_copy(update={"old_text": old, "new_text": new})
        return _edited(read_text(path), arguments)

    def _read(self, path: Path, arguments: ReadFile) -> ToolOutput:
        _require_file(path)
        if self._scope.is_masked(path):
            # Pictures and documents cannot be shown with references.
            text = _part_of(vault.mask(read_text(path)), arguments.start_line)
            return ToolOutput(text, Origin.PRIVATE)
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
            text = read_text(path)
        return ToolOutput(_part_of(text, arguments.start_line), Origin.PRIVATE)

    def _list(self, path: Path) -> str:
        if not path.is_dir():
            raise ToolError(f"{display(path)} ist kein Ordner.")
        lines: list[str] = []
        hidden = forbidden = 0
        for entry in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if self._scope.refusal(resolve(entry)):
                if self._scope.is_forbidden(resolve(entry)):
                    forbidden += 1
                else:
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
            result += f"\n({hidden} {WITHHELD})"
        if forbidden:
            result += f"\n({forbidden} {FORBIDDEN})"
        return result

    def _search(self, root: Path, query: str, *, contents: bool) -> str:
        if not root.is_dir():
            raise ToolError(f"{display(root)} ist kein Ordner.")
        deadline = time.monotonic() + SEARCH_SECONDS
        needle = query.casefold()
        if not contents:
            return self._search_names(root, query, deadline)
        hits: list[str] = []
        note = ""
        protected: list[Path] = []
        for path in self._search_order(root, protected):
            if time.monotonic() > deadline:
                note = "\n(Zeitlimit erreicht, die Suche ist unvollständig. Suche in Unterordnern.)"
                break
            if len(hits) >= MAX_HITS:
                note = "\n(Es gibt weitere Treffer. Suche genauer.)"
                break
            name = path.relative_to(root)
            hits.extend(f"{name}:{hit}" for hit in self._matching_lines(path, needle))
        note += self._left_out(protected, "nicht durchsucht")
        return ("\n".join(hits[:MAX_HITS]) or "Keine offenen Treffer.") + note

    def _search_names(self, root: Path, query: str, deadline: float) -> str:
        entries: list[tuple[str, bool]] = []
        note = ""
        protected: list[Path] = []
        start = len(str(root).rstrip("/")) + 1
        for entry in self._walk(root, protected):
            if time.monotonic() > deadline:
                note = "\n(Zeitlimit erreicht, die Suche ist unvollständig. Suche in Unterordnern.)"
                break
            entries.append((entry.path[start:], entry.is_dir()))
        hits = ranked(entries, query, deadline)
        if len(hits) > MAX_HITS:
            note += f"\n(Die besten {MAX_HITS} von {len(hits)} Treffern.)"
        # "Projekt .env" means the file as well, with a word for where it is.
        meant = {query.casefold(), *(part for part in query.casefold().split() if "." in part)}
        hidden = [p for p in protected if any(part in p.name.casefold() for part in meant)]
        note += self._left_out(hidden, "passen zum Namen, es gibt sie also")
        # From there, a path without its beginning would mean the working directory.
        before = "~/" if root == resolve(Path.home()) else ""
        lines: list[str] = []
        empty: list[str] = []
        for way, is_folder in hits[:MAX_HITS]:
            is_empty = is_folder and _is_empty(root / way)
            line = f"{before}{way}{'/' if is_folder else ''}"
            (empty if is_empty else lines).append(line + (" (leer)" if is_empty else ""))
        lines += empty  # hardly ever what is meant
        return ("\n".join(lines) or "Keine offenen Treffer.") + note

    def _left_out(self, paths: list[Path], why: str) -> str:
        forbidden = sum(map(self._scope.is_forbidden, paths))
        counts = ((len(paths) - forbidden, WITHHELD), (forbidden, FORBIDDEN))
        return "".join(f"\n({count} {what}, {why})" for count, what in counts if count)

    def _search_order(self, root: Path, protected: list[Path]) -> Iterator[Path]:
        """Documents last, because opening them takes much longer than reading text."""
        documents: list[Path] = []
        for entry in self._walk(root, protected):
            if not entry.is_file():
                continue
            path = Path(entry.path)
            if path.suffix.lower() in SEARCHABLE:
                documents.append(path)
            else:
                yield path
        yield from documents

    def _matching_lines(self, path: Path, needle: str) -> Iterator[str]:
        try:
            if self._scope.is_masked(path):
                text = vault.mask(read_text(path))
            elif path.suffix.lower() in SEARCHABLE and is_document(path):
                text = self._documents.read(path).text
            else:
                text = read_text(path)
        except (ToolError, OSError):
            return
        found = 0
        for number, line in enumerate(text.splitlines(), 1):
            if needle in line.casefold():
                yield f"{number}: {line.strip()[:200]}"
                found += 1
                if found == 5:
                    return

    def _walk(self, root: Path, protected: list[Path]) -> Iterator[os.DirEntry[str]]:
        """Everything below `root` that may be read. Symbolic links are not followed.

        What is near comes first, so that a time limit does not leave out whole branches.
        Files that only a grant would open are added to `protected`.
        """
        pending = deque([str(root)])
        is_open = self._scope.opens_below(root)
        while pending:
            directory = pending.popleft()
            try:
                with os.scandir(directory) as found:
                    entries = sorted(found, key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                if entry.is_symlink():
                    continue
                if not is_open(directory, entry.name):
                    path = Path(entry.path)
                    if entry.is_file() and self._scope.is_protected(path):
                        protected.append(path)
                    continue
                if entry.is_dir():
                    if entry.name in SKIPPED_DIRS:
                        continue
                    pending.append(entry.path)
                yield entry

    def _write(self, action: Action, data: bytes, save_undo: SaveUndo) -> str:
        path = action.writes[0]
        _require_state(path, action.expected)
        written = hashlib.sha256(data).hexdigest()
        with _temporary(path) as temporary:
            temporary.write_bytes(data)
            if not action.expected:
                is_sensitive = action.is_sensitive or action.is_masked
                self._place(temporary, path, written, save_undo, is_sensitive)
                return f"{display(path)} wurde angelegt ({_size(len(data))})."
            shutil.copymode(path, temporary)
            if backup := self._new_backup(action.is_sensitive or action.is_masked):
                shutil.copy2(path, backup)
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
        with _temporary(target) as temporary:
            shutil.copy2(source, temporary)
            is_sensitive = action.is_sensitive or action.is_masked
            self._place(temporary, target, _content(temporary), save_undo, is_sensitive)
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

    def _create_folder(self, path: Path, save_undo: SaveUndo) -> str:
        _require_new(path)
        save_undo(_undo("folder", path=path, state=tree_state(path)))
        path.mkdir(parents=True)
        return f"Der Ordner {display(path)} wurde angelegt."

    def _delete(self, action: Action, save_undo: SaveUndo) -> str:
        """Into the trash of the desktop, from where the user can also restore it."""
        paths = action.writes
        if "|".join(map(_state, paths)) != action.expected:
            raise ToolError("Davon hat sich inzwischen etwas geändert. Es wurde nichts gelöscht.")
        for name in ("files", "info"):
            (self._trash / name).mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(p.lstat().st_dev != self._trash.stat().st_dev for p in paths):
            raise ToolError("Der Papierkorb liegt auf einem anderen Laufwerk als diese Dateien.")
        moved: list[dict[str, str]] = []
        for path in paths:
            name = path.name
            if (self._trash / "files" / name).exists() or (
                self._trash / "info" / f"{name}.trashinfo"
            ).exists():
                name = f"{path.stem}.{uuid4().hex[:8]}{path.suffix}"
            info = self._trash / "info" / f"{name}.trashinfo"
            date = time.strftime("%Y-%m-%dT%H:%M:%S")
            info.write_text(f"[Trash Info]\nPath={quote(str(path))}\nDeletionDate={date}\n")
            target = self._trash / "files" / name
            moved.append({"path": str(path), "target": str(target), "info": str(info)})
            save_undo(_undo("trashed", items=moved))
            path.rename(target)
        names = ", ".join(map(display, paths[:20])) + (" …" if len(paths) > 20 else "")
        return f"In den Papierkorb gelegt: {names}"

    def _restore(self, items: list[dict[str, str]]) -> str:
        targets = [(self._changeable(i["path"]), Path(i["target"]), Path(i["info"])) for i in items]
        for path, target, _ in targets:
            if not target.exists():
                raise ToolError(f"{display(path)} ist nicht mehr im Papierkorb.")
            _require_new(path)
        for path, target, info in targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            _rename(target, path)
            info.unlink(missing_ok=True)
        return f"Wiederhergestellt: {', '.join(display(path) for path, _, _ in targets)}"

    def _place(
        self, temporary: Path, target: Path, content: str, save_undo: SaveUndo, is_sensitive: bool
    ) -> None:
        _require_new(target)
        folders = _missing_parents(target)
        save_undo(
            _undo("created", path=target, content=content, folders=folders, sensitive=is_sensitive)
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        _rename(temporary, target)

    def _new_backup(self, is_sensitive: bool = False) -> Path | None:
        """Sensitive files get no copy on the disk, so without memory for it there is none."""
        folder = self._volatile if is_sensitive else self._backups
        if folder is None:
            return None
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder / uuid4().hex

    # Undoing. Nothing that was changed afterwards is overwritten or removed.

    def undo(self, data: str) -> str:
        record = json.loads(data)
        match record["kind"]:
            case "created":
                path = self._changeable(record["path"])
                _require_content(path, record["content"])
                # Kept as a backup, because undoing must not destroy anything either.
                if backup := self._new_backup(record.get("sensitive", False)):
                    shutil.move(path, backup)
                else:
                    path.unlink()
                _remove_empty(record["folders"])
                return f"{display(path)} wurde wieder entfernt."
            case "replaced":
                path = self._changeable(record["path"])
                _require_content(path, record["content"])
                with _temporary(path) as temporary:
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
            case "trashed":
                return self._restore(record["items"])
            case "folder":
                path = self._changeable(record["path"])
                if not path.is_dir():
                    raise ToolError(f"{display(path)} gibt es nicht mehr.")
                if tree_state(path) != record["state"]:
                    raise ToolError(f"{display(path)} wurde inzwischen geändert und bleibt so.")
                backup = self._new_backup()
                assert backup
                shutil.move(path, backup)
                return f"{display(path)} wurde wieder entfernt."
            case _:
                raise ToolError("Diese Änderung lässt sich nicht rückgängig machen.")

    def forget(self, data: str) -> None:
        backup = json.loads(data).get("backup")
        if backup and Path(backup).parent in (self._backups, self._volatile):
            Path(backup).unlink(missing_ok=True)

    def _changeable(self, text: str) -> Path:
        path = Path(text)
        if resolve(path) != path or self._scope.refusal(path, write=True):
            raise ToolError(f"{display(path)} darf nicht geändert werden.")
        return path


def _undo(kind: str, **values: object) -> str:
    return json.dumps({"kind": kind, **values}, default=str)


class _temporary:  # noqa: N801
    """A file on the same file system as the target, so that renaming it into place is atomic."""

    def __init__(self, target: Path):
        directory = next(p for p in target.parents if p.is_dir())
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


def _is_empty(folder: Path) -> bool:
    """Whether there is no file in it, also not in the first few of its subfolders."""
    for looked_at, (_, _, files) in enumerate(os.walk(folder)):
        if files or looked_at >= 20:
            return False
    return True


def _require_file(path: Path) -> None:
    if not path.exists():
        raise ToolError(f"{display(path)} gibt es nicht.")
    if path.is_dir():
        raise ToolError(f"{display(path)} ist ein Ordner.")
    if not path.is_file():
        raise ToolError(f"{display(path)} ist keine normale Datei.")


def read_text(path: Path) -> str:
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


def _hint(path: Path, text: str) -> str:
    if path.suffix.lower() != ".py" or problem(text, ".py"):
        return ""
    own = {p.stem if p.is_file() else p.name for p in path.parent.iterdir()}
    if not (missing := missing_modules(text, own)):
        return ""
    return (
        f"\nDas Programm läuft hier noch nicht, denn Python fehlt: {', '.join(missing)}. "
        "Zeige es trotzdem mit open_file, und sag dem Nutzer, wie er das Fehlende installiert."
        + (
            " tkinter gibt es nicht bei pip, sondern als Systempaket."
            if "tkinter" in missing
            else ""
        )
    )


def _edited(text: str, arguments: EditFile) -> str:
    if (count := text.count(arguments.old_text)) != 1:
        found = "kommt nicht vor" if not count else f"kommt {count}-mal vor"
        raise ToolError(f"Die Stelle {found}. Lies die Datei und gib sie genau und eindeutig an.")
    return text.replace(arguments.old_text, arguments.new_text)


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
