from pathlib import Path
from typing import Any

import pytest

from cgd.domain.models import Action, Control, Decision, Exposure, Risk, ToolCall
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope, is_secret
from cgd.policy.plugins import Plugins
from cgd.policy.web import canonical, refusal, urls_in

CALL = ToolCall("x", {})
DOCS, WORK, DATA = Path("/h/Documents"), Path("/h/work"), Path("/h/Documents/cgd-data")
NOTES = DOCS / "notizen"
POLICY = AssistantPolicy(
    FileScope([DOCS], WORK, DATA, [NOTES, Path("/h/fremd")]), Plugins(Path("/h/plugins"))
)


def outcome(risk: Risk, reads: tuple[Path, ...] = (), writes: tuple[Path, ...] = ()) -> str:
    return POLICY.decide(Action(CALL, risk, "", reads=reads, writes=writes), Exposure()).outcome


@pytest.mark.parametrize(
    ("path", "read", "write"),
    [
        (DOCS / "a.txt", "allow", "deny"),
        (DOCS, "allow", "deny"),
        (WORK / "a.txt", "allow", "allow"),
        (NOTES / "a.txt", "allow", "allow"),
        (NOTES, "allow", "deny"),
        (NOTES / ".git" / "config", "deny", "deny"),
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
def test_higher_risks_never_run_at_once_in_the_working_directory(risk: Risk):
    # Deleting always asks, everything above is not possible.
    expected = "ask" if risk is Risk.DESTRUCTIVE else "deny"
    assert outcome(risk, writes=(WORK / "a",)) == expected
    assert outcome(risk, writes=(DOCS / "a",)) == "deny"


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
    def change(
        name: str, exposure: Exposure, creates: bool = False, replaces: bool = False
    ) -> Decision:
        action = Action(
            CALL, Risk.REVERSIBLE, "", writes=(WORK / name,), creates=creates, replaces=replaces
        )
        return POLICY.decide(action, exposure)

    assert change("a.py", PRIVATE, creates=True).outcome == "allow"
    assert change("a.md", PRIVATE, replaces=True) == Decision("ask")
    assert change("a.md", WEB, creates=True).outcome == "allow"  # saving what was found
    for decision in (
        change("a.py", WEB, creates=True),
        change("a.md", WEB, replaces=True),
        change("a.md", WEB),  # moving
    ):
        assert (decision.outcome, decision.grantable) == ("ask", False)
        assert "Internet" in decision.reason


def test_commands_always_ask_and_hide_nothing():
    command = Action(CALL, Risk.DESTRUCTIVE, "", command="ls")
    decision = POLICY.decide(command, Exposure())
    assert (decision.outcome, decision.grantable) == ("ask", False)
    for risk in (Risk.READ, Risk.REVERSIBLE):
        assert POLICY.decide(Action(CALL, risk, "", command="ls"), Exposure()).outcome == "deny"
    for hidden in (
        Action(CALL, Risk.READ, "", inspects=True, command="ls"),
        Action(CALL, Risk.DESTRUCTIVE, "", writes=(WORK / "a",), command="ls"),
        Action(CALL, Risk.READ, "", inspects=True, query="x"),
        Action(CALL, Risk.REVERSIBLE, "", inspects=True),
    ):
        assert POLICY.decide(hidden, Exposure()).outcome == "deny"
    assert POLICY.decide(Action(CALL, Risk.READ, "", inspects=True), WEB).outcome == "allow"


def test_folders_that_are_permitted_cannot_be_removed_from_above():
    scope = FileScope([Path("/h/a")], Path("/h/a/b/work"), Path("/h/a/c/data"), [Path("/h/a")])
    for path in ("/h/a", "/h/a/b", "/h/a/b/work", "/h/a/c"):
        assert scope.refusal(Path(path), write=True)
    assert scope.refusal(Path("/h/a/d"), write=True) is None


def test_folders_may_be_named_without_their_place(tmp_path: Path):
    docs, work = tmp_path / "Documents", tmp_path / "arbeit"
    docs.mkdir()
    work.mkdir()
    scope = FileScope([docs], work, tmp_path / "data")
    assert scope.locate("Dokumente/a.md") == scope.locate("documents/a.md") == docs / "a.md"
    assert scope.locate("arbeit/a.md") == scope.locate("a.md") == work / "a.md"
    assert scope.locate("neu/a.md") == work / "neu/a.md"
    assert scope.locate("../x") == tmp_path / "x"
    (work / "Dokumente").mkdir()
    assert scope.locate("Dokumente/a.md") == work / "Dokumente/a.md"


@pytest.mark.parametrize(
    ("question", "url", "expected"),
    [
        ("Öffne YouTube", "https://www.youtube.com", "allow"),
        ("Mach heise.de auf", "https://heise.de/", "allow"),
        ("Öffne YouTube", "https://www.youtube.com/watch?v=geheim", "ask"),
        ("Öffne YouTube", "https://geheim.youtube.com/", "ask"),
        ("Öffne YouTube", "https://andere.example/", "ask"),
        ("Öffne YouTube", "http://192.168.1.1/", "deny"),
    ],
)
def test_opening_web_pages(question: str, url: str, expected: str):
    page = Action(CALL, Risk.REVERSIBLE, "", url=url, app=Path("open"))
    assert POLICY.decide(page, Exposure(questions=(question,))).outcome == expected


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


def test_applications_start_at_once_and_only_get_readable_files():
    def start(*reads: Path, exposure: Exposure = Exposure(), page: bool = False) -> Decision:  # noqa: B008
        return POLICY.decide(
            Action(CALL, Risk.REVERSIBLE, "", reads=reads, app=Path("x"), is_active=page), exposure
        )

    assert start() == start(DOCS / "a.pdf") == start(exposure=WEB) == Decision("allow")
    # Its scripts could send away what was read before.
    assert start(DOCS / "a.html", page=True).outcome == "allow"
    assert start(DOCS / "a.html", page=True, exposure=WEB).outcome == "ask"
    assert start(DOCS / "a.html", page=True, exposure=PRIVATE).outcome == "ask"
    assert start(Path("/etc/passwd")).outcome == start(DOCS / ".env").outcome == "deny"
    # An application must never hide behind a call that is allowed without asking.
    for action in (
        Action(CALL, Risk.READ, "", reads=(DOCS / "a",), app=Path("x")),
        Action(CALL, Risk.READ, "", query="x", app=Path("x")),
    ):
        assert POLICY.decide(action, Exposure()).outcome == "deny"


def test_what_is_critical():
    def is_critical(risk: Risk, *writes: Path, exposure: Exposure = WEB, **more: Any) -> bool:
        action = Action(CALL, risk, "", writes=writes, **more)
        return POLICY.decide(action, exposure).is_critical

    assert not is_critical(Risk.REVERSIBLE, WORK / "a", replaces=True)
    assert is_critical(Risk.DESTRUCTIVE, WORK / "a")
    assert is_critical(Risk.DESTRUCTIVE, command="ls")
    assert is_critical(Risk.DESTRUCTIVE, forgets="etwas")
    assert is_critical(Risk.REVERSIBLE, *(WORK / str(i) for i in range(11)))
    knows = Exposure(sensitive=True)
    assert is_critical(Risk.REVERSIBLE, WORK / "a", replaces=True, exposure=knows)


@pytest.mark.parametrize(
    ("wanted", "is_critical", "is_blind"),
    [
        (Control("click", text="Weiter"), False, True),
        (Control("click", text="100 Konversationen ausgewählt"), True, True),
        (Control("click", text="Alle auswählen"), True, True),
        (Control("click", "Firefox", text="Senden"), True, False),
        (Control("click", "Firefox", text="Löschen"), True, False),
        (Control("text", text="Hallo"), False, True),
        (Control("look"), False, True),
        (Control("keys", "Firefox", text="delete"), True, False),
        (Control("keys", "Firefox", text="ctrl+w"), False, False),
        (Control("close", "Firefox"), False, False),
        (Control("secret", "Firefox", is_password=True), True, False),
    ],
)
@pytest.mark.parametrize("was_interrupted", [False, True])
def test_what_is_critical_on_the_screen(
    tmp_path: Path, wanted: Control, is_critical: bool, is_blind: bool, was_interrupted: bool
):
    plugins = Plugins(tmp_path / "plugins")
    plugins.turn("control", True)
    policy = AssistantPolicy(FileScope([DOCS], WORK, DATA), plugins)
    risk = Risk.DESTRUCTIVE if wanted.kind == "close" else Risk.REVERSIBLE
    exposure = Exposure(was_interrupted=was_interrupted)
    decision = policy.decide(Action(CALL, risk, "", control=wanted), exposure)
    assert decision.outcome == "ask"
    assert (decision.is_critical, decision.is_blind) == (is_critical, is_blind)
