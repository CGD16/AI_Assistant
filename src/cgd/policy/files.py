"""Which files the assistant may touch. Everything not allowed here is refused."""

import re
from collections.abc import Iterable
from pathlib import Path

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
FOLDER_NAMES = {"dokumente": "documents", "heruntergeladenes": "downloads", "projects": "projekte"}
# Shown or edited, but never executed by opening them.
PASSIVE = frozenset({"", ".md", ".txt", ".csv", ".docx", ".odt", ".pdf"})
HARMLESS = re.compile(r"\.env\.(example|sample|template|dist)", re.IGNORECASE)


def is_secret(path: Path) -> bool:
    if any(part.lower() in SECRET_DIRS for part in path.parts):
        return True
    return any(SECRET_FILES.fullmatch(part) and not HARMLESS.fullmatch(part) for part in path.parts)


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
        # Names above a permitted directory do not matter: the user chose that directory.
        inner = [path.relative_to(d) for d in self.read_dirs if path.is_relative_to(d)]
        if any(map(is_secret, inner)) or path.is_relative_to(self.private_dir):
            return f"{display(path)} ist geschützt (Zugangsdaten oder private Daten)."
        allowed = self.write_dirs if write else self.read_dirs
        if not any(path.is_relative_to(root) for root in allowed):
            kind = "Ändern" if write else "Lesen"
            places = ", ".join(map(display, allowed))
            return f"{display(path)} liegt außerhalb der Ordner zum {kind}: {places}"
        if write and any(
            d.is_relative_to(path) for d in (*self.read_dirs, *self.write_dirs, self.private_dir)
        ):
            return f"{display(path)} selbst darf nicht ersetzt, verschoben oder gelöscht werden."
        return None


def resolve(path: Path) -> Path:
    """The real location: absolute, without `..` and with symbolic links followed."""
    return path.expanduser().resolve()


def display(path: Path) -> str:
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
