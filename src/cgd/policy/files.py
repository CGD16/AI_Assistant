"""Which files the assistant may touch. Everything not allowed here is refused."""

import re
from collections.abc import Iterable
from pathlib import Path

from cgd.domain.models import Action, Decision, Risk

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
HARMLESS = re.compile(r"\.env\.(example|sample|template|dist)", re.IGNORECASE)


def is_secret(path: Path) -> bool:
    if any(part.lower() in SECRET_DIRS for part in path.parts):
        return True
    return any(SECRET_FILES.fullmatch(part) and not HARMLESS.fullmatch(part) for part in path.parts)


class FileScope:
    def __init__(self, read_dirs: Iterable[Path], write_dir: Path, private_dir: Path):
        self.write_dir = resolve(write_dir)
        self.read_dirs = tuple(dict.fromkeys((*map(resolve, read_dirs), self.write_dir)))
        self._private = resolve(private_dir)

    def refusal(self, path: Path, *, write: bool = False) -> str | None:
        """Why access is refused, or None. The path must have been resolved before."""
        # Names above a permitted directory do not matter: the user chose that directory.
        inner = [path.relative_to(d) for d in self.read_dirs if path.is_relative_to(d)]
        if any(map(is_secret, inner)) or path.is_relative_to(self._private):
            return f"{display(path)} ist geschützt (Zugangsdaten oder private Daten)."
        allowed = (self.write_dir,) if write else self.read_dirs
        if not any(path.is_relative_to(root) for root in allowed):
            kind = "Ändern" if write else "Lesen"
            places = ", ".join(map(display, allowed))
            return f"{display(path)} liegt außerhalb der Ordner zum {kind}: {places}"
        if write and path == self.write_dir:
            return "Der Arbeitsordner selbst darf nicht ersetzt oder verschoben werden."
        return None


class FilePolicy:
    """Reading in scope is allowed, reversible changes need approval, the rest is refused."""

    def __init__(self, scope: FileScope):
        self._scope = scope

    def decide(self, action: Action) -> Decision:
        for paths, write in ((action.reads, False), (action.writes, True)):
            for path in paths:
                if reason := self._scope.refusal(path, write=write):
                    return Decision("deny", reason)
        match action.risk:
            case Risk.READ if not action.writes:
                return Decision("allow")
            case Risk.REVERSIBLE if action.writes:
                return Decision("ask")
            case _:
                return Decision("deny", "Diese Art von Aktion ist nicht freigeschaltet.")


def resolve(path: Path) -> Path:
    """The real location: absolute, without `..` and with symbolic links followed."""
    return path.expanduser().resolve()


def display(path: Path) -> str:
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)
