from pathlib import Path

import pytest

from cgd.domain.models import Action, Risk, ToolCall
from cgd.policy.files import FilePolicy, FileScope, is_secret

CALL = ToolCall("x", {})
DOCS, WORK, DATA = Path("/h/Documents"), Path("/h/work"), Path("/h/Documents/cgd-data")
POLICY = FilePolicy(FileScope([DOCS], WORK, DATA))


def outcome(risk: Risk, reads: tuple[Path, ...] = (), writes: tuple[Path, ...] = ()) -> str:
    return POLICY.decide(Action(CALL, risk, "", reads=reads, writes=writes)).outcome


@pytest.mark.parametrize(
    ("path", "read", "write"),
    [
        (DOCS / "a.txt", "allow", "deny"),
        (DOCS, "allow", "deny"),
        (WORK / "a.txt", "allow", "ask"),
        (WORK, "allow", "deny"),
        (DATA / "cgd.db", "deny", "deny"),
        (Path("/h/Documents-geheim/a.txt"), "deny", "deny"),
        (Path("/etc/passwd"), "deny", "deny"),
        (Path("/h"), "deny", "deny"),
        (WORK / ".ssh" / "config", "deny", "deny"),
        (DOCS / "projekt" / ".env", "deny", "deny"),
    ],
)
def test_places(path: Path, read: str, write: str):
    assert outcome(Risk.READ, reads=(path,)) == read
    assert outcome(Risk.REVERSIBLE, writes=(path,)) == write


@pytest.mark.parametrize("risk", [r for r in Risk if r > Risk.REVERSIBLE])
def test_higher_risks_are_refused_even_in_the_working_directory(risk: Risk):
    assert outcome(risk, writes=(WORK / "a",)) == "deny"


def test_a_change_cannot_pass_as_reading_and_every_path_counts():
    assert outcome(Risk.READ, writes=(WORK / "a",)) == "deny"
    assert outcome(Risk.REVERSIBLE, reads=(Path("/etc/passwd"),), writes=(WORK / "a",)) == "deny"
    assert outcome(Risk.REVERSIBLE, writes=(WORK / "a", DOCS / "b")) == "deny"


@pytest.mark.parametrize(
    "name",
    [".env", ".env.local", "prod.env", "id_rsa", "id_ed25519.pub", "server.PEM", "tls.key",
     "Passwörter.txt", "passwords.csv", "credentials.json", "aws_credentials", "client_secret.json",
     "vault.kdbx", ".netrc", ".bash_history", ".git/config", ".SSH/known_hosts", "token",
     "secrets/notiz.txt", "service-account-prod.json"],
)  # fmt: skip
def test_secrets(name: str):
    assert is_secret(DOCS / name)


@pytest.mark.parametrize(
    "name",
    [".env.example", "environment.yml", "keynote.txt", "monkey.py", "tokenizer.py", ".gitignore",
     "passwortregeln-artikel.md", "secretary.txt", "Rechnung.pdf"],
)  # fmt: skip
def test_harmless_names(name: str):
    assert not is_secret(DOCS / name)
