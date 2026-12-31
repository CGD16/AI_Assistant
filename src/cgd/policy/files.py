"""Which files the assistant may touch. Everything not allowed here is refused."""

import copy
import re
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path

from cgd.domain.errors import ToolError
from cgd.domain.forbidden import HARMLESS, is_env, is_forbidden
from cgd.domain.grants import Grant

# Compared in lower case with every part of a path.
SECRET_DIRS = frozenset(
    {
        ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".git", ".config", ".local",
        ".mozilla", ".thunderbird", ".password-store", ".pki", "keyrings", ".ollama", ".claude",
    }
)  # fmt: skip
SECRET_FILES = re.compile(
    r"""
    \.env(\..+)? | .+\.env | \.envrc
    | \.netrc | \.npmrc | \.pypirc | \.git-credentials | \.pgpass | \.htpasswd | \..*_history
    | id_(rsa|dsa|ecdsa|ed25519)(_sk)?(\..+)?
    | .+\.(pem|key|p12|pfx|jks|keystore|kdbx?|gpg|asc|ovpn|agekey)
    | (.*[-_.])?(credentials?|secrets?|passwords?|passwort|passwörter|kennwörter)([-_.].*)?
    | service[-_]account.*\.json
    | (cookies|logins|login\ data|key[34]\.db|token)(\..+)?
    """,
    re.VERBOSE | re.IGNORECASE,
)
FOLDER_NAMES = {
    "desktop": "desktop", "schreibtisch": "desktop", "dokumente": "documents",
    "heruntergeladenes": "downloads", "projects": "projekte", "musik": "music",
    "bilder": "pictures", "fotos": "pictures", "öffentlich": "public", "vorlagen": "templates",
}  # fmt: skip


def is_secret(path: Path) -> bool:
    return any(map(is_secret_name, path.parts))


@lru_cache(maxsize=100_000)
def is_secret_name(name: str) -> bool:
    if name.lower() in SECRET_DIRS:
        return True
    return bool(SECRET_FILES.fullmatch(name)) and not HARMLESS.fullmatch(name)


class FileScope:
    def __init__(
        self,
        read_dirs: Iterable[Path],
        write_dir: Path,
        private_dir: Path,
        write_dirs: Iterable[Path] = (),
    ):
        self.write_dir = resolve(write_dir)
        self.read_dirs = tuple(dict.fromkeys((*map(resolve, read_dirs), self.write_dir)))
        # Whoever narrows down what may be read does not expect more to be writable.
        inside = [d for d in map(resolve, write_dirs) if any(map(d.is_relative_to, self.read_dirs))]
        self.write_dirs = tuple(dict.fromkeys((self.write_dir, *inside)))
        self.private_dir = resolve(private_dir)
        self._grant: Grant | None = None

    def opened(self, grant: Grant | None) -> "FileScope":
        """The same places, with the protected files that the user has opened for the session."""
        scope = copy.copy(self)
        scope._grant = grant
        return scope

    @property
    def project_folder(self) -> Path | None:
        return self._grant.project if self._grant else None

    def is_protected(self, path: Path) -> bool:
        """Whether credentials are to be expected there, with or without a grant."""
        return any(map(is_secret, self._inner(path)))

    def is_forbidden(self, path: Path) -> bool:
        """Whether it belongs to SSH, which no grant opens, or is an `.env` file, which only a
        grant for its project opens."""
        if is_env(path.name) and self._is_in_project(path):
            return False
        return any(is_forbidden(part) for inner in self._inner(path) for part in inner.parts)

    def _is_in_project(self, path: Path) -> bool:
        """Folders of programs and other forbidden places in a project stay closed."""
        project = self._grant.project if self._grant else None
        if project is None or not path.is_relative_to(project):
            return False
        *folders, name = path.relative_to(project).parts or ("",)
        if any(p.lower() in SECRET_DIRS or is_forbidden(p) for p in folders):
            return False
        return name.lower() not in SECRET_DIRS and (is_env(name) or not is_forbidden(name))

    def is_masked(self, path: Path) -> bool:
        """Whether it is only open for the project, so that its values must not be shown."""
        is_readable = self._grant is not None and self._grant.covers(path.name)
        return self.is_protected(path) and self._is_in_project(path) and not is_readable

    def project(self, text: str) -> Path:
        """A folder in which the user lets the assistant work on its own."""
        path = self.locate(text)
        if not path.is_dir():
            raise ToolError(f"{display(path)} ist kein Ordner, den es gibt.")
        if path == resolve(Path.home()) or path == Path("/"):
            raise ToolError("Der ganze persönliche Ordner ist zu viel. Wähle einen Projektordner.")
        is_closed = self.is_protected(path) or self.is_hidden(path) or self.is_forbidden(path)
        is_own = path.is_relative_to(self.private_dir) or self.private_dir.is_relative_to(path)
        if is_closed or is_own or not any(map(path.is_relative_to, self.write_dirs)):
            raise ToolError(f"In {display(path)} darf CGD nichts ändern.")
        return path

    def _inner(self, path: Path) -> list[Path]:
        """Names above a permitted directory do not matter: the user chose that directory."""
        return [path.relative_to(d) for d in self.read_dirs if path.is_relative_to(d)]

    def is_hidden(self, path: Path) -> bool:
        """Whether it belongs to the hidden entries of the home directory: SSH keys, browser data
        and the settings of programs. No grant opens them, only a permitted folder of its own."""
        home = resolve(Path.home())
        roots = [d for d in self.read_dirs if path.is_relative_to(d)]
        return bool(roots) and all(
            d == home and path != d and path.relative_to(d).parts[0].startswith(".") for d in roots
        )

    def _is_opened(self, path: Path, *, write: bool) -> bool:
        if self._is_in_project(path):
            return True
        if self._grant is None or not self._grant.covers(path.name):
            return False
        # Such folders also contain what programs execute, for example the hooks of Git.
        is_system = any(p.lower() in SECRET_DIRS for i in self._inner(path) for p in i.parts)
        return not write or (self._grant.can_change and not is_system)

    def locate(self, text: str) -> Path:
        """The place that is meant: relative to the working directory, or in a permitted folder
        that is named without the way to it, such as "Dokumente/brief.md"."""
        path = self.write_dir / Path(text).expanduser()
        for start in (self.write_dir, Path.home()):
            if path.is_relative_to(start) and path != start:
                first, *rest = path.relative_to(start).parts
                if not (start / first).exists():
                    name = FOLDER_NAMES.get(first.lower(), first.lower())
                    for folder in (self.write_dir, *self.read_dirs):
                        if folder.name.lower() == name:
                            return resolve(folder.joinpath(*rest))
        return resolve(path)

    def refusal(self, path: Path, *, write: bool = False) -> str | None:
        """Why access is refused, or None. The path must have been resolved before."""
        if self.is_forbidden(path):
            if is_env(path.name):
                return (
                    f"{display(path)} ist verboten. Eine .env-Datei kann nur der Nutzer öffnen, "
                    "mit dem Knopf „Projekt freigeben“ für ihren Ordner."
                )
            return f"{display(path)} ist verboten: SSH-Schlüssel bleiben immer zu."
        is_closed = self.is_protected(path) and not self._is_opened(path, write=write)
        if is_closed or self.is_hidden(path) or path.is_relative_to(self.private_dir):
            return f"{display(path)} ist geschützt (Zugangsdaten oder private Daten)."
        allowed = self.write_dirs if write else self.read_dirs
        if not any(path.is_relative_to(root) for root in allowed):
            kind = "Ändern" if write else "Lesen"
            places = ", ".join(map(display, outermost(allowed)))
            return f"{display(path)} liegt außerhalb der Ordner zum {kind}: {places}"
        if write and any(
            d.is_relative_to(path) for d in (*self.read_dirs, *self.write_dirs, self.private_dir)
        ):
            return f"{display(path)} selbst darf nicht ersetzt, verschoben oder gelöscht werden."
        return None

    def opens_below(self, root: Path) -> Callable[[str, str], bool]:
        """Tells for a folder and a name in it whether that may be read, if the folder itself may
        be read, is `root` or below it, and the entry is no link.

        The same answer as from `refusal`, but quick enough for hundreds of thousands of files.
        """
        is_usual = self._grant is None and not self.is_protected(root)
        # Only there, more than the name of the entry matters.
        special = {str(resolve(Path.home())), str(self.private_dir.parent)}

        def opens(folder: str, name: str) -> bool:
            if is_usual and folder not in special:
                return not is_secret_name(name)
            return self.refusal(Path(folder, name)) is None

        return opens


def resolve(path: Path) -> Path:
    """The real location: absolute, without `..` and with symbolic links followed."""
    return path.expanduser().resolve()


def outermost(folders: Iterable[Path]) -> list[Path]:
    """Without the folders that are inside another one of them."""
    folders = list(folders)
    return [f for f in folders if not any(f != o and f.is_relative_to(o) for o in folders)]


def display(path: Path) -> str:
    home = Path.home()
    if path == home:
        return "~"
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
