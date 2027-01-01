from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from cgd.config import Settings
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, Decision, Exposure, Risk, ToolCall
from cgd.domain.orders import dictates_message, orders_sending, orders_store
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope, is_secret, outermost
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
    [".env", ".env.local", "prod.env", "my.example.env", ".env.example.local",
     "id_rsa", "id_ed25519.pub", "server.PEM", "tls.key",
     "Passwörter.txt", "passwords.csv", "credentials.json", "aws_credentials", "client_secret.json",
     "vault.kdbx", ".netrc", ".bash_history", ".git/config", ".SSH/known_hosts", "token",
     "secrets/notiz.txt", "service-account-prod.json"],
)  # fmt: skip
def test_secrets(name: str):
    assert is_secret(DOCS / name)


@pytest.mark.parametrize(
    "name",
    [".env.example", ".example.env", "example.env", ".Sample.env",
     "environment.yml", "keynote.txt", "monkey.py", "tokenizer.py", ".gitignore",
     "passwortregeln-artikel.md", "secretary.txt", "Rechnung.pdf"],
)  # fmt: skip
def test_harmless_names(name: str):
    assert not is_secret(DOCS / name)


# Internet

PRIVATE, WEB = Exposure(private=True), Exposure(web=True)


def web(exposure: Exposure, *, query: str = "", url: str = "") -> Decision:
    return POLICY.decide(Action(CALL, Risk.READ, "", query=query, url=url), exposure)


def test_searching_asks_only_with_sensitive_data():
    for seen in (Exposure(), WEB, PRIVATE):
        assert web(seen, query="wetter").outcome == "allow"
    decision = web(Exposure(sensitive=True), query="wetter")
    assert (decision.outcome, decision.grantable) == ("ask", False)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        *(("https://a.example/x?y=1", "allow"), ("https://heise.de/news/", "allow")),
        ("https://heise.de/news?d=1", "allow"),  # the user has named the site
        *(
            ("https://b.example/", "allow"),
            ("https://b.example/ein-ganz-normaler-artikel", "allow"),
        ),
        *(("https://www.google.com/search?q=wetter", "allow"), ("https://b.example/?d=x", "ask")),
        ("https://b.example/aGFsbG8gd2VsdCBkYXMgaXN0IGdlaGVpbQ", "ask"),
        *(("https://google.com.b.example/?q=x", "ask"), ("https://evilgoogle.com/?q=x", "ask")),
    ],
)
def test_after_web_pages_addresses_that_could_reveal_something_ask(url: str, expected: str):
    seen = Exposure(
        web=True,
        links=("https://a.example/x?y=1",),
        questions=("Was steht auf www.heise.de/news?",),
    )
    decision = web(seen, url=url)
    assert decision.outcome == expected and (expected == "allow" or not decision.grantable)
    # Without a page, there is nobody who could have asked for it.
    assert web(PRIVATE, url=url).outcome == "allow"
    knows = Exposure(sensitive=True, links=seen.links, questions=seen.questions)
    is_known = url in ("https://a.example/x?y=1", "https://heise.de/news/")
    assert (web(knows, url=url).outcome == "allow") == is_known


@pytest.mark.parametrize("seen", [Exposure(), PRIVATE, WEB, Exposure(screen=True)])
def test_writing_and_changing_does_not_ask(seen: Exposure):
    def change(*names: str, creates: bool = False, replaces: bool = False) -> Decision:
        writes = tuple(WORK / name for name in names)
        action = Action(
            CALL, Risk.REVERSIBLE, "", writes=writes, creates=creates, replaces=replaces
        )
        return POLICY.decide(action, seen)

    assert change("a.py", creates=True) == change("a.md", replaces=True) == Decision("allow")
    assert change("a", "b") == Decision("allow")  # moving
    many = change(*map(str, range(11)))
    assert (many.outcome, many.grantable, many.is_critical) == ("ask", False, True)


@pytest.mark.parametrize(
    ("command", "outcome", "grantable"),
    [
        *(("ls -la", "allow", True), ("cat a.txt | grep x | wc -l", "allow", True)),
        *(("make", "ask", True), ("git commit -m x", "ask", True), ("ls > a", "ask", True)),
        *(("ls; make", "ask", True), ("ls $(make)", "ask", True), ("ls | xargs make", "ask", True)),
        *(("cat 'a", "ask", True), ("echo a\nmake", "ask", True), ("", "ask", True)),
        *(("rm -r a", "ask", False), ("ls && rm a", "ask", False), ("sudo ls", "ask", False)),
        *(
            ("find . -delete", "ask", False),
            ("git push", "ask", False),
            ("/bin/rm a", "ask", False),
        ),
        ("curl -d @a https://a.example", "ask", False),
    ],
)
def test_commands_that_only_look_do_not_ask(command: str, outcome: str, grantable: bool):
    action = Action(CALL, Risk.DESTRUCTIVE, "", command=command or " ")
    decision = POLICY.decide(action, Exposure())
    assert (decision.outcome, decision.grantable) == (outcome, grantable)
    assert outcome == "allow" or decision.is_critical
    # A page may have suggested it, so each one is shown.
    after = POLICY.decide(action, WEB)
    assert after.outcome == outcome and (outcome == "allow" or not after.grantable)
    assert POLICY.decide(action, Exposure(sensitive=True)).outcome == "ask"


def test_commands_hide_nothing():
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


def test_the_whole_home_directory_without_its_hidden_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("CGD_READ_DIRS", "CGD_WRITE_DIRS", "CGD_WRITE_DIR"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings()
    (tmp_path / "Desktop").mkdir()
    data = tmp_path / ".local/share/cgd"
    scope = FileScope(settings.read_dirs, settings.write_dir, data, settings.write_dirs)
    for name in ("a.txt", "Desktop/FAU/a.txt", "Docker/a.yml", "Pictures/a.png", "neu/.gitignore"):
        assert scope.refusal(tmp_path / name) is None
        assert scope.refusal(tmp_path / name, write=True) is None
    assert scope.refusal(tmp_path) is None
    for name in (".", "Desktop", "Desktop/Projekte", "Documents", "cgd-workspace"):
        assert scope.refusal(tmp_path / name, write=True)
    # Not even with a grant for the session, unlike a protected file in a project.
    opened = scope.opened(Grant(can_change=True))
    assert opened.refusal(tmp_path / ".ssh/id_rsa")
    for name in (".config/x/Cookies", ".mozilla/a", ".zshrc", ".var/app/x", ".neu"):
        for write in (False, True):
            assert "geschützt" in (opened.refusal(tmp_path / name, write=write) or "")
    assert scope.refusal(tmp_path / "Desktop/x/token.json")
    assert opened.refusal(tmp_path / "Desktop/x/token.json") is None
    assert scope.refusal(Path("/etc/passwd"))
    assert scope.locate("Schreibtisch/a.txt") == tmp_path / "Desktop/a.txt"
    assert outermost(scope.read_dirs) == [tmp_path]
    # A hidden folder that the user has named is open.
    named = FileScope([tmp_path, tmp_path / ".notizen"], settings.write_dir, data)
    assert named.refusal(tmp_path / ".notizen/a.md") is None


@pytest.mark.parametrize(
    ("question", "url", "expected"),
    [
        ("Öffne YouTube", "https://www.youtube.com", "allow"),
        ("Mach heise.de auf", "https://heise.de/", "allow"),
        ("Öffne YouTube", "https://www.youtube.com/watch?v=x", "allow"),
        ("Öffne Gmail", "https://mail.google.com/mail/u/0/", "allow"),
        ("Öffne YouTube", "https://andere.example/?d=geheim", "ask"),
        ("Öffne YouTube", "http://192.168.1.1/", "deny"),
    ],
)
def test_opening_web_pages(question: str, url: str, expected: str):
    page = Action(CALL, Risk.REVERSIBLE, "", url=url, app=Path("open"))
    assert POLICY.decide(page, Exposure(web=True, questions=(question,))).outcome == expected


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
    # A page may have suggested its scripts, which could send something away.
    assert start(DOCS / "a.html", page=True).outcome == "allow"
    assert start(DOCS / "a.html", page=True, exposure=WEB).outcome == "ask"
    assert start(DOCS / "a.html", page=True, exposure=PRIVATE).outcome == "allow"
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


@pytest.fixture
def screen(tmp_path: Path) -> AssistantPolicy:
    plugins = Plugins(tmp_path / "plugins")
    for plugin in ("control", "mail"):
        plugins.turn(plugin, True)
    return AssistantPolicy(FileScope([DOCS], WORK, DATA), plugins)


def on(policy: AssistantPolicy, wanted: Control, plugin: str = "", **seen: Any) -> Decision:
    risk = Risk.DESTRUCTIVE if wanted.kind == "close" else Risk.REVERSIBLE
    return policy.decide(Action(CALL, risk, "", control=wanted, plugin=plugin), Exposure(**seen))


@pytest.mark.parametrize(
    ("wanted", "plugin", "is_critical"),
    [
        (Control("click", "Firefox", text="Senden"), "browser", True),
        (Control("click", "Firefox", text="Löschen"), "browser", True),
        (Control("click", "Firefox", text="Jetzt kaufen"), "browser", True),
        (Control("click", "Firefox", text="100 Konversationen ausgewählt"), "browser", True),
        (Control("click", "Firefox", text="Alle archivieren"), "browser", True),
        (Control("click", text="Löschen"), "", True),
        (Control("keys", "Firefox", text="ctrl+enter"), "browser", True),
        (Control("keys", "Thunderbird", text="delete"), "mail", True),
        (Control("keys", "Dateien", text="shift+delete"), "files", True),
        (Control("keys", "Firefox", "WhatsApp – Firefox", "enter"), "browser", True),
        (Control("text", "Telegram", text="Hallo", enters=True), "apps", True),
        (Control("text", "VS Code", text="x = 1\nrm -r a"), "editor", True),
        (Control("text", text="sudo make"), "", True),
        (Control("text", "Terminal", text="ls"), "terminal", True),
        (Control("keys", "Terminal", text="enter"), "terminal", True),
        (Control("click", "Editor", text="Schließen", asks_to_save=True, loses=True), "", True),
        (Control("secret", "Firefox", is_password=True), "browser", True),
    ],
)
@pytest.mark.parametrize("was_interrupted", [False, True])
def test_what_cannot_be_taken_back_asks(
    screen: AssistantPolicy, wanted: Control, plugin: str, is_critical: bool, was_interrupted: bool
):
    decision = on(screen, wanted, plugin, was_interrupted=was_interrupted)
    assert (decision.outcome, decision.is_critical) == ("ask", is_critical)
    is_terminal = plugin == "terminal" and not was_interrupted
    assert decision.grantable == is_terminal


def test_closing_is_part_of_operating_programs(screen: AssistantPolicy, tmp_path: Path):
    for wanted, plugin in (
        (Control("close", "Firefox", "Wetter"), "browser"),
        (Control("keys", "Firefox", text="alt+f4"), "browser"),
        (Control("keys", "Terminal", text="alt+f4"), "terminal"),
    ):
        assert on(screen, wanted, plugin).outcome == "allow"
        assert on(screen, wanted, plugin, was_interrupted=True).outcome == "ask"
    for name, title in (("KeePassXC", ""), ("Firefox", "Online-Banking"), ("CGD", "CGD")):
        assert on(screen, Control("close", name, title)).outcome == "ask"
    off = AssistantPolicy(FileScope([DOCS], WORK, DATA), Plugins(tmp_path / "other"))
    assert on(off, Control("close", "Editor", needs_input=False)).outcome == "ask"


def test_nothing_unsaved_is_lost_unless_the_user_says_so(screen: AssistantPolicy):
    def decide(kind: Any, text: str, question: str = "Schließ den Editor", **more: Any) -> str:
        wanted = Control(kind, "Editor", text=text, asks_to_save=True, **more)
        return on(screen, wanted, questions=(question,)).outcome

    assert decide("click", "Speichern") == decide("click", "Abbrechen") == "allow"
    assert decide("keys", "escape") == "allow"
    for keys in ("enter", "space", "alt+n", "alt+f4", "ctrl+w"):
        assert decide("keys", keys) == "deny", keys
    assert decide("text", "x", enters=True) == "deny"
    order = "Schließ den Editor, ohne zu speichern"
    assert decide("click", "Verwerfen", loses=True) == "ask"
    assert decide("click", "Verwerfen", order, loses=True) == "allow"


KEYS = (
    *("ctrl+l", "ctrl+c", "ctrl+v", "ctrl+s", "ctrl+t", "ctrl+w", "ctrl+a", "ctrl+z", "ctrl+p"),
    *("ctrl+d", "tab", "enter", "escape", "delete", "backspace", "alt+left", "f5", "super+tab"),
)


@pytest.mark.parametrize(
    ("app", "assumed"), [("Firefox", ""), ("", "Firefox")], ids=["known", "assumed"]
)
@pytest.mark.parametrize("seen", [{}, {"private": True}, {"web": True}, {"screen": True}])
def test_operating_a_program_does_not_ask(
    screen: AssistantPolicy, app: str, assumed: str, seen: dict[str, Any]
):
    def outcome(kind: Any, text: str = "", enters: bool = False) -> str:
        wanted = Control(kind, app, text=text, enters=enters, assumed=assumed)
        return on(screen, wanted, "browser", **seen).outcome

    for keys in KEYS:
        assert outcome("keys", keys) == "allow", keys
    for label in ("Posteingang", "Alle akzeptieren", "Anmelden", "Antworten", "Alle auswählen"):
        assert outcome("click", label) == "allow", label
    for kind in ("look", "scroll", "switch"):
        assert outcome(kind) == "allow"
    assert outcome("text", "Hallo Anna, ich komme später.\nBis dann") == "allow"
    assert outcome("text", "wetter leipzig", enters=True) == "allow"
    assert outcome("text", "mail.google.com", enters=True) == "allow"


def test_an_address_typed_into_the_browser_is_judged_like_any_other(screen: AssistantPolicy):
    wanted = Control("text", "Firefox", text="https://b.example/?d=geheim", enters=True)
    assert on(screen, wanted, "browser", web=True).outcome == "ask"
    assert on(screen, wanted, "browser").outcome == "allow"


def test_an_unknown_window_is_one_question_for_everything(screen: AssistantPolicy):
    for kind, text in (("look", ""), ("click", "Weiter"), ("keys", "ctrl+l"), ("text", "Hallo")):
        decision = on(screen, Control(kind, text=text))  # type: ignore[arg-type]
        assert (decision.outcome, decision.grant) == ("ask", "control")
        assert decision.grantable and decision.is_blind and not decision.is_critical


def test_an_order_to_send_covers_one_message(screen: AssistantPolicy):
    button = Control("click", "Firefox", "Gmail – Firefox", "Senden")
    ordered = {"questions": ("Schreib Anna, dass ich später komme, und schick es ab.",)}
    assert on(screen, button, "browser", **ordered) == Decision("allow", sends=True)
    assert on(screen, button, "browser", **ordered, sent=1).outcome == "ask"
    assert (
        on(screen, button, "browser", questions=(*ordered["questions"], "Danke")).outcome == "ask"
    )
    assert on(screen, replace(button, text="Löschen"), "browser", **ordered).outcome == "ask"
    assert on(screen, replace(button, app="", window=""), "", **ordered).outcome == "ask"


def test_a_dictated_message_is_sent_in_a_messenger_without_a_question(screen: AssistantPolicy):
    said = {"questions": ("Schreib Anna auf WhatsApp: Ich komme später.",)}
    chat = Control("keys", "Firefox", "WhatsApp – Firefox", "enter")
    button = replace(chat, kind="click", text="Senden")
    typed = replace(chat, kind="text", text="Ich komme später.", enters=True)
    for wanted in (chat, button, typed):
        assert on(screen, wanted, "browser", **said) == Decision("allow", sends=True)
        assert on(screen, wanted, "browser", **said, sent=2).outcome == "allow"
        unsure = on(screen, wanted, "browser", **said, is_unsure=True)
        assert unsure.outcome == "deny" and "CHECK_CHAT" in unsure.reason
        assert on(screen, wanted, "browser", **said, sent=3).outcome == "ask"
        assert on(screen, wanted, "browser", questions=("Lies den Chat",)).outcome == "ask"
        assert on(screen, wanted, "browser", **said, was_interrupted=True).outcome == "ask"
    assert on(screen, typed, "browser", **said, sensitive=True).outcome == "ask"
    mail = replace(button, window="Gmail – Firefox")
    assert on(screen, mail, "browser", **said).outcome == "ask"
    assert on(screen, replace(button, text="Löschen"), "browser", **said).outcome == "ask"
    assert on(screen, replace(button, app="", window=""), "", **said).outcome == "ask"


@pytest.mark.parametrize(
    "said",
    [
        ("Schreib Anna auf WhatsApp: Ich komme später.",),
        ("Schreib Anna, dass ich nicht komme.",),
        ("Hey CGD, schreib Anna bitte auf WhatsApp ich komme erst später",),
        ("Öffne WhatsApp und schreib Tom: Bist du da?",),
        ("Frag Tom auf WhatsApp, ob er morgen Zeit hat.",),
        ("Kannst du Anna auf WhatsApp schreiben, dass ich später komme?",),
        ("Antworte ihm: Ja, passt.",),
        ("Schreib „Bin gleich da“ an Anna",),
        ("Text Anna that I'm late",),
        ("Schreib Anna: " + "Das ist ein langer Text. " * 40,),
        ("Schreib Anna auf WhatsApp", "Ich komme morgen nicht"),
        ("Schreib Anna auf WhatsApp", "Kommst du morgen?"),
        ("Schreib Anna eine nette Nachricht zum Geburtstag", "Ja, passt so"),
        ("Schreib Anna: Ich komme später.", "Ja, weiter"),
        ("Schreib Anna: Ich komme später.", "Fertig."),
    ],
)
def test_dictated_messages(said: tuple[str, ...]):
    assert dictates_message(said)


@pytest.mark.parametrize(
    "said",
    [
        (),
        ("",),
        ("Schreib Anna auf WhatsApp",),
        ("Schreib ihr eine Nachricht",),
        ("Schreib Anna eine nette Nachricht zum Geburtstag",),
        ("Schreib Anna: Ich komme später. Aber schick es noch nicht ab.",),
        ("Schreib Anna, dass ich später komme, und zeig es mir erst.",),
        ("Schreib einen Entwurf für Anna: Ich komme später",),
        ("Schreib Anna nicht, dass ich später komme.",),
        ("Wenn Tom schreibt, antworte ihm: Ja",),
        ("Schreib eine Mail an Anna: Ich komme später",),
        ("Schreib mir, was Anna will: Ich komme nicht mit",),
        ("Sag mir, ob Anna geschrieben hat",),
        ("Was hat Anna geschrieben?",),
        ("Fass das zusammen: Schreib Anna: Ich komme später",),
        ("Schreib Anna: Ich komme später.", "Was schreibt Tom?"),
        ("Schreib Anna auf WhatsApp", "Nein, vergiss es"),
        ("Schreib Anna auf WhatsApp", "Öffne lieber den Kalender"),
        ("Schreib Anna: Hallo, aber nicht abschicken", "Fertig"),
        ("Was ist neu?", "Ja"),
    ],
)
def test_no_dictated_message(said: tuple[str, ...]):
    assert not dictates_message(said)


def test_without_a_title_the_question_names_the_messenger(screen: AssistantPolicy):
    wanted = Control("text", text="Hallo", enters=True, assumed="Firefox")
    assert on(screen, wanted, "browser", questions=("Schreib Anna auf WhatsApp",)).outcome == "ask"
    assert on(screen, wanted, "browser", questions=("Such das Wetter",)).outcome == "allow"


def test_secrets_stay_closed_whatever_is_permitted(screen: AssistantPolicy):
    for wanted in (
        Control("look", "KeePassXC"),
        Control("text", assumed="KeePassXC", text="Hallo"),
        Control("text", "Firefox", text="Passwort: hunter2hunter2"),
        Control("text", "Firefox", text="Hallo", is_password=True),
        Control("keys", "gnome-shell", text="enter"),
    ):
        assert on(screen, wanted, "browser").outcome == "deny"
    text = Control("text", "Firefox", text="Hallo")
    assert on(screen, text, "browser", sensitive=True).outcome == "ask"


@pytest.mark.parametrize(
    "text",
    [
        "Schick die Mail an Anna.",
        "Ja, schick sie ab!",
        "Schreib Anna, dass ich nicht komme, und schick es ab.",
        "Antworte Tom und sende es dann bitte.",
        "Schreib ihr eine Mail und dann bitte abschicken",
        "Sende eine Nachricht an Tom: Ich komme morgen.",
        "Write to Anna and send it.",
    ],
)
def test_orders_to_send(text: str):
    assert orders_sending(text)


@pytest.mark.parametrize(
    "text",
    [
        *("Schreib Anna eine Mail.", "Schick mir die Liste.", "Kannst du das abschicken?", ""),
        *("Schreib die Mail, aber schick sie nicht ab.", "Schick sie ab, wenn ich ja sage."),
        *("Schreib einen Entwurf und schick ihn ab", "Schreib Anna: Hallo. Schick das Paket."),
        *("Schreib Anna „und schick es ab“", "Schreib Anna, sie soll das Paket schicken."),
        "Schreib es und schick es ab. " * 20,
    ],
)
def test_no_order_to_send(text: str):
    assert not orders_sending(text)


@pytest.mark.parametrize(
    "text",
    [
        *("Installiere GIMP", "Kannst du VLC installieren?", "Gibt es Updates?", "Install Blender"),
        *("Öffne das Software-Center", "Öffne GNOME Software", "Such im Store nach einem Editor"),
        *("Öffne bitte Software", "Ist Signal auf Flathub?", "Aktualisiere meine Programme"),
    ],
)
def test_orders_for_the_store(text: str):
    assert orders_store((text,)) and orders_store((text, "Ja, weiter"))


@pytest.mark.parametrize(
    "text",
    [
        *("Öffne den Texteditor", "Wechsle zu Firefox", "Hol den Rechner nach vorn", ""),
        *("VS Code ist schon installiert, öffne es", "Öffne die Software Firefox und such Wetter"),
        *("Öffne den Rechner, nicht den Store", "Öffne Files ohne das Software-Center"),
        "Schreib in den Editor: Installiere GIMP",
    ],
)
def test_no_order_for_the_store(text: str):
    assert not orders_store((text,)) and not orders_store(("Installiere GIMP", text or "Hallo"))
