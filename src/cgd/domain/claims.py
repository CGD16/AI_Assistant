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
        "list_directory", "read_file", "search_files", "search_documents", "search_conversations",
        "web_search", "fetch_url", "system_status",
        "remember", "forget", "look_at_screen", "list_windows", "read_all",
        "check_messages", "list_scheduled",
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
# These really do something in a program.
ACTING = frozenset({"click", "drag", "scroll", "read_all", "press_keys", "type_text"})
DESCRIBES = re.compile(
    r"\b(?:klick|drück|tipp)(?:e|en\ Sie)?\s+(?:(?:du|bitte|jetzt|einfach|dann|dort)\s+)*"
    r"(?:auf|in|mit|oben|unten|links|rechts)\b"
    r"|\bdu\ (?:musst|kannst|könntest|solltest)\b[^.!?\n]{0,80}\b(?:an)?klicken\b"
    r"|\bsoll\ ich\b[^.!?\n]{0,80}\b(?:(?:an)?klicken|öffnen|eingeben|tippen|drücken)\b"
    r"[^.!\n]*\?",
    re.IGNORECASE,
)
# Questions about only looking further, and hints that not everything was read.
LOOK_FURTHER = (
    r"(?:scroll\w*|(?:auf|aus)(?:zu)?klapp\w*|(?:weiter|vor|durch)?(?:zu)?les\w*"
    r"|(?:nach|an|durch|hin)(?:zu)?(?:seh|schau)\w*|(?:um|weiter)(?:zu)?blätter\w*|such\w*|filter\w*"
    r"|zusammen(?:zu)?fass\w*|(?:zur|in\ die)\ \w*ansicht)"
)
ASKS_TO_LOOK = re.compile(
    r"\b(?:soll\ ich|darf\ ich|(?:möchtest|willst)\ du|wenn\ du\ (?:möchtest|magst|willst))\b"
    rf"[^.!?\n]{{0,140}}\b{LOOK_FURTHER}\b[^.!?\n]*[?.!]",
    re.IGNORECASE,
)
# Then it is more than looking, and the question may be right.
MORE_THAN_LOOKING = re.compile(
    r"send|schick|lösch|kauf|bestell|bezahl|buch(?:e|en)\b|antwort|schließ|abmeld|einlogg|anmeld"
    r"|passw|freig|ausfüll|eintrag|speicher|verschieb",
    re.IGNORECASE,
)
UNFINISHED = re.compile(
    r"\bnicht\ (?:vollständig|ganz|komplett|alles?)\b[^.!?\n]{0,40}"
    r"\b(?:seh|sicht|les|erkenn|angezeigt)"
    r"|\b(?:seh\w*|erkenn\w*|les\w*)\b[^.!?\n]{0,60}\bnicht\ (?:vollständig|ganz|komplett)\b"
    r"|\b(?:abgeschnitten|eingeklappt)\b|\bgeht\b[^.!?\n]{0,30}\bweiter\ (?:nach\ )?unten"
    r"|\b(?:müsste|muss|müsstest|musst)\b[^.!?\n]{0,60}\bscrollen\b",
    re.IGNORECASE,
)
FIRST_PERSON = re.compile(r"\bich\s+(?:\w+\s+){0,2}$|\bhabe?\b[^.!?\n]*$", re.IGNORECASE)
CONTENTS = re.compile(
    r"zusammenfass|zusammengefasst|\bfass\w*\b.*\bzusammen\b|vorles|\blies\b|\bles(?:e|en)\b"
    r"|was (?:steht|schreibt|will)|inhalt|worum geht|summar|\bread\b|what does",
    re.IGNORECASE,
)
# Afterwards, a program is only open.
OPENING = frozenset({"open_app", "open_apps", "open_settings", "switch_to_app", "focus_window"})


# "GNOME lässt das nicht zu" is only an answer after everything was tried.
_SYSTEM = r"(?:gnome|wayland|linux|betriebssystem|system\w*|sicherheitsgründen|fensterliste)"
_CANNOT = (
    r"(?:nicht|kein\w*|verhinder\w*|verbiet\w*|blockier\w*|\w*beschränk\w*|unmöglich"
    r"|can.?not|can.t|prevents?|restrict\w*)"
)
BLAMES = re.compile(
    r"\bsystemkonfiguration"
    r"|\b(?:keinen?|nicht)\b[^.!?\n]{0,80}\b(?:system|geräte)?-?einstellung(?:en)?\b"
    r"|\b(?:system|geräte)?-?einstellung(?:en)?\b[^.!?\n]{0,80}\b(?:nicht|keinen?)\b"
    rf"|\bsystem-?\s?(?:be|ein)schränkung|\b{_SYSTEM}\b[^.!?\n]{{0,120}}\b{_CANNOT}\b|\b{_CANNOT}\b[^.!?\n]{{0,120}}\b{_SYSTEM}\b",
    re.IGNORECASE,
)
WINDOW_ORDER = re.compile(
    r"maximier|minimier|vollbild|full\s?screen|maximi[sz]e|vordergrund|nach vorn|bildschirmfüllend"
    r"|\b(?:wechsle|wechsel|switch|hol|hole|bring|zeig|zeige)\b|\bfenster\b"
    r"|lautstärke|lauter|leiser|stumm|helligkeit|heller|dunkler|wlan|wi-?fi|bluetooth|nachtlicht"
    r"|nicht stören|energie|dark\s?mode|dunkelmodus|auflösung|skalierung|einstellung|setting"
    r"|tastenkürzel|shortcut|volume|brightness|systempanel",
    re.IGNORECASE,
)
ASKS_WHY = re.compile(r"^\W*(?:warum|wieso|weshalb|was|wie|why|what|how)\b", re.IGNORECASE)
REACHING = frozenset(
    {
        "maximize_window",
        "arrange_windows",
        "switch_to_app",
        "focus_window",
        "open_app",
        "open_settings",
        "press_keys",
        "click",
        "drag",
    }
)


def blames_system(question: str, answer: str) -> bool:
    """Whether an order about a window is refused because of GNOME or Wayland."""
    is_order = bool(WINDOW_ORDER.search(question)) and not ASKS_WHY.search(question)
    return is_order and BLAMES.search(answer) is not None


_GUESS = (
    r"(?:möglicherweise|vielleicht|vermutlich|wahrscheinlich|eventuell|womöglich|offenbar"
    r"|könnte|kann sein|scheint|maybe|perhaps|probably|possibly|might|may)"
)
_VAGUE = (
    r"(?:technische\w*\s+(?:problem|grund|gründe|fehler|einschränkung)\w*|\w*modus|umgebung"
    r"|nicht (?:verfügbar|unterstützt|aktiviert|installiert)|\w*einschränkung\w*|blockiert"
    r"|wayland|gnome|system\w*|technical (?:issue|problem|reason)s?|environment|not (?:available"
    r"|supported)|restrict\w*)"
)
GUESSES = re.compile(
    rf"\b{_GUESS}\b[^.!?\n]{{0,160}}\b{_VAGUE}\b|\b{_VAGUE}\b[^.!?\n]{{0,80}}\b{_GUESS}\b",
    re.IGNORECASE,
)


def guesses_cause(question: str, answer: str) -> bool:
    """Whether a failure is explained by something general that nobody has checked."""
    return not ASKS_WHY.search(question) and GUESSES.search(answer) is not None


def asks_for_input(question: str) -> bool:
    """Whether something has to be entered in a program, not only opened."""
    return bool(INPUT.search(question))


def only_describes(answer: str) -> bool:
    """Whether the user is told, or asked, to click instead of the assistant doing it."""
    for match in DESCRIBES.finditer(answer):
        is_question = match[0].endswith("?")
        # "Ich klicke auf ..." says what was done, unlike "Klicke auf ...".
        if is_question or not FIRST_PERSON.search(answer[: match.start()][-60:]):
            return True
    return False


def asks_to_look(answer: str) -> bool:
    """Whether the user is asked for something that only reads, and so needs no question."""
    return any(not MORE_THAN_LOOKING.search(m[0]) for m in ASKS_TO_LOOK.finditer(answer))


def is_unfinished(answer: str) -> bool:
    """Whether the answer itself says that a part of the contents could not be seen."""
    return bool(UNFINISHED.search(answer))


def tells_contents(question: str) -> bool:
    """Whether the user wants to know what a message or a document says."""
    return bool(CONTENTS.search(question))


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
