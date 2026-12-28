"""Remembers what the user asks for, and lets the user see, change and delete all of it."""

from collections.abc import Callable, Sequence
from typing import Annotated

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Fact, Risk, ToolCall, ToolOutput
from cgd.domain.ports import Memory
from cgd.policy.memory import is_credential
from cgd.tools.arguments import Arguments

MAX_FACT_CHARS = 400
# Every fact is part of every conversation, so all of them together have to stay small.
MAX_MEMORY_BYTES = 9000
UNDO = "memory:"


class Remember(Arguments):
    """Remember something for all future conversations.

    Only for an explicit request such as "Merk dir ...". Users who merely tell something about
    themselves have not asked for it. Also use this to correct something remembered: `replaces`
    is then the number of the old entry.
    """

    text: Annotated[
        str,
        Field(
            min_length=1,
            max_length=MAX_FACT_CHARS,
            description="One short statement in the user's language that is clear without this "
            "conversation, such as 'Wohnt in Leipzig' or 'Schwester heißt Anna'. "
            "Dates are absolute, never 'tomorrow'.",
        ),
    ]
    replaces: Annotated[int | None, Field(description="Number of the outdated entry")] = None


class Forget(Arguments):
    """Delete one entry of the memory for good. This is the only way to forget something."""

    number: Annotated[int, Field(description="Number of the entry in the memory")]


class MemoryTools:
    def __init__(self, memory: Memory):
        self._memory = memory

    # For the assistant

    def prepare(self, call: ToolCall, arguments: Remember | Forget) -> Action:
        if isinstance(arguments, Forget):
            # The text only appears in the approval request, which is not saved.
            fact = self._fact(arguments.number)
            title = f"Vergessen: Eintrag {fact.id}"
            return Action(call, Risk.DESTRUCTIVE, title, forgets=fact.text)
        text = _checked(arguments.text)
        title = f"Merken: {text}"
        if arguments.replaces is not None:
            self._fact(arguments.replaces)
            title += f" (ersetzt Eintrag {arguments.replaces})"
        return Action(call, Risk.REVERSIBLE, title, remembers=text)

    def execute(
        self, action: Action, arguments: Remember | Forget, save_undo: Callable[[str], None]
    ) -> ToolOutput:
        if isinstance(arguments, Forget):
            self.delete(arguments.number)
            return ToolOutput(f"Eintrag {arguments.number} ist gelöscht.")
        text = _checked(arguments.text)
        if known := self._same_as(text):
            return ToolOutput(f"Das steht schon im Gedächtnis, als Eintrag {known.id}.")
        fact = self._save(text, action.turn_id, arguments.replaces)
        save_undo(f"{UNDO}{fact.id}")
        return ToolOutput(f"Gemerkt als Eintrag {fact.id}.")

    def undo(self, data: str) -> str:
        number = int(data.removeprefix(UNDO))
        if not self._memory.take_back(number):
            raise ToolError("Der Eintrag wurde inzwischen geändert oder gelöscht.")
        return f"Eintrag {number} ist nicht mehr gemerkt."

    # For the user

    def facts(self) -> Sequence[Fact]:
        return self._memory.facts()

    def add(self, text: str) -> Fact:
        text = _checked(text)
        return self._same_as(text) or self._save(text, None, None)

    def change(self, number: int, text: str) -> Fact:
        text = _checked(text)
        old = self._fact(number)
        if text == old.text:
            return old
        if (known := self._same_as(text)) and known.id != number:
            raise ToolError(f"Das steht schon im Gedächtnis: {known.text}")
        return self._save(text, None, number)

    def delete(self, number: int) -> None:
        self._fact(number)
        self._memory.delete_fact(number)

    def _fact(self, number: int) -> Fact:
        for fact in self._memory.facts():
            if fact.id == number:
                return fact
        raise ToolError(f"Im Gedächtnis gibt es keinen Eintrag {number}.")

    def _same_as(self, text: str) -> Fact | None:
        def plain(text: str) -> str:
            return text.casefold().rstrip(".! ")

        return next((f for f in self._memory.facts() if plain(f.text) == plain(text)), None)

    def _save(self, text: str, turn_id: int | None, replaces: int | None) -> Fact:
        size = sum(len(f.text.encode()) for f in self._memory.facts() if f.id != replaces)
        if size + len(text.encode()) > MAX_MEMORY_BYTES:
            raise ToolError("Das Gedächtnis ist voll. Lösche dort zuerst etwas.")
        return self._memory.add_fact(text, turn_id, replaces)


def _checked(text: str) -> str:
    # One line without control characters, so that an entry cannot look like anything else.
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    if not text:
        raise ToolError("Es fehlt, was gemerkt werden soll.")
    if len(text) > MAX_FACT_CHARS:
        raise ToolError(f"Ein Eintrag darf höchstens {MAX_FACT_CHARS} Zeichen haben.")
    if is_credential(text):
        raise ToolError(
            "Das sieht nach Zugangsdaten aus. Passwörter, PINs, Schlüssel und Kartennummern "
            "werden nicht gemerkt, sie gehören in einen Passwortmanager."
        )
    return text
