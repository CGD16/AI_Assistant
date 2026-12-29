"""Recognises answers that claim to have done something on the computer."""

import re


def _claim(participles: str) -> re.Pattern[str]:
    return re.compile(
        rf"\bich\b[^.!?\n]{{0,20}}\bhabe?\b(?P<a>[^!?\n]{{0,160}}?)\b(?:{participles})\b"
        rf"|\bhabe?\ ich\b(?P<b>[^!?\n]{{0,160}}?)\b(?:{participles})\b",
        re.IGNORECASE,
    )


ACTED = _claim(
    "gespeichert|abgelegt|angelegt|geöffnet|gestartet|verschoben|umbenannt|gelöscht|kopiert"
)
LOOKED = _claim("gesucht|durchsucht|nachgesehen|nachgeschaut")
ANNOUNCED = re.compile(
    r"\bich\ werde\b(?P<a>[^.!?\n]*)"
    r"|\bich\ (?:erstelle|verschiebe|sortiere|lege|führe|öffne|speichere|suche|schreibe|benenne"
    r"|lösche|lese|prüfe)\b(?P<b>[^.!?\n]*\b(?:jetzt|nun|dann|zuerst)\b)",
    re.IGNORECASE,
)
NEGATED = re.compile(r"\b(?:nicht|nichts|kein\w*|noch|nie)\b", re.IGNORECASE)

# These tools leave everything as it is, so their success does not confirm that something was done.
LOOKING = frozenset(
    {
        "list_directory", "read_file", "search_files", "web_search", "fetch_url", "system_status",
        "remember", "forget", "look_at_screen", "list_windows",
    }
)  # fmt: skip


INPUT = re.compile(
    r"\b(?:ein(?:zu)?geben|eingeb\w*|eingib\w*|(?:ein|ab)?(?:zu)?tipp(?:e|en|st|t)?"
    r"|(?:auf|hinein|rein)?(?:zu)?schreib(?:e|en|st|t)?|(?:be|aus)?(?:zu)?rechne[nt]?|diktier\w*|(?:ein|zu)(?:zu)?füg\w*|ein(?:zu)?tragen|drück\w*|(?:an)?klick\w*"
    r"|such(?:e|en)?\ (?:nach|dort|darin)"
    r"|type|enter|write|calculate|compute|insert|paste|press|click)\b"
    r"|\b(?:gib|gebe|füg|füge|trag|trage)\b[^.!?]*\bein\b"
    r"|\d\s*(?:[+*/×÷:-]|plus|minus|mal|geteilt)\s*\d",
    re.IGNORECASE,
)
# Afterwards, a program is only open.
OPENING = frozenset({"open_app", "switch_to_app", "focus_window"})


def asks_for_input(question: str) -> bool:
    """Whether something has to be entered in a program, not only opened."""
    return bool(INPUT.search(question))


def claims_to_act(answer: str) -> bool:
    return _claims(ACTED, answer)


def claims_to_have_looked(answer: str) -> bool:
    return _claims(LOOKED, answer)


def only_announces(answer: str, has_begun: bool) -> bool:
    """Whether the answer stops before the work, as in "Ich erstelle jetzt die Ordner:"."""
    text = answer.rstrip()
    if text.endswith("?"):
        return False  # waits for the user
    return text.endswith(":") or (has_begun and _claims(ANNOUNCED, text))


def _claims(pattern: re.Pattern[str], answer: str) -> bool:
    return any(not NEGATED.search(m["a"] or m["b"] or "") for m in pattern.finditer(answer))
