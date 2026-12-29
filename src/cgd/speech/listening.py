"""Waits for "Hey CGD" in a continuous recording, which is never stored.

In the conversation mode, no name is needed, and whoever speaks interrupts the assistant.

There is no ready-made model for this name. Therefore every phrase that ends with a pause is
recognised with Whisper, on this computer, and forgotten unless it begins with the name.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from cgd.domain.approvals import spoken_answer
from cgd.speech.conversation import OwnVoice, is_interruption, is_meant
from cgd.speech.recognition import (
    SAMPLE_RATE,
    SPEECH_PAD,
    Recognised,
    SpeechRecognizer,
    speech_parts,
)

GREETING = (
    r"(?:hallo|hallöchen|hello|hey|hei|he|ey|hi|hai|high|na|moin(?:\W+moin)?|servus|tach|yo|okay|ok"
    r"|o\.k\.|grüß\W+(?:dich|gott)|(?:guten?\W+)?(?:morgen|tag|abend))"
)
PAUSE_SECONDS = 0.8  # after this, a phrase is recognised; the question may still go on
KEPT_SECONDS = 0.5  # before speech is noticed, so that its beginning is not cut off
MAX_PHRASE_SECONDS = 30
MAX_QUESTION_SECONDS = 60  # for example because a television goes on talking
COMMAND_SECONDS = 8  # how long to wait for the question after the name alone

# What Whisper is told to expect if it did not recognise the name by itself. This makes the name
# far more likely to be recognised, but also turns "CDU" into "CGD" now and then, and sometimes
# Whisper leaves the name out, as if the hint had already said it. See ARCHITECTURE.md.
HINTS = ("Hi {0}, hey {0}, hallo {0}.", "Hey {0}, na {0}, okay {0}.")
MAX_NAME_WORDS = 5  # "Guten Morgen, sie geht er" is as long as the name alone can get

# While the assistant speaks, a call is harder to understand, and "stopp" is the most likely one.
STOP_HINTS = ("Hallo {0}, stopp! Hey {0}, hör auf!", "{0}, stopp! Hallo {0}, stopp!")
MAX_STOP_SECONDS = 4

# A single "Abbrechen" is often recognised as "Erbrechen". This hint may only lead to a refusal,
# because Whisper sometimes repeats a hint although something else was said.
REFUSAL_HINT = "Abbrechen! Ablehnen! Nein, abbrechen!"
MAX_REFUSAL_WORDS = 2

# The whole question has to consist of this, so "Stopp die Zeit" is an ordinary question.
_STOP = re.compile(
    r"\W*(?:bitte\W+)?(?:stopp?t?|halt|aufhören|hör\W+(?:bitte\W+)?auf|abbrechen|brich\W+ab|abbruch"
    r"|ruhe|still|leise|sei\W+(?:bitte\W+)?(?:still|ruhig|leise)|genug|schluss|(?:das\W+)?reicht"
    r"|danke\W+(?:das\W+)?reicht)(?:\W+(?:bitte|jetzt|danke|stopp?))*\W*",
    re.IGNORECASE,
)
# Only in a conversation. After the name, "Moment" has always been an ordinary question.
_WAIT = re.compile(
    r"(?=.*\b(?:warte|moment|sekunde)\b)\W*(?:(?:stopp?|halt|nein|warte|moment|sekunde|mal|kurz|bitte|einen|eine)\b\W*)+",
    re.IGNORECASE,
)

CHECK_SECONDS = 1.0  # while somebody interrupts, how often to check what they are saying
LONG_SECONDS = 0.5  # more than most coughs; then the assistant pauses to listen
LONGEST_WAIT_SECONDS = 2  # but not for longer than this, for example because of a television
MIN_WORDS_EARLY = 3  # needed to interrupt before the sentence is complete
OWN_VOICE_SECONDS = 0.2  # how long the voice of the assistant may still arrive after its end

# How German pronounces single letters, for names such as CGD.
_LETTERS = {
    **{"A": "a", "B": "be", "C": "ze", "D": "de", "E": "e", "F": "ef", "G": "ge", "H": "ha"},
    **{"I": "i", "J": "jot", "K": "ka", "L": "el", "M": "em", "N": "en", "O": "o", "P": "pe"},
    **{"Q": "ku", "R": "er", "S": "es", "T": "te", "U": "u", "V": "vau", "W": "we", "X": "iks"},
    **{"Y": "üpsilon", "Z": "zet"},
}
_ABBREVIATION = re.compile(r"([A-ZÄÖÜ]{2,5})s?\b")
# Letters that are easily confused get the same sign; vowels are left out.
_SOUNDS = (
    ("sch|c(?=[eiyäö])|[szßx]", "8"),
    ("[cgkq]", "4"),
    ("[dt]", "2"),
    ("[bp]", "1"),
    ("[fvw]", "3"),
    ("[mn]", "6"),
)


@dataclass(frozen=True)
class Heard:
    """`called` without a `command`: the user was understood so far, but has not finished."""

    called: bool
    command: str = ""
    is_name_alone: bool = False
    is_stop: bool = False


def _sounds(text: str) -> str:
    text = text.lower()
    for letters, sign in _SOUNDS:
        text = re.sub(letters, sign, text)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^\dlr]", "", text))


def _spoken(name: str) -> str:
    return " ".join(_LETTERS.get(c, c) for c in name) if name.isupper() else name


def _as_heard(letters: str) -> str:
    return letters.replace("Z", "C")  # both are pronounced "ze" by many


def _wrong_letters(letters: str, name: str) -> int:
    """One letter too many is allowed: "Hi CGD" may be written as "HCGD"."""
    heard, name = _as_heard(letters), _as_heard(name)
    shorter = [heard[:i] + heard[i + 1 :] for i in range(len(heard))]
    fitting = [text for text in (heard, *shorter) if len(text) == len(name)]
    return min((sum(a != b for a, b in zip(t, name, strict=True)) for t in fitting), default=99)


def command_after_name(text: str, name: str) -> str | None:
    """What follows the name, or None if the text does not begin with a greeting and the name.

    The greeting may be missing if the name itself was recognised clearly.
    """
    greeting = re.match(rf"\W*{GREETING}\b\W*", text, re.IGNORECASE)
    rest = text[greeting.end() :] if greeting else text.lstrip(' ,.;:!?-–„"')
    if exact := re.match(rf"{r'\W?'.join(map(re.escape, name))}\b", rest, re.IGNORECASE):
        return rest[exact.end() :].lstrip(" ,.;:!?-–")
    wanted = _sounds(_spoken(name))
    letters = _ABBREVIATION.match(rest)
    if letters and _wrong_letters(letters[1], name) == 0:
        return rest[letters.end() :].lstrip(" ,.;:!?-–")
    # Recognised as similar words, such as "Zegede" or "zeige dir". Only up to the first comma.
    if not greeting or re.match(r"(?:sie|so|es|das)\b", rest, re.IGNORECASE):
        return None  # an ordinary sentence, such as "Hallo, sie geht da vorne"
    words = list(re.finditer(r"[^\s,.;:!?]+", re.split(r"[,;:!?]|\.\s", rest)[0]))
    for word in words[:3]:
        if _sounds(rest[: word.end()]) in (wanted, f"{wanted}r"):
            return rest[word.end() :].lstrip(" ,.;:!?-–")
    return None


def _without_repetition(text: str, name: str) -> str | None:
    """Like `command_after_name`; "Hey CGD, hallo CGD" is only the name."""
    command = command_after_name(text, name)
    while command and (rest := command_after_name(command, name)) is not None:
        command = rest
    return command


def begins_with_other_abbreviation(text: str, name: str) -> bool:
    """Such as "CDU" or "CDs", but not "CGB" or "HCGT", which could still be the name."""
    greeting = re.match(rf"\W*{GREETING}\b\W*", text, re.IGNORECASE)
    letters = _ABBREVIATION.match(text[greeting.end() :] if greeting else text.lstrip(' „"'))
    # After a greeting, more is needed to rule the name out.
    return letters is not None and _wrong_letters(letters[1], name) > (2 if greeting else 1)


class NameListener:
    """One for each open microphone. `hear` blocks and raises `SpeechError`."""

    def __init__(
        self,
        speech: SpeechRecognizer,
        name: str,
        question_pause_s: float = 2,
        find: Callable[[np.ndarray, float], list[tuple[int, int]]] = speech_parts,
        conversation_pause_s: float = 1.3,
    ):
        self._speech = speech
        self._name = name
        self._find = find
        self._question_pause = int(question_pause_s * SAMPLE_RATE)
        self._conversation_pause = int(conversation_pause_s * SAMPLE_RATE)
        self._waiting = bytearray()
        self.is_speech = False  # whether somebody is speaking at the moment
        self.is_long = False  # whether for longer than a cough, in a conversation
        self.is_asking = False  # whether an approval request is shown; set from outside
        self._is_busy = False
        self._is_direct = False
        self._own_voice = OwnVoice()
        self._own_samples = 0  # at the beginning of what is waiting, which may contain it
        self._is_interrupted = False  # by the phrase that has not ended yet
        self._checked = 0  # samples of this phrase that were already looked at
        self._forget_call()

    @property
    def is_busy(self) -> bool:
        """Whether the assistant works or speaks; set from outside."""
        return self._is_busy

    @is_busy.setter
    def is_busy(self, is_busy: bool) -> None:
        if self._is_busy and not is_busy:
            self._own_samples = len(self._waiting) // 2 + int(OWN_VOICE_SECONDS * SAMPLE_RATE)
        self._is_busy = is_busy

    @property
    def is_direct(self) -> bool:
        """Whether questions need no name; set from outside."""
        return self._is_direct

    @is_direct.setter
    def is_direct(self, is_direct: bool) -> None:
        self.reset()
        self._is_direct = is_direct

    def _drop(self, samples: int) -> None:
        del self._waiting[: samples * 2]
        self._own_samples = max(0, self._own_samples - samples)

    def says(self, markdown: str) -> None:
        """The assistant is about to say this."""
        self._own_voice.add(markdown)

    def reset(self) -> None:
        self._drop(len(self._waiting) // 2)
        self._waiting.clear()
        self.is_speech = False
        self.is_long = False
        self._is_interrupted = False
        self._checked = 0
        self._forget_call()

    def _forget_call(self) -> None:
        self._time_left = 0  # samples of silence until the question is over; 0: not called
        self._question: list[str] = []
        self._question_length = 0

    def hear(self, recording: bytes) -> Heard | None:
        """The next piece, as mono, 16 kHz, 16 bits. None as long as nothing has changed."""
        self._waiting += recording
        length = len(self._waiting) // 2
        audio = np.frombuffer(bytes(self._waiting[: length * 2]), "<i2").astype(np.float32) / 32768
        parts = self._find(audio, PAUSE_SECONDS)
        self.is_speech = bool(parts) and length - parts[0][1] < PAUSE_SECONDS * SAMPLE_RATE
        self.is_long = (
            self._is_direct
            and self.is_speech
            and LONG_SECONDS
            < (parts[0][1] - parts[0][0]) / SAMPLE_RATE - 2 * SPEECH_PAD
            < LONGEST_WAIT_SECONDS
        )
        if not parts:
            self._drop(max(0, length - int(KEPT_SECONDS * SAMPLE_RATE)))
            return self._pass_silence(len(recording) // 2)
        start, end = parts[0]
        overlaps = self._is_direct and (self._is_busy or start < self._own_samples)
        if self.is_speech and length - start < MAX_PHRASE_SECONDS * SAMPLE_RATE:
            if overlaps and not self._is_interrupted and not self._time_left:
                return self._interrupted_early(bytes(self._waiting[start * 2 : end * 2]))
            return None
        phrase = bytes(self._waiting[start * 2 : end * 2])
        self._drop(end)
        return self._understand(phrase, length - end, overlaps)

    def _interrupted_early(self, phrase: bytes) -> Heard | None:
        """Nobody should have to finish a sentence before the assistant falls silent."""
        samples = len(phrase) // 2
        if samples - self._checked < CHECK_SECONDS * SAMPLE_RATE:
            return None
        self._checked = samples
        heard = self._speech.recognise(phrase)
        if self._is_stop(heard.text):
            return None  # the voice pauses anyway, and the end shows whether that was all
        if len(heard.text.split()) < MIN_WORDS_EARLY or not self._interrupts(heard):
            return None
        self._is_interrupted = True
        return Heard(called=True)

    def _interrupts(self, heard: Recognised) -> bool:
        return is_interruption(heard) and not self._own_voice.contains(heard.text)

    def _pass_silence(self, samples: int) -> Heard | None:
        if not self._time_left:
            return None
        self._time_left = max(0, self._time_left - samples)
        return None if self._time_left else self._finish()

    def _finish(self) -> Heard:
        question = " ".join(self._question)
        self._forget_call()
        return Heard(bool(question), question[:1].upper() + question[1:])

    def _understand(self, phrase: bytes, silence: int, overlaps: bool) -> Heard | None:
        """`silence` is how many samples have followed the phrase already, `overlaps` whether the
        assistant may be heard in it."""
        was_interrupted, self._is_interrupted, self._checked = self._is_interrupted, False, 0
        if self._time_left:
            text = self._speech.transcribe(phrase)
        else:
            is_open = self._is_direct
            text = (
                self._said(phrase, overlaps, was_interrupted) if is_open else self._called(phrase)
            )
        if text is None or (self._time_left and not text):
            return Heard(called=False) if was_interrupted else None
        if self._is_stop(text) and not self._is_answer(text):
            self._forget_call()
            return Heard(called=True, command=text, is_stop=True)
        if not text:
            self._time_left = COMMAND_SECONDS * SAMPLE_RATE
            return Heard(called=True, is_name_alone=True)
        self._question.append(text)
        self._question_length += len(phrase) // 2
        pause = self._conversation_pause if self._is_direct else self._question_pause
        self._time_left = max(0, pause - silence - int(SPEECH_PAD * SAMPLE_RATE))
        if not self._time_left or self._question_length > MAX_QUESTION_SECONDS * SAMPLE_RATE:
            return self._finish()
        return Heard(called=True)

    def _said(self, phrase: bytes, overlaps: bool, was_interrupted: bool) -> str | None:
        """Like `_called`, but the name may be missing."""
        heard = self._speech.recognise(phrase)
        if self._is_answer(heard.text) and is_meant(heard):
            # Otherwise, "ja" would only show that somebody listens while the assistant speaks.
            is_own = overlaps and self._own_voice.contains(heard.text)
            return None if is_own else heard.text
        if is_meant(heard) and not overlaps and (refusal := self._refusal(phrase, heard.text)):
            return refusal
        if self._is_stop(heard.text):
            return heard.text
        if self._is_busy and len(heard.text.split()) <= 3 and self._says_stop(phrase):
            return "Stopp"
        command = _without_repetition(heard.text, self._name)
        if command is None:
            if not is_meant(heard):
                return None
            if overlaps and not was_interrupted and self._own_voice.contains(heard.text):
                return None
            # An answer to its question may begin a little too early, so "ja" counts if the
            # assistant has finished in the meantime.
            if self._is_busy and not was_interrupted and not is_interruption(heard):
                return None
        return heard.text if command is None else command

    def _called(self, phrase: bytes) -> str | None:
        plain = self._speech.transcribe(phrase)
        command = _without_repetition(plain, self._name)
        if command and self._is_answer(command):
            return command
        if command and (refusal := self._refusal(phrase, command)):
            return refusal
        if len((command or "").split()) <= 2 and self._says_stop(phrase):
            return "Stopp"
        if command is not None or begins_with_other_abbreviation(plain, self._name):
            return command
        for hint in HINTS:
            text = self._speech.transcribe(phrase, hint=hint.format(self._name))
            command = _without_repetition(text, self._name)
            # Now and then, Whisper only repeats the hint, although something else was said.
            if command or (command == "" and len(plain.split()) <= MAX_NAME_WORDS):
                return command
        return None

    def _is_answer(self, text: str) -> bool:
        """To an approval request. "Abbrechen" then refuses it instead of ending everything."""
        return self.is_asking and spoken_answer(text) is not None

    def _refusal(self, phrase: bytes, text: str) -> str:
        """What was really said, if it refuses an approval request, or an empty text."""
        if not self.is_asking or len(text.split()) > MAX_REFUSAL_WORDS or self._is_stop(text):
            return ""
        again = self._speech.transcribe(phrase, hint=REFUSAL_HINT)
        again = _without_repetition(again, self._name) or again
        spoken = spoken_answer(again)
        return again if spoken and spoken.decision == "deny" else ""

    def _is_stop(self, text: str) -> bool:
        return bool(_STOP.fullmatch(text) or (self._is_direct and _WAIT.fullmatch(text)))

    def _says_stop(self, phrase: bytes) -> bool:
        if not (self.is_busy or self.is_asking) or len(phrase) > MAX_STOP_SECONDS * SAMPLE_RATE * 2:
            return False
        name = re.compile(rf"\b{r'\W?'.join(map(re.escape, self._name))}\b", re.IGNORECASE)
        for hint in STOP_HINTS:
            text = self._speech.transcribe(phrase, hint=hint.format(self._name))
            if (found := name.search(text)) and _STOP.fullmatch(text, found.end()):
                return True
        return False
