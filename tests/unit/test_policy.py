from pathlib import Path

import pytest

from cgd.domain.models import Action, Decision, Exposure, Risk, ToolCall
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope, is_secret
from cgd.policy.web import canonical, refusal, urls_in

CALL = ToolCall("x", {})
DOCS, WORK, DATA = Path("/h/Documents"), Path("/h/work"), Path("/h/Documents/cgd-data")
POLICY = AssistantPolicy(FileScope([DOCS], WORK, DATA))


def outcome(risk: Risk, reads: tuple[Path, ...] = (), writes: tuple[Path, ...] = ()) -> str:
    return POLICY.decide(Action(CALL, risk, "", reads=reads, writes=writes), Exposure()).outcome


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


# Internet

PRIVATE, WEB = Exposure(private=True), Exposure(web=True)


def web(exposure: Exposure, *, query: str = "", url: str = "") -> Decision:
    return POLICY.decide(Action(CALL, Risk.READ, "", query=query, url=url), exposure)


def test_searching_asks_once_files_were_read():
    assert web(Exposure(), query="wetter").outcome == "allow"
    assert web(WEB, query="wetter").outcome == "allow"
    decision = web(PRIVATE, query="wetter")
    assert (decision.outcome, decision.grantable) == ("ask", True)


@pytest.mark.parametrize("seen", [Exposure(), PRIVATE, WEB, Exposure(private=True, web=True)])
def test_only_known_addresses_load_without_asking(seen: Exposure):
    seen = Exposure(
        seen.private, seen.web, ("https://a.example/x?y=1",), ("Was steht auf www.heise.de/news?",)
    )
    assert web(seen, url="https://a.example/x?y=1").outcome == "allow"
    assert web(seen, url="https://heise.de/news/").outcome == "allow"
    for url in ("https://a.example/x?y=2", "https://a.example/", "https://heise.de/news?d=geheim"):
        decision = web(seen, url=url)
        assert (decision.outcome, decision.grantable) == ("ask", False)


def test_changes_after_web_content_are_approved_one_by_one():
    change = Action(CALL, Risk.REVERSIBLE, "", writes=(WORK / "a",))
    assert POLICY.decide(change, PRIVATE) == Decision("ask")
    decision = POLICY.decide(change, WEB)
    assert (decision.outcome, decision.grantable) == ("ask", False)
    assert "Internet" in decision.reason


def test_an_action_is_either_local_or_on_the_web():
    mixed = Action(CALL, Risk.READ, "", reads=(DOCS / "a",), query="x")
    assert POLICY.decide(mixed, Exposure()).outcome == "deny"
    assert web(Exposure(), query="x", url="https://a.example").outcome == "deny"
    assert POLICY.decide(Action(CALL, Risk.READ, ""), Exposure()).outcome == "deny"


@pytest.mark.parametrize(
    "url",
    ["ftp://a.example/", "file:///etc/passwd", "https://", "https://u:p@a.example/",
     "https://a.example@b.example/", "http://a.example:8080/", "http://a.example:x/",
     "http://127.0.0.1/", "http://192.168.1.1/", "http://10.0.0.5/", "http://169.254.169.254/",
     "http://100.64.0.1/", "http://0.0.0.0/", "http://224.0.0.1/", "http://[::1]/",
     "http://[fe80::1]/", "http://[fd00::1]/", "http://[::ffff:127.0.0.1]/",
     "http://[64:ff9b::7f00:1]/", "http://[2002:7f00:1::]/", "https://a.example/a b",
     "https://a.example\\@b.example/", "javascript:alert(1)"],
)  # fmt: skip
def test_refused_addresses(url: str):
    assert refusal(url)
    known = Exposure(links=(url,), questions=(url,))
    assert web(known, url=url).outcome == "deny"


def test_ordinary_addresses_are_not_refused():
    for url in ("https://a.example/x?y=1#z", "http://a.example:80", "https://1.1.1.1/"):
        assert refusal(url) is None


def test_addresses_in_questions():
    text = "Lies https://a.example/x_(y). Und heise.de, (www.b.example/c) oder „https://c.example/?q=1“!"
    assert [canonical(u) for u in urls_in(text)] == [
        "a.example/x_(y)", "heise.de", "b.example/c", "c.example?q=1",
    ]  # fmt: skip
    assert list(urls_in("Schreib an anna@firma.de")) == []


def test_applications_need_approval_and_only_get_readable_files():
    def start(*reads: Path, exposure: Exposure = Exposure()) -> Decision:  # noqa: B008
        return POLICY.decide(
            Action(CALL, Risk.REVERSIBLE, "", reads=reads, app=Path("x")), exposure
        )

    assert start() == start(DOCS / "a.pdf") == Decision("ask")
    assert not start(exposure=WEB).grantable
    assert start(Path("/etc/passwd")).outcome == start(DOCS / ".env").outcome == "deny"
    # An application must never hide behind a call that is allowed without asking.
    for action in (
        Action(CALL, Risk.READ, "", reads=(DOCS / "a",), app=Path("x")),
        Action(CALL, Risk.READ, "", query="x", app=Path("x")),
    ):
        assert POLICY.decide(action, Exposure()).outcome == "deny"
