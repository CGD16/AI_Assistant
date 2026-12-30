import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Exposure, Origin, Profile, Risk, Step, TaskState, ToolCall
from cgd.domain.passages import LENGTH, MAX_PASSAGES, Area, Passage, of_document, of_turn
from cgd.llm.fake import FakeEmbedder
from cgd.orchestrator.context import brief
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import RECALL, Plugins
from cgd.storage.store import SqliteStore
from cgd.tools import library as library_module
from cgd.tools.library import Library
from cgd.tools.recall import RecallTools, SearchConversations, SearchDocuments, words_of

GROUPS = ("miete mietvertrag wohnung kaltmiete", "auto kfz werkstatt", "hund tierarzt")
CHATS, DOCUMENTS = Area("conversations"), Area("documents")


class Desk:
    def __init__(self, root: Path):
        self.docs, self.work, self.data = root / "docs", root / "work", root / "data"
        self.docs.mkdir()
        self.work.mkdir()
        self.store = SqliteStore(self.data)
        self.scope = FileScope([self.docs], self.work, self.data)
        self.plugins = Plugins(self.data / "plugins.json")
        self.embedder = FakeEmbedder(*GROUPS)
        self.library = Library(
            self.store, self.embedder, self.scope, lambda: self.plugins.is_on(RECALL)
        )
        self.tools = RecallTools(self.store, self.embedder, self.scope)

    def chat(self, *turns: str, days_ago: int = 0) -> int:
        session = None
        for turn in turns:
            question, _, answer = turn.partition("|")
            at = datetime.now(UTC) - timedelta(days=days_ago)
            ref = self.store.begin_turn(session, question, Profile.CHAT, at)
            session = ref.session_id
            self.store.finish_turn(ref, answer, TaskState.COMPLETED)
            with sqlite3.connect(self.data / "cgd.db") as db:
                db.execute(
                    "UPDATE tasks SET created_at = ? WHERE id = ?",
                    (at.isoformat(timespec="microseconds"), ref.turn_id),
                )
                db.execute(
                    "UPDATE sessions SET created_at = ? WHERE id = ?",
                    (at.isoformat(timespec="microseconds"), session),
                )
        assert session
        return session

    def index(self) -> None:
        self.library.scan()
        self.library.embed()

    def conversations(self, turn_id: int | None = None, **arguments: Any) -> str:
        return self._run(SearchConversations.model_validate(arguments), turn_id)

    def documents(self, query: str, folder: str = "") -> str:
        return self._run(SearchDocuments(query=query, folder=folder), None)

    def _run(self, arguments: SearchConversations | SearchDocuments, turn_id: int | None) -> str:
        action = self.tools.prepare(ToolCall("x", {}), arguments)
        output = self.tools.execute(replace(action, turn_id=turn_id), arguments)
        assert output.origin is Origin.PRIVATE
        return output.text


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    desk = Desk(tmp_path)
    yield desk
    desk.library.close()
    desk.store.close()


# Passages


def test_documents_are_divided_at_pages_and_headings():
    found = of_document(
        "— Seite 1 von 2 —\nErste Seite.\n— Seite 2 von 2 —\nZweite.\n# Kosten\n100 Euro"
    )
    assert found == [
        Passage("Erste Seite.", "Seite 1"),
        Passage("Zweite.", "Seite 2"),
        Passage("# Kosten\n100 Euro", "Kosten"),
    ]


def test_long_texts_lose_nothing_and_stay_within_the_limits():
    text = " ".join(f"Satz Nummer {i}." for i in range(1000))
    parts = [p.text for p in of_document(text)]
    assert max(map(len, parts)) <= LENGTH
    assert " ".join(parts).split() == text.split()
    assert all(len(p.text) <= LENGTH for p in of_document("x" * 5000))
    assert len(of_document("wort " * 200_000)) == MAX_PASSAGES
    assert of_document(" \n—\n ") == []
    assert of_document("# A\nx1y2", "Titel") == [Passage("Titel\n# A\nx1y2", "A")]
    assert of_document("", "Titel") == [Passage("Titel")]
    assert of_turn("Wie?", "")[0].text == "Frage: Wie?\nAntwort: (keine)"


# Conversations


def test_finds_a_conversation_by_words_and_by_meaning(desk: Desk):
    flat = desk.chat("Wie hoch ist meine Kaltmiete?|Sie beträgt 640 Euro.")
    desk.chat("Welche Werkstatt ist gut?|Die in der Gartenstraße.")
    assert "640 Euro" in desk.conversations(query="Kaltmiete")  # before there are vectors
    desk.library.embed()
    first = desk.conversations(query="Was kostet die Wohnung?").split("\n\n")[1]
    assert first.startswith(f"[Gespräch {flat}, ") and "640 Euro" in first


def test_the_current_conversation_is_left_out(desk: Desk):
    old = desk.chat("Hund krank|Geh zum Tierarzt.")
    current = desk.store.begin_turn(None, "Was war mit dem Hund?", Profile.CHAT, datetime.now(UTC))
    desk.library.embed()
    text = desk.conversations(current.turn_id, query="Hund")
    assert f"Gespräch {old}," in text and f"Gespräch {current.session_id}," not in text
    assert f"[Gespräch {current.session_id}]" not in desk.conversations(current.turn_id)
    with pytest.raises(ToolError, match="gibt es nicht"):
        desk.conversations(current.turn_id, conversation=current.session_id)


def test_periods_and_reading_one_conversation(desk: Desk):
    old = desk.chat("Auto kaputt|Werkstatt.", "Was kostet das?|300 Euro.", days_ago=10)
    new = desk.chat("Auto waschen|Gern.")
    day = (datetime.now() - timedelta(days=10)).date().isoformat()
    listed = desk.conversations(since=day, until=day)
    assert f"[Gespräch {old}]" in listed and f"[Gespräch {new}]" not in listed
    assert "2 Fragen" in listed and "Auto kaputt" in listed
    found = desk.conversations(query="Auto", until=day)
    assert f"Gespräch {old}," in found and f"Gespräch {new}," not in found
    read = desk.conversations(conversation=old)
    assert read.index("Auto kaputt") < read.index("300 Euro.")
    assert "Keine früheren" in desk.conversations(until="2001-01-01")
    assert f"[Gespräch {old}]" in desk.conversations(query="", since="", until="", conversation="")
    with pytest.raises(ToolError, match="since"):
        desk.conversations(since="2026-02-01", until="2026-01-01")


def test_a_deleted_conversation_leaves_no_trace(desk: Desk):
    session = desk.chat("Wo liegt der Zebrakoffer?|Im Quarkkeller.")
    desk.library.embed()
    desk.store.delete_session(session)
    assert "Nichts gefunden" in desk.conversations(query="Zebrakoffer")
    with sqlite3.connect(desk.data / "cgd.db") as db:
        assert db.execute("SELECT count(*) FROM passages").fetchone() == (0,)
        db.execute("INSERT INTO passage_words(passage_words) VALUES ('integrity-check')")
    raw = b"".join(f.read_bytes() for f in desk.data.glob("cgd.db*")).lower()
    assert b"zebra" not in raw and b"ebr" not in raw and b"quark" not in raw


def test_what_was_found_is_not_saved_with_the_current_conversation(desk: Desk):
    session = desk.chat("Geheimnis Wohnung|Schlüssel unter der Matte.")
    searches: list[dict[str, Any]] = [{"query": "Wohnung"}, {}, {"conversation": session}]
    for arguments in searches:
        text = desk.conversations(**arguments)
        assert "Geheimnis" in text
        call = ToolCall("search_conversations", arguments)
        step = Step(1, 1, "", call, "", result=text, origin=Origin.PRIVATE)
        assert "Geheimnis" not in brief(step) and "Matte" not in brief(step)


def test_conversations_from_before_the_index_are_added(desk: Desk, tmp_path: Path):
    desk.chat("Wann war der Tierarzt?|Am Montag.")
    with sqlite3.connect(desk.data / "cgd.db") as db:
        db.execute("DELETE FROM passages")
    desk.store.close()
    desk.store = SqliteStore(desk.data)
    ids = desk.store.find_words(CHATS, ["tierarzt"], 5)
    assert [h.text for h in desk.store.hits(ids)] == [
        "Frage: Wann war der Tierarzt?\nAntwort: Am Montag."
    ]


# Documents


def test_finds_a_document_by_meaning_and_names_the_place(desk: Desk):
    (desk.docs / "Vertrag.md").write_text("# Parteien\nA und B\n# Zahlung\nKaltmiete 640 Euro")
    (desk.docs / "kfz.txt").write_text("Die Werkstatt hat das Auto geprüft.")
    desk.index()
    first = desk.documents("Was kostet die Wohnung?").split("\n\n")[1]
    assert first.startswith("[") and "Vertrag.md, Zahlung]" in first and "640 Euro" in first
    assert "Werkstatt" in desk.documents("erkstat")  # also inside a word
    assert desk.library.status() == "2 Dokumente im Index."


def test_only_in_one_folder(desk: Desk):
    for name in ("a", "ab"):
        (desk.docs / name).mkdir()
        (desk.docs / name / "x.txt").write_text(f"Der Hund in {name}.")
    desk.index()
    text = desk.documents("Hund", str(desk.docs / "a"))
    assert "Hund in a." in text and "Hund in ab." not in text
    with pytest.raises(ToolError, match="außerhalb"):
        desk.documents("Hund", "/etc")


def test_follows_changes_and_deletions(desk: Desk):
    file = desk.docs / "notiz.txt"
    file.write_text("Der Hund heißt Bello.")
    desk.index()
    file.write_text("Der Hund heißt jetzt Rex.")
    assert "(inzwischen geändert)" in desk.documents("Hund")
    desk.index()
    assert "Rex" in desk.documents("Hund") and "Bello" not in desk.documents("Hund")
    file.unlink()
    assert "Rex" not in desk.documents("Hund")  # even before the next scan
    desk.index()
    assert not desk.store.documents()


def test_protected_and_unsuitable_files_stay_out(desk: Desk, tmp_path: Path):
    for name in (".env", "passwords.txt", "id_rsa.txt", ".versteckt/a.md", "node_modules/a.md"):
        (desk.docs / name).parent.mkdir(exist_ok=True)
        (desk.docs / name).write_text("Hund")
    (tmp_path / "fremd.txt").write_text("Hund")
    (desk.docs / "link.txt").symlink_to(tmp_path / "fremd.txt")
    (desk.docs / "daten.txt").write_text("Hund\n" * 300_000)
    (desk.docs / "programm.py").write_text("Hund")
    (desk.docs / "ok.txt").write_text(
        "Hund\nPasswort: hunter2\nIBAN DE89 3704 0044 0532 0130 00\nghp_abcdefghijklmnopqrstuvwx"
    )
    desk.index()
    assert [Path(p).name for p in desk.store.documents()] == ["ok.txt"]
    desk.library.close()
    desk.store.close()
    raw = b"".join(f.read_bytes() for f in desk.data.glob("cgd.db*"))
    assert b"Hund" in raw
    assert not any(s in raw for s in (b"hunter2", b"0532", b"ghp_abc"))
    desk.store = SqliteStore(desk.data)


def test_a_file_replaced_by_a_link_is_not_shown(desk: Desk, tmp_path: Path):
    file = desk.docs / "a.txt"
    file.write_text("Hund")
    desk.index()
    (tmp_path / "b.txt").write_text("Hund")
    file.unlink()
    file.symlink_to(tmp_path / "b.txt")
    assert "Nichts gefunden" in desk.documents("Hund")


def test_unreadable_documents_are_tried_only_once(desk: Desk, monkeypatch: pytest.MonkeyPatch):
    tried: list[Path] = []

    def read(self: object, path: Path, page: int = 0) -> object:
        tried.append(path)
        raise ToolError("beschädigt")

    monkeypatch.setattr("cgd.tools.documents.DocumentReader.read", read)
    monkeypatch.setattr(library_module.shutil, "which", lambda _: "/usr/bin/bwrap")  # type: ignore
    (desk.docs / "Hund_2024.pdf").write_bytes(b"%PDF")
    desk.index()
    desk.index()
    assert len(tried) == 1
    assert "Hund 2024" in desk.documents("Hund")  # its name still helps


def test_web_pages_without_their_markup(desk: Desk):
    (desk.docs / "a.html").write_text(
        "<style>p {}</style><script>katze()</script><p class='maus'>Der Hund &amp; ich</p>"
    )
    desk.index()
    text = desk.documents("Hund")
    assert "Der Hund & ich" in text and "katze" not in text and "maus" not in text


def test_the_newest_documents_are_kept_if_the_index_is_full(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(library_module, "MAX_TOTAL", 1)
    for name in ("alt", "neu"):
        (desk.docs / f"{name}.txt").write_text(f"Hund {name}")
        time.sleep(0.02)
    desk.index()
    assert [Path(p).stem for p in desk.store.documents()] == ["neu"]
    assert "voll" in desk.library.status()


def test_turning_it_off_deletes_the_index_of_the_documents(desk: Desk):
    (desk.docs / "a.txt").write_text("Der Zebrahund")
    desk.chat("Hund?|Ja.")
    desk.index()
    desk.plugins.turn(RECALL, False)
    desk.library.scan()
    assert not desk.store.documents() and not desk.store.find_words(DOCUMENTS, ["hund"], 5)
    assert desk.store.find_words(CHATS, ["hund"], 5)  # belong to the conversations themselves
    assert b"ebrahun" not in (desk.data / "cgd.db").read_bytes()
    assert desk.library.status() == ""


def test_without_the_model_words_are_still_found(desk: Desk):
    (desk.docs / "a.txt").write_text("Der Hund")
    desk.embedder.is_installed = False
    desk.index()
    text = desk.documents("Hund")
    assert "Der Hund" in text and "get-search" in text
    assert "get-search" in desk.library.status()
    assert "Nichts gefunden" in desk.documents("Tierarzt")


def test_runs_in_the_background_and_reacts_to_the_switch(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(library_module, "START_AFTER", 0.01)
    desk.plugins.on_change(desk.library.changed)
    (desk.docs / "a.txt").write_text("Der Hund")

    def wait(condition: Any) -> None:
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end
            time.sleep(0.01)

    desk.library.start()
    wait(lambda: desk.store.vectors(DOCUMENTS, "fake"))
    desk.plugins.turn(RECALL, False)
    wait(lambda: not desk.store.documents())
    desk.plugins.turn(RECALL, True)
    wait(lambda: desk.store.vectors(DOCUMENTS, "fake"))
    desk.library.close()
    assert not any(t.name == "library" for t in threading.enumerate())


def test_vectors_of_another_model_are_replaced(desk: Desk):
    desk.chat("Hund?|Ja.")
    desk.library.embed()
    assert not desk.store.without_vector("fake", 5)
    assert len(desk.store.without_vector("andere", 5)) == 1


# What is asked and allowed


def test_words_of_a_question():
    assert words_of("Was hatten wir über die KFZ-Versicherung gesagt?") == [
        "kfz", "versicherung", "gesagt",
    ]  # fmt: skip
    assert words_of("was ist das") == ["was", "ist", "das"]  # better than nothing
    assert words_of("ab 5") == []


@pytest.mark.parametrize("query", ['"', "a* OR b", "NEAR(hund, 2)", "text:hund", "';--", "🐕🐕🐕"])
def test_strange_queries_do_no_harm(desk: Desk, query: str):
    desk.chat("Hund?|Ja.")
    desk.conversations(query=query)
    desk.store.find_words(CHATS, [query + "xxx"], 5)


def test_needs_its_plugins_but_no_approval(desk: Desk):
    policy = AssistantPolicy(desk.scope, desk.plugins)
    call = ToolCall("x", {})
    chats = Action(call, Risk.READ, "", recalls="conversations")
    documents = Action(call, Risk.READ, "", recalls="documents")
    seen = Exposure(private=True, web=True, screen=True)
    assert [policy.decide(a, seen).outcome for a in (chats, documents)] == ["allow", "allow"]
    assert policy.decide(replace(chats, query="x"), Exposure()).outcome == "deny"
    assert policy.decide(replace(chats, risk=Risk.REVERSIBLE), Exposure()).outcome == "deny"
    desk.plugins.turn("files", False)
    assert policy.decide(chats, Exposure()).outcome == "allow"
    assert policy.decide(documents, Exposure()).plugin == "files"
    desk.plugins.turn(RECALL, False)
    assert policy.decide(chats, Exposure()).plugin == RECALL
