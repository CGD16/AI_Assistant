"""The search in the sidebar: every word as typed, or about the same in other words."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from cgd.domain.models import Profile, TaskState
from cgd.llm.fake import FakeEmbedder
from cgd.policy.files import FileScope
from cgd.storage.store import SqliteStore
from cgd.tools.chat_search import ChatSearch, FoundChat, fold, pieces_of, terms_of
from cgd.tools.library import Library

GROUPS = ("vram gpu kv-cache grafikspeicher", "hund tierarzt haustier", "miete wohnung")
START = datetime(2026, 12, 30, 17, 13).astimezone()


class Desk:
    def __init__(self, root: Path):
        self.store = SqliteStore(root / "data")
        self.embedder = FakeEmbedder(*GROUPS)
        self.search = ChatSearch(self.store, self.embedder)
        scope = FileScope([], root, root / "data")
        self.library = Library(self.store, self.embedder, scope, lambda: False)
        self.turns: list[int] = []

    def chat(self, *turns: str) -> int:
        session = None
        for turn in turns:
            question, _, answer = turn.partition("|")
            at = START + timedelta(minutes=len(self.turns))
            ref = self.store.begin_turn(session, question, Profile.CHAT, at)
            self.store.finish_turn(ref, answer, TaskState.COMPLETED)
            session = ref.session_id
            self.turns.append(ref.turn_id)
        self.library.embed()
        assert session
        return session

    def find(self, query: str, mode: str = "hybrid") -> list[FoundChat]:
        return self.search.find(query, mode)[0]  # type: ignore[arg-type]

    def ids(self, query: str, mode: str = "hybrid") -> list[int]:
        return [found.session.id for found in self.find(query, mode)]


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    desk = Desk(tmp_path)
    yield desk
    desk.store.close()


def test_every_word_has_to_occur_but_not_in_the_same_place(desk: Desk):
    models = desk.chat("Welche Modelle passen?|Der KV-Cache braucht Platz.", "Und Äpfel?|Gern.")
    other = desk.chat("Welche Farbe passt?|Blau.")
    assert desk.ids("welche pass", "words") == [other, models]  # parts of words, newest first
    assert desk.ids("modelle äpfel", "words") == [models]  # in two turns
    assert desk.ids("APFEL", "words") == [models]
    assert desk.ids("kv-cache", "words") == [models]
    assert desk.ids("KV", "words") == [models]  # too short for the index
    assert desk.ids("modelle blau", "words") == []


def test_dates_are_found_as_shown_and_as_said(desk: Desk):
    desk.chat("Hallo|Hi")
    for query in ("30.12.2026", "30.12.", "17:13", "dezember", "mittwoch", "2026-12-30"):
        found = desk.find(query, "words")
        assert len(found) == 1 and found[0].turn_id == 0, query
    assert desk.ids("29.12.2026", "words") == []


def test_what_marks_question_and_answer_is_not_found(desk: Desk):
    desk.chat("Hallo|")
    asked = desk.chat("Was ist die Antwort auf 6 mal 7?|42")
    assert desk.ids("antwort", "words") == [asked]
    assert desk.ids("frage", "words") == desk.ids("an", "words")[1:] == []
    assert desk.ids("100%", "words") == [] and desk.ids("_", "words") == []


def test_a_title_or_the_whole_phrase_comes_first(desk: Desk):
    phrase = desk.chat("Hallo|Die rote Lampe ist kaputt.")
    title = desk.chat("Lampe in rote Tüte|Gern.")
    text = desk.chat("Hallo|Eine Lampe, und rote Farbe.")
    assert desk.ids("rote Lampe", "words") == [phrase, title, text]


def test_a_description_finds_the_chat_without_the_same_words(desk: Desk):
    memory = desk.chat("Welche Modelle passen?|Gern.", "Und der Kontext?|Der VRAM reicht für 9 GB.")
    desk.chat("Mein Hund frisst nicht|Geh zum Tierarzt.")
    (found,) = desk.find("Problem mit dem Grafikspeicher")
    assert (found.session.id, found.kind, found.turn_id) == (memory, "meaning", desk.turns[1])
    assert "VRAM" in "".join(found.pieces)
    assert desk.ids("Problem mit dem Grafikspeicher", "words") == []
    assert desk.ids("Steuererklärung") == []


def test_literal_hits_stay_above_similar_ones(desk: Desk):
    literal = desk.chat("Mein Haustier|Schön.")
    similar = desk.chat("Mein Hund|Zum Tierarzt.")
    found = desk.find("Haustier")
    assert [(f.session.id, f.kind) for f in found] == [(literal, "both"), (similar, "meaning")]
    assert set(desk.ids("Haustier", "meaning")) == {literal, similar}


@pytest.mark.parametrize("mode", ["hybrid", "meaning"])
def test_without_the_model_words_are_still_found(desk: Desk, mode: str):
    chat = desk.chat("Mein Hund|Zum Tierarzt.")
    desk.embedder.is_installed = False
    found, note = desk.search.find("hund", mode)  # type: ignore[arg-type]
    assert [f.session.id for f in found] == [chat] and "get-search" in note
    assert desk.search.find("hund", "words")[1] == ""


def test_deleted_chats_are_gone_and_empty_searches_find_nothing(desk: Desk):
    chat = desk.chat("Mein Hund|Zum Tierarzt.")
    assert desk.ids("haustier") == [chat]
    desk.store.delete_session(chat)
    assert desk.ids("haustier") == desk.ids("hund") == []
    assert desk.find("") == desk.find(" ?! ") == []


def test_snippets_show_what_was_found():
    passage = (
        "Frage: Was?\nAntwort: " + "Davor steht etwas. " * 9 + "**Der Über-Speicher** ist `voll`."
    )
    pieces = pieces_of(passage, ["uber", "voll"])
    assert pieces[0].startswith("… ") and pieces[1::2] == ("Über", "voll")
    assert "*" not in "".join(pieces) and len("".join(pieces)) < 160
    assert pieces_of("Frage: Hallo\nAntwort: (keine)", ["x"]) == ("Hallo",)
    assert terms_of("Was war mit „KV-Cache“ am 31.12.2026?") == ["kv-cache", "am", "31.12.2026"]
    assert terms_of("und") == ["und"]
    assert fold("ÄÖ İß😀") == "ao iß😀"


def test_a_title_of_the_user_counts_most(desk: Desk):
    similar = desk.chat("Mein Hund|Zum Tierarzt.")
    renamed = desk.chat("Hallo|Hi")
    literal = desk.chat("Mein Haustier|Schön.")
    assert renamed not in desk.ids("haustier")
    desk.store.change_session(renamed, {"title": "Haustier & Kosten"})
    assert desk.ids("haustier")[0] == renamed
    assert desk.ids("haustier", "words") == [renamed, literal]
    assert desk.ids("haustier", "meaning")[0] == renamed
    found = {f.session.id: f for f in desk.find("grafikspeicher tierarzt", "meaning")}
    assert found[renamed].turn_id == 0 and found[renamed].pieces == ()
    assert found[similar].turn_id and not found[similar].session.title_is_custom
    assert desk.ids("hallo", "words") == [renamed]  # the first question still counts
    desk.store.change_session(renamed, {"title": ""})
    assert renamed not in desk.ids("haustier")


def test_the_archive_can_be_left_out_and_groups_are_found(desk: Desk):
    old, new = desk.chat("Mein Hund|Schön."), desk.chat("Dein Hund|Gern.")
    desk.store.change_session(old, {"is_archived": True})
    assert set(desk.ids("hund")) == {old, new}
    assert [f.session.id for f in desk.search.find("hund", "hybrid", False)[0]] == [new]
    trip = desk.store.add_group("project", "Lissabon")
    desk.store.change_session(new, {"project_id": trip.id})
    assert desk.ids("lissabon", "words") == [new]
    desk.store.trash_session(new, True)
    assert desk.ids("hund") == [old]
