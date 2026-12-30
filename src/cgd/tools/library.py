"""Keeps the index for searching up to date, in the background and with little of the computer.

Only what the assistant may read anyway gets into the index, without protected files and without
credentials inside other files. What the user deletes or closes disappears from it again.
"""

import html
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from cgd.domain.errors import ModelError, StorageError, ToolError
from cgd.domain.passages import LENGTH, MAX_PASSAGES, of_document
from cgd.domain.ports import Archive, Embedder
from cgd.policy.files import FileScope, outermost
from cgd.policy.secrets import without_secrets
from cgd.tools.documents import SEARCHABLE, DocumentReader
from cgd.tools.files import SKIPPED_DIRS, read_text

log = logging.getLogger(__name__)

TEXTS = frozenset({".md", ".markdown", ".txt", ".rst", ".tex", ".org", ".html", ".htm"})
MAX_TEXT_BYTES = 1_000_000  # larger ones are mostly data and not written by a person
MAX_DOCUMENT_BYTES = 50_000_000
MAX_TOTAL = 50_000  # passages of all documents
START_AFTER, SCAN_EVERY, LOOK_EVERY = 20.0, 600.0, 30.0  # seconds
BATCH = 16  # passages; a question of the user waits for one batch at most
NOT_TEXT = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>|<!--.*?-->|<[^>]{1,2000}>")


class Library:
    def __init__(
        self,
        archive: Archive,
        embedder: Embedder,
        scope: FileScope,
        is_on: Callable[[], bool],
        reader: DocumentReader | None = None,
    ):
        self._archive = archive
        self._embedder = embedder
        self._scope = scope
        self._is_on = is_on
        self._reader = reader or DocumentReader()
        self._wake = threading.Event()
        self._is_closed = False
        self._is_scanning = False
        self._is_full = False
        self._thread = threading.Thread(target=self._run, name="library", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._is_closed = True
        self._wake.set()
        if self._thread.is_alive():
            # Long enough for everything that uses the database. Only reading a document can take
            # longer, and nothing is saved after it.
            self._thread.join(5)

    def changed(self, plugin: str = "", is_on: bool = True) -> None:
        """The user has turned something on or off, which must take effect at once."""
        self._wake.set()

    def status(self) -> str:
        if not self._is_on():
            return ""
        documents, _, waiting = self._archive.passage_counts()
        parts = [f"{documents} {'Dokument' if documents == 1 else 'Dokumente'} im Index."]
        if self._is_scanning:
            parts.append("Neue werden gerade gelesen.")
        if self._is_full:
            parts.append("Der Index ist voll, ältere Dokumente fehlen.")
        if not self._embedder.is_installed:
            parts.append(
                "Gesucht wird nur nach Wörtern. Für die Suche nach Bedeutung fehlt das Modell: "
                "python cgd.py get-search"
            )
        elif waiting:
            parts.append(f"{waiting} Stellen sind noch nicht nach Bedeutung auffindbar.")
        return " ".join(parts)

    def _run(self) -> None:
        # Only this thread, and the programs and threads that it starts.
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
        self._wake.wait(START_AFTER)
        next_scan = 0.0
        while not self._is_closed:
            if self._wake.is_set():
                self._wake.clear()
                next_scan = 0.0
            try:
                if time.monotonic() >= next_scan:
                    next_scan = time.monotonic() + SCAN_EVERY
                    self.scan()
                self.embed()
            except (StorageError, ModelError) as e:
                log.warning("The index is incomplete: %s", e)
            except Exception:  # one strange file must not end the search for good
                log.exception("Indexing failed")
            if not self._is_closed:
                self._wake.wait(LOOK_EVERY)

    def scan(self) -> None:
        """Read what is new or changed, and forget what is gone or closed."""
        known = self._archive.documents()
        if not self._is_on():
            self._is_full = False
            if known:
                self._archive.remove_documents(known)
            return
        self._is_scanning = True
        try:
            self._scan({**known})
        finally:
            self._is_scanning = False

    def _scan(self, known: dict[str, tuple[int, int]]) -> None:
        found = {str(path): state for path, state in self._files()}
        if self._should_stop:
            return
        if gone := known.keys() - found.keys():
            self._archive.remove_documents(gone)
        total = self._archive.passage_counts()[1]
        self._is_full = False
        # The newest first, as they matter most if not all of them fit.
        for name, state in sorted(found.items(), key=lambda item: item[1], reverse=True):
            if known.get(name) == state:
                continue
            if total >= MAX_TOTAL:
                self._is_full = True
                break
            path, problem = Path(name), ""
            try:
                text = without_secrets(self._text(path)[: 2 * LENGTH * MAX_PASSAGES])
            except (ToolError, OSError) as e:
                text, problem = "", str(e)
            if self._should_stop:
                return
            title = without_secrets(re.sub(r"[_\s]+", " ", path.stem))
            passages = of_document(text, title)
            self._archive.save_document(name, *state, passages, problem)
            total += len(passages)

    def embed(self) -> None:
        if not self._embedder.is_installed:
            return
        while not self._is_closed and not self._wake.is_set():
            waiting = self._archive.without_vector(self._embedder.name, BATCH)
            if not waiting:
                return
            vectors = self._embedder.of_passages([text for _, text in waiting])
            ids = [passage_id for passage_id, _ in waiting]
            self._archive.save_vectors(self._embedder.name, dict(zip(ids, vectors, strict=True)))

    @property
    def _should_stop(self) -> bool:
        return self._is_closed or not self._is_on()

    def _files(self) -> Iterator[tuple[Path, tuple[int, int]]]:
        """Without hidden folders and without following links."""
        kinds = TEXTS | SEARCHABLE if shutil.which("bwrap") else TEXTS
        for root in outermost(self._scope.read_dirs):
            for folder, folders, names in os.walk(root):
                if self._should_stop:
                    return
                folders[:] = [f for f in folders if not f.startswith(".") and f not in SKIPPED_DIRS]
                for name in names:
                    path = Path(folder, name)
                    kind = path.suffix.lower()
                    if kind not in kinds or name.startswith((".", "~$")) or path.is_symlink():
                        continue
                    if self._scope.refusal(path):
                        continue
                    try:
                        info = path.stat()
                    except OSError:
                        continue
                    most = MAX_TEXT_BYTES if kind in TEXTS else MAX_DOCUMENT_BYTES
                    if 0 < info.st_size <= most and path.is_file():
                        yield path, (info.st_mtime_ns, info.st_size)

    def _text(self, path: Path) -> str:
        if path.suffix.lower() in SEARCHABLE:
            return self._reader.read(path).text
        text = read_text(path)
        if path.suffix.lower() in (".html", ".htm"):
            return html.unescape(NOT_TEXT.sub(" ", text))
        return text
