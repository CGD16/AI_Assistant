from pathlib import Path

import numpy as np
import pytest

from cgd.speech.listening import HINTS, Heard, NameListener, command_after_name
from cgd.speech.recognition import SAMPLE_RATE, Recognised, SpeechRecognizer


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("Hallo CGD, wie spät ist es?", "wie spät ist es?"),
        ("Okay, C.G.D. Öffne Firefox.", "Öffne Firefox."),
        ("hey cgd", ""),
        ("Hi CGD!", ""),
        ("Moin moin, CGD. Was gibt es?", "Was gibt es?"),
        ("Guten Morgen, CGD, was gibt es?", "was gibt es?"),
        # Without a greeting, the name has to be clear.
        ("CGD, wie spät ist es?", "wie spät ist es?"),
        ("ZGD, wie spät ist es?", "wie spät ist es?"),
        ("PCGD, wie spät ist es?", "wie spät ist es?"),
        ("CD einlegen, bitte.", None),
        ("Sagte er das?", None),
        ("Zeig dir das doch an.", None),
        ("Die CDU hat gewonnen.", None),
        ("CDU und SPD verhandeln.", None),
        ("Hallo Zegede, wie spät ist es?", "wie spät ist es?"),
        ("Hallo, zeige dir.", ""),
        # Similar, but not meant.
        ("Hallo Siggi, wie geht es dir?", None),
        ("Hallo zusammen, die Sitzung beginnt.", None),
        ("Hallo Siegfried, da bist du ja.", None),
        ("Hallo, sie geht da vorne.", None),
        ("Die CGD ist ein Assistent.", None),
        ("Er sagte: Hallo CGD.", None),
        ("Hallo.", None),
        ("", None),
    ],
)
def test_the_name_has_to_come_first(text: str, command: str | None):
    assert command_after_name(text, "CGD") == command


def test_other_names_are_possible():
    assert command_after_name("Hallo Klara, was gibt es?", "Clara") == "was gibt es?"
    assert command_after_name("Hallo Karl, was gibt es?", "Clara") is None


class Speech(SpeechRecognizer):
    def __init__(self, *texts: str):
        super().__init__(Path("/gibt/es/nicht"), "de")
        self.texts = list(texts)
        self.heard: list[tuple[int, str]] = []

    def recognise(self, recording: bytes, hint: str = "") -> Recognised:
        self.heard.append((len(recording) // 2, hint))
        return Recognised(self.texts.pop(0), -0.2, len(recording) / 2 / SAMPLE_RATE)


def loud_parts(audio: np.ndarray, pause: float) -> list[tuple[int, int]]:
    """Every sample that is not zero counts as speech."""
    loud = np.flatnonzero(audio)
    if not len(loud):
        return []
    gaps = np.flatnonzero(np.diff(loud) > pause * SAMPLE_RATE)
    starts, ends = [0, *(gaps + 1)], [*gaps, len(loud) - 1]
    return [(int(loud[s]), int(loud[e]) + 1) for s, e in zip(starts, ends, strict=True)]


SPEECH = b"\1\1" * SAMPLE_RATE
SILENCE = bytes(2 * SAMPLE_RATE)


def hear(listener: NameListener, *seconds: bytes) -> list[Heard]:
    return [heard for second in seconds if (heard := listener.hear(second))]


CALLED = Heard(called=True)
NAME = Heard(called=True, is_name_alone=True)
OVER = Heard(called=False)


def question(text: str) -> Heard:
    return Heard(called=True, command=text)


def test_a_question_ends_after_two_seconds_of_silence():
    speech = Speech("Hey CGD, wie spät ist es?")
    listener = NameListener(speech, "CGD", find=loud_parts)
    assert hear(listener, SILENCE, SPEECH, SPEECH) == []
    assert hear(listener, SILENCE) == [CALLED]
    assert hear(listener, SILENCE) == [question("Wie spät ist es?")]
    assert hear(listener, SILENCE, SILENCE) == []
    assert len(speech.heard) == 1 and speech.heard[0][0] == 2 * SAMPLE_RATE


def test_a_short_pause_does_not_end_the_question():
    speech = Speech("Hey CGD, wie wird das Wetter", "in Berlin?")
    listener = NameListener(speech, "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SPEECH, SILENCE) == [CALLED, CALLED]
    assert hear(listener, SILENCE) == [question("Wie wird das Wetter in Berlin?")]


def test_the_length_of_the_pause_can_be_set():
    listener = NameListener(Speech("Hey CGD, hilf mir."), "CGD", 4, loud_parts)
    assert hear(listener, SPEECH, SILENCE, SILENCE, SILENCE) == [CALLED]
    assert hear(listener, SILENCE) == [question("Hilf mir.")]


def test_hints_are_given_if_the_name_was_not_recognised():
    speech = Speech("Hieß geht es, hilf mir.", "Hilf mir.", "Hey CGD, hilf mir.")
    listener = NameListener(speech, "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Hilf mir.")]
    assert [hint for _, hint in speech.heard] == ["", *(h.format("CGD") for h in HINTS)]


def test_hints_do_not_change_what_was_clearly_said():
    speech = Speech("CDU und SPD verhandeln.")
    assert hear(NameListener(speech, "CGD", find=loud_parts), SPEECH, SILENCE) == []

    speech = Speech("Heute spielt der FC gegen Köln.", *["Hi CGD, hey CGD, hallo CGD."] * 2)
    assert hear(NameListener(speech, "CGD", find=loud_parts), SPEECH, SILENCE) == []
    for unclear in ("Zeig die.", "Hallo CGB.", "HCGT"):
        speech = Speech(unclear, "Hey CGD, hallo CGD.")
        assert hear(NameListener(speech, "CGD", find=loud_parts), SPEECH, SILENCE) == [NAME]


def test_question_after_the_name_alone_and_only_for_a_while():
    speech = Speech("Hey CGD.", "Wie spät ist es?", *["Schönes Wetter."] * 3)
    listener = NameListener(speech, "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SILENCE, SILENCE) == [NAME]
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Wie spät ist es?")]
    assert hear(listener, SPEECH, SILENCE) == []

    speech.texts = ["Hey CGD.", *["Schönes Wetter."] * 3]
    assert hear(listener, SPEECH, SILENCE) == [NAME]
    assert hear(listener, *[SILENCE] * 9) == [OVER]
    assert hear(listener, SPEECH, SILENCE) == []


@pytest.mark.parametrize("text", ["Stopp!", "stop", "Hör bitte auf.", "Danke, das reicht."])
def test_stop_does_not_wait_for_the_end_of_the_pause(text: str):
    stop = Heard(called=True, command=text, is_stop=True)
    listener = NameListener(Speech(f"CGD, {text}"), "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE) == [stop]
    assert hear(listener, SILENCE, SILENCE, SILENCE) == []

    listener = NameListener(Speech("Hey CGD.", text), "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SPEECH, SILENCE) == [NAME, stop]


def test_while_busy_stop_is_expected():
    stop = Heard(called=True, command="Stopp", is_stop=True)
    listener = NameListener(Speech("I don't think so.", "Also CGD, stopp!"), "CGD", find=loud_parts)
    listener.is_busy = True
    assert hear(listener, SPEECH, SILENCE) == [stop]

    # Neither longer sentences nor ones without the name are taken for it.
    texts = ["Ich sage stopp.", "Ich sage stopp!", "CGD, sag stopp!", "Ich.", "Ich."]
    listener = NameListener(Speech(*texts), "CGD", find=loud_parts)
    listener.is_busy = True
    assert hear(listener, SPEECH, SILENCE, SILENCE) == []
    speech = Speech("Hey CGD, wie spät ist es?")
    listener = NameListener(speech, "CGD", find=loud_parts)
    listener.is_busy = True
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Wie spät ist es?")]


def test_a_question_may_begin_with_stop():
    listener = NameListener(Speech("CGD, stopp die Zeit."), "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Stopp die Zeit.")]


def test_it_is_known_whether_somebody_speaks():
    listener = NameListener(Speech(*["Schönes Wetter."] * 3), "CGD", find=loud_parts)
    states: list[bool] = []
    for second in (SILENCE, SPEECH, SPEECH, SILENCE):
        listener.hear(second)
        states.append(listener.is_speech)
    assert states == [False, True, True, False]


def test_reset_forgets_what_was_heard():
    speech = Speech("Hey CGD, wie spät")
    listener = NameListener(speech, "CGD", find=loud_parts)
    hear(listener, SPEECH, SILENCE, SPEECH)
    listener.reset()
    assert hear(listener, SILENCE, SILENCE, SILENCE) == [] and len(speech.heard) == 1


def test_endless_speech_is_not_kept():
    speech = Speech(*["Und nun das Wetter."] * 6)
    listener = NameListener(speech, "CGD", find=loud_parts)
    assert hear(listener, *[SPEECH] * 70) == []
    assert {length // SAMPLE_RATE for length, _ in speech.heard} == {30}

    speech.texts = ["Hey CGD, und", "nun", "das Wetter"]
    listener.reset()
    assert hear(listener, *[SPEECH] * 95)[-1] == question("Und nun das Wetter")


def conversation(*texts: str) -> tuple[NameListener, Speech]:
    speech = Speech(*texts)
    listener = NameListener(speech, "CGD", find=loud_parts)
    listener.is_direct = True
    return listener, speech


def test_in_a_conversation_no_name_is_needed_and_the_pause_is_shorter():
    listener, _ = conversation("Wie spät ist es?", "Hey CGD, und morgen?")
    tenth = bytes(SAMPLE_RATE // 10 * 2)
    assert hear(listener, SPEECH, SILENCE) == [CALLED]
    # 1.3 s, of which the recording of a phrase already contains 0.2 s.
    assert hear(listener, tenth) == [question("Wie spät ist es?")]
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Und morgen?")]


@pytest.mark.parametrize("text", ["", "Äh.", "Hm, hm.", "Ähm ...", "Dann.", "Oh, oh, oh."])
def test_in_a_conversation_noise_is_no_question(text: str):
    listener, _ = conversation(text)
    assert hear(listener, SPEECH, SILENCE, SILENCE) == []


def test_in_a_conversation_whoever_speaks_interrupts():
    listener, speech = conversation("Nein, ich meinte", "Nein, ich meinte Italien.")
    listener.is_busy = True
    listener.says("Paris ist die Hauptstadt von Frankreich.")
    # Silent after a second already, not only at the end of the sentence.
    assert hear(listener, SPEECH) == [CALLED]
    assert hear(listener, SPEECH, SILENCE) == [CALLED]
    assert hear(listener, SILENCE) == [question("Nein, ich meinte Italien.")]
    assert not speech.texts


@pytest.mark.parametrize("text", ["Hm.", "Ähm, äh.", "Ja, genau.", "Okay.", "Ach so.", "Dann"])
def test_fillers_do_not_interrupt(text: str):
    listener, _ = conversation(*[text] * 4)
    listener.is_busy = True
    assert hear(listener, SPEECH, SILENCE, SILENCE) == []


def test_ja_is_an_answer_once_the_assistant_has_finished():
    listener, _ = conversation("Ja.")
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Ja.")]


def test_in_a_conversation_the_assistant_does_not_answer_itself():
    own = "Paris ist die Hauptstadt."
    listener, speech = conversation(*[own] * 2)
    listener.is_busy = True
    listener.says("**Paris** ist die Hauptstadt.")
    assert hear(listener, SPEECH, SILENCE) == []
    # The end of its last sentence is only recognised after it has finished.
    speech.texts = [own, own, "Und von Italien?"]
    hear(listener, SPEECH)
    listener.is_busy = False
    assert hear(listener, SILENCE, SILENCE) == []
    assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question("Und von Italien?")]


@pytest.mark.parametrize(
    "text", ["Stopp!", "Warte mal kurz.", "Moment.", "Nein, warte!", "Halt, stopp!"]
)
def test_in_a_conversation_stop_needs_no_name(text: str):
    listener, _ = conversation(*[text] * 2)
    listener.is_busy = True
    assert hear(listener, SPEECH, SILENCE) == [Heard(called=True, command=text, is_stop=True)]


@pytest.mark.parametrize("is_busy", [False, True])
@pytest.mark.parametrize("text", ["Nein, ich meinte Italien.", "Stopp!", "Wie spät ist es?"])
def test_in_the_chat_the_name_is_still_needed(text: str, is_busy: bool):
    listener = NameListener(Speech(*[text] * 5), "CGD", find=loud_parts)
    listener.is_busy = is_busy
    assert hear(listener, SPEECH, SPEECH, SILENCE, SILENCE, SILENCE) == []


def test_leaving_the_conversation_drops_an_unfinished_question():
    listener, speech = conversation("Wie spät", *["Schönes Wetter."] * 3)
    assert hear(listener, SPEECH, SILENCE) == [CALLED]
    listener.is_direct = False
    assert hear(listener, SILENCE, SPEECH, SILENCE, SILENCE) == [] and not speech.texts


def test_waiting_is_an_ordinary_question_in_the_chat():
    listener = NameListener(Speech("Hey CGD, Moment."), "CGD", find=loud_parts)
    assert hear(listener, SPEECH, SILENCE, SILENCE, SILENCE)[-1] == question("Moment.")


def test_the_voice_only_pauses_for_a_while_and_only_in_a_conversation():
    listener, _ = conversation(*["Äh."] * 9)
    listener.is_busy = True
    states: list[bool] = []
    for _ in range(5):
        listener.hear(SPEECH)
        states.append(listener.is_long)
    assert states[1] and not states[-1]
    listener.is_direct = False
    listener.hear(SPEECH + SPEECH)
    assert not listener.is_long


def asking(*texts: str) -> NameListener:
    """The conversation mode while an approval request is shown."""
    listener, _ = conversation(*texts)
    listener.is_asking = True
    return listener


@pytest.mark.parametrize("is_busy", [False, True])
@pytest.mark.parametrize("text", ["Ja.", "Erlauben.", "Nein.", "Abbrechen.", "Ja, mach das."])
def test_an_approval_request_is_answered_even_while_the_assistant_speaks(text: str, is_busy: bool):
    listener = asking(*[text] * 3)
    listener.is_busy = is_busy
    listener.says("Dafür brauche ich deine Freigabe: Klick auf „Weiter“. Soll ich das tun?")
    assert hear(listener, SPEECH, SILENCE, SILENCE)[-1] == question(text)


def test_the_assistant_does_not_permit_anything_itself():
    listener = asking(*["Erlauben."] * 2)
    listener.is_busy = True
    listener.says("Erlauben.")
    assert hear(listener, SPEECH, SILENCE, SILENCE) == []


def test_whoever_changes_their_mind_is_heard():
    listener = asking("Ja.", "Nein, nicht.")
    assert hear(listener, SPEECH, SILENCE, SPEECH, SILENCE, SILENCE)[-1] == question(
        "Ja. Nein, nicht."
    )


def test_stop_still_ends_everything():
    stop = Heard(called=True, command="Stopp!", is_stop=True)
    assert hear(asking("Stopp!"), SPEECH, SILENCE) == [stop]


def test_in_the_chat_an_answer_needs_the_name():
    listener = NameListener(Speech(*["Ja, erlauben."] * 5), "CGD", find=loud_parts)
    listener.is_asking = True
    assert hear(listener, SPEECH, SILENCE, SILENCE) == []
    for text in ("Abbrechen.", "Erlauben."):
        listener = NameListener(Speech(f"Hey CGD, {text}"), "CGD", find=loud_parts)
        listener.is_asking = True
        assert hear(listener, SPEECH, SILENCE, SILENCE) == [CALLED, question(text)]


def test_a_hint_can_only_lead_to_a_refusal():
    listener = asking("Erbrechen.", "Abbrechen!")
    assert hear(listener, SPEECH, SILENCE, SILENCE)[-1] == question("Abbrechen!")
    listener = asking("Erlaufen.", "Erlauben!")
    assert hear(listener, SPEECH, SILENCE, SILENCE)[-1] == question("Erlaufen.")
