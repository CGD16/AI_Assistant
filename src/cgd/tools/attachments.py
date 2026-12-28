"""Stores files that the user adds to a message, as copies in the working directory."""

import re
from collections.abc import AsyncIterable, Iterable
from io import BufferedWriter
from pathlib import Path

from cgd.domain.errors import ToolError
from cgd.policy.files import FileScope, resolve

FOLDER = "anhaenge"
MAX_BYTES = 500_000_000
MAX_NAME_BYTES = 180
MARK = re.compile(rf"\[Anhang: ({FOLDER}/[^\]/\n]+)\]")


class Attachments:
    def __init__(self, scope: FileScope):
        self._scope = scope

    async def save(self, name: str, data: AsyncIterable[bytes]) -> str:
        """Returns the path relative to the working directory, which is how tools expect it."""
        name = _clean(name)
        folder = self._scope.write_dir / FOLDER
        path = resolve(folder / name)
        if reason := self._scope.refusal(path, write=True):
            raise ToolError(reason)
        if path.parent != folder:
            raise ToolError("Ungültiger Dateiname.")
        size = 0
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path, file = _create(path)
            try:
                with file:
                    async for chunk in data:
                        size += len(chunk)
                        if size > MAX_BYTES:
                            limit = MAX_BYTES // 1_000_000
                            raise ToolError(f"{name} ist zu groß, möglich sind {limit} MB.")
                        file.write(chunk)
            except BaseException:  # also when the browser disconnects
                path.unlink(missing_ok=True)
                raise
        except OSError as e:
            raise ToolError(f"{name} ließ sich nicht speichern: {e.strerror or e}") from e
        return f"{FOLDER}/{path.name}"

    def named_in(self, messages: Iterable[str]) -> list[str]:
        """The files that were added to these messages and still exist."""
        names = dict.fromkeys(name for text in messages for name in MARK.findall(text))
        return [name for name in names if self._path(name).is_file()]

    def delete(self, name: str) -> None:
        try:
            self._path(name).unlink(missing_ok=True)
        except OSError as e:
            raise ToolError(f"{name} ließ sich nicht löschen: {e.strerror or e}") from e

    def _path(self, name: str) -> Path:
        # `MARK` permits no further slash, so this cannot lead out of the folder.
        return self._scope.write_dir / FOLDER / Path(name).name


def _clean(name: str) -> str:
    # Square brackets would end the mark in the message, see `ATTACHED` in app.js.
    name = re.sub(r"[\x00-\x1f\x7f\[\]/\\]+", "_", name).strip()
    if name in ("", ".", ".."):
        return "datei"
    suffix = Path(name).suffix[:20]
    stem = name.removesuffix(suffix).encode()[: MAX_NAME_BYTES - len(suffix.encode())]
    return stem.decode(errors="ignore") + suffix


def _create(path: Path) -> tuple[Path, BufferedWriter]:
    """A new file, with a number in its name if there already is one."""
    number = 1
    candidate = path
    while True:
        try:
            return candidate, candidate.open("xb")
        except FileExistsError:
            number += 1
            candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
