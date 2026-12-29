"""Rewrites Markdown so that it can be read aloud, and says which part is in which language."""

import re
from collections.abc import Callable, Collection

from cgd.speech.languages import Segment, divide, sentences
from cgd.speech.voices import MAIN_LANGUAGE, VOICES

MONTHS = [
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
]
_ONES = (
    *("", "ein", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf"),
    *("zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"),
)
_TENS = "zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split()  # noqa: SIM905
_IRREGULAR = {1: "erst", 3: "dritt", 7: "siebt", 8: "acht"}
# Only what the voice reads wrongly. The spaces in "z. B." are optional.
ABBREVIATIONS = {
    "z. B.": "zum Beispiel",
    "d. h.": "das heißt",
    "u. a.": "unter anderem",
    "u. U.": "unter Umständen",
    "i. d. R.": "in der Regel",
    "o. Ä.": "oder Ähnliches",
    "v. a.": "vor allem",
    "s. o.": "siehe oben",
    "s. u.": "siehe unten",
    "bzw.": "beziehungsweise",
    "usw.": "und so weiter",
    "etc.": "et cetera",
    "ca.": "circa",
    "ggf.": "gegebenenfalls",
    "evtl.": "eventuell",
    "inkl.": "inklusive",
    "exkl.": "exklusive",
    "zzgl.": "zuzüglich",
    "vgl.": "vergleiche",
    "sog.": "sogenannte",
    "Nr.": "Nummer",
    "Abs.": "Absatz",
    "Dr.": "Doktor",
    "Prof.": "Professor",
    "Std.": "Stunden",
    "Min.": "Minuten",
    "min.": "Minuten",
    "Sek.": "Sekunden",
    "Mio.": "Millionen",
    "Mrd.": "Milliarden",
    "Tel.": "Telefon",
    "Str.": "Straße",
}
UNITS = {
    "%": "Prozent",
    "€": "Euro",
    "EUR": "Euro",
    "$": "Dollar",
    "USD": "Dollar",
    "°C": "Grad Celsius",
    "°": "Grad",
    "km/h": "Kilometer pro Stunde",
    "km": "Kilometer",
    "cm": "Zentimeter",
    "mm": "Millimeter",
    "m²": "Quadratmeter",
    "m": "Meter",
    "kg": "Kilogramm",
    "g": "Gramm",
    "l": "Liter",
    "ml": "Milliliter",
    "kWh": "Kilowattstunden",
    "W": "Watt",
    "TB": "Terabyte",
    "GB": "Gigabyte",
    "GiB": "Gibibyte",
    "MB": "Megabyte",
    "MiB": "Mebibyte",
    "KB": "Kilobyte",
    "kB": "Kilobyte",
    "h": "Stunden",
    "min": "Minuten",
    "s": "Sekunden",
    "ms": "Millisekunden",
}
DAYS = {
    "Mo": "Montag",
    "Di": "Dienstag",
    "Mi": "Mittwoch",
    "Do": "Donnerstag",
    "Fr": "Freitag",
    "Sa": "Samstag",
    "So": "Sonntag",
}
SYMBOLS = {
    "≈": "ungefähr ",
    "~": "ungefähr ",
    "≥": " mindestens ",
    "≤": " höchstens ",
    "×": " mal ",
    "§": "Paragraf ",
}

_DAY = "|".join(DAYS)


def _alternatives(words: dict[str, str]) -> str:
    longest_first = sorted(words, key=len, reverse=True)
    return "|".join(re.escape(word).replace(r"\ ", r"\s?") for word in longest_first)


def _abbreviation(match: re.Match[str]) -> str:
    written = re.sub(r"\s", "", match[0])
    text = next(text for short, text in ABBREVIATIONS.items() if short.replace(" ", "") == written)
    # These often end a sentence, whose full stop would otherwise be lost.
    after = match.string[match.end() :]
    ends = written in ("usw.", "etc.", "min.") and re.match(r"\s+[A-ZÄÖÜ]", after)
    return f"{text}." if ends else text


def _words(number: int) -> str:
    """Up to 999,999. The voice reads the digits 34 as "vier und dreißig", which is unclear."""
    if number < 20:
        return _ONES[number]
    if number < 100:
        ones = _ONES[number % 10]
        return f"{ones}{'und' if ones else ''}{_TENS[number // 10 - 2]}"
    size, name = (100, "hundert") if number < 1000 else (1000, "tausend")
    return f"{_words(number // size)}{name} {_words(number % size)}".strip()


def _number(match: re.Match[str]) -> str:
    number = int(match[0])
    if number < 21 or match[0][0] == "0":
        return match[0]
    if 1100 <= number < 2000:  # as in years; also usual for amounts
        words = f"{_words(number // 100)}hundert {_words(number % 100)}".strip()
    else:
        words = _words(number)
    return f"{words}s" if number % 100 == 1 else words


def _decimal(match: re.Match[str]) -> str:
    return f"{match[1]} Komma {' '.join(match[2])}"


def _day(match: re.Match[str]) -> str:
    """The voice takes the full stop of "28. Dezember" for the end of a sentence."""
    article, day = (match[1] or "").lower(), int(match[2])
    if not 1 <= day <= 31:
        return match[0]
    stem = _IRREGULAR.get(day, _words(day) + ("t" if day < 20 else "st"))
    ending = "e" if article in ("der", "die", "das") else "en" if article else "er"
    return f"{match[1] or ''} {stem}{ending} ".lstrip()


def _date(match: re.Match[str]) -> str:
    day, month = int(match[1]), int(match[2])
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return match[0]
    return f"{day}. {MONTHS[month - 1]}" + (f" {match[3]}" if match[3] else "")


def _iso_date(match: re.Match[str]) -> str:
    if not (1 <= int(match[2]) <= 12 and 1 <= int(match[3]) <= 31):
        return match[0]
    return f"{int(match[3])}. {MONTHS[int(match[2]) - 1]} {match[1]}"


def _time(match: re.Match[str]) -> str:
    minutes = int(match[2])
    return f"{int(match[1])} Uhr" + (f" {minutes}" if minutes else "")


def _amount(match: re.Match[str]) -> str:
    cents = match[2]
    return f"{match[1]} {UNITS[match[3]]}" + (f" {int(cents)}" if int(cents) else "")


def _path(match: re.Match[str]) -> str:
    """Of a path, only the last part is useful to a listener."""
    return match[0].rstrip("/").rsplit("/", 1)[-1]


def _host(match: re.Match[str]) -> str:
    return re.sub(r"^www\.", "", match[1])


_Rule = tuple[str, str | Callable[[re.Match[str]], str]]

_ARTICLE = r"(?i:\b(am|im|vom|zum|beim|dem|den|des|ab|bis|seit|der|die|das)\s+)"

_LINE: list[_Rule] = [
    (r"^\s*(?:#{1,6}\s+|>\s?|[-*+]\s+(?:\[[ xX]\]\s+)?)+", ""),
    (r"^\s*(?:[-*_]\s*){3,}$", ""),
    (r"!\[([^\]]*)\]\([^)]*\)", r"\1"),
]
# For every language.
_TEXT: list[_Rule] = [
    (r"(?<=[.!?])\s+[*_]*Quellen?[*_]*\s*:.*$", ""),
    (r"\[([^\]]+)\]\([^)]*\)", r"\1"),
    (r"<?https?://([^/\s>)]+)[^\s>)]*>?", _host),
    (r"(?<=\d)\s?[*x×]\s?(?=\d)", " × "),
    (r"[`*]+|~~|(?<!\w)_+|_+(?!\w)", ""),
    (r"(?<![\w/.])(?:~|\.{1,2})?/(?:[\w.\-]+/)*[\w.\-]*\w/?", _path),
    (r"(?<![\w/.])[^\W\d][\w.\-]*/(?:[\w.\-]+/)*[\w\-]+\.[a-z]\w{0,4}\b", _path),
    (r"(?<=\w)_(?=\w)", " "),
    # Emoji and other pictures, their modifiers included.
    (r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]", ""),
    (r"[→⇒]", ", "),
]
# The voices of other languages read numbers and dates without help.
_GERMAN: list[_Rule] = [
    (r"\b(\d{4})-(\d\d)-(\d\d)\b", _iso_date),
    (r"\b(\d{1,2})\.\s?(\d{1,2})\.(?:\s?(\d{4})\b)?(?!\d)", _date),
    (rf"{_ARTICLE}(\d{{1,2}})\.\s+(?=\w)", _day),
    (rf"()(?<![\w.,])(\d{{1,2}})\.\s?(?=(?:{'|'.join(MONTHS)})\b)", _day),
    (r"\b([01]?\d|2[0-3])[:.]([0-5]\d)(?=\s?(?:Uhr|[-–]))(?:\s?Uhr)?", _time),
    (r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!:)(?:\s?Uhr)?", _time),
    (r"(?<![\d.])\d{1,3}(?:\.\d{3}){1,2}(?!\d|\.\d)", lambda m: m[0].replace(".", "")),
    (r"\b(\d+),(\d\d)\s?(€|EUR|\$|USD)(?!\w)", _amount),
    (rf"\b({_DAY})\.?\s?[-–]\s?({_DAY})\b\.?", lambda m: f"{DAYS[m[1]]} bis {DAYS[m[2]]}"),
    (rf"\b({_DAY})\.(?=,?\s)", lambda m: DAYS[m[1]]),
    (r"(?<=\d)\s?[–]\s?(?=\d)|(?<=\d)-(?=\d+\s?(?:Uhr|%|€))|(?<= Uhr)\s?[-–]\s?(?=\d)", " bis "),
    (r"(?<=\d)x\b", " mal"),
    (r"(?<![\w)])[-−](?=\d)", "minus "),
    (rf"(?<![\w.])(?:{_alternatives(ABBREVIATIONS)})", _abbreviation),
    (rf"(?<=\d)\s?({_alternatives(UNITS)})(?!\w)", lambda m: f" {UNITS[m[1]]}"),
    (r"\bS\.\s?(?=\d)", "Seite "),
    (r"(?<=\d)\s?ff\.", " folgende"),
    (_alternatives(SYMBOLS), lambda m: SYMBOLS[m[0]]),
    (r"(?<![\w.,])(\d+),(\d+)\b(?![.,]\d)", _decimal),
    (r"(?<![\w.,:/])\d{2,6}(?!\w|[.,:/]\d)", _number),
]
_REWRITING = {"de": _GERMAN}
_END: list[_Rule] = [
    (r"\s[-–—]\s", ", "),
    (r"[|\\<>{}\[\]^]", " "),
    (r"\s+", " "),
    (r"\s+(?=[,.;:!?])", ""),
]


def _apply(rules: list[_Rule], text: str) -> str:
    for pattern, replacement in rules:
        text = re.sub(pattern, replacement, text)
    return text


# Text arrives in parts, so every line is judged by itself: one that begins with "Quellen:",
# or one that contains only links.
_LINK = r"(?:\[[^\]]+\]\([^)]*\)|<?https?://\S+)"
_SOURCES = re.compile(rf"Quellen?\b[*_]*\s*:|(?:\d+\.\s+)?{_LINK}(?:[\s,;|·]+{_LINK})*\.?$")


def segments(markdown: str, languages: Collection[str] = tuple(VOICES)) -> list[Segment]:
    """What is said for this text, divided by language. Empty if there is nothing worth saying."""
    found: list[Segment] = []
    for line in markdown.splitlines():
        line = _apply(_LINE, line)
        plain = line.strip(" *_")
        if re.fullmatch(r"[\s|:\-]*", line) or _SOURCES.match(plain):
            continue
        if plain.startswith("|"):
            line = ", ".join(cell.strip() for cell in plain.strip("|").split("|") if cell.strip())
        line = _apply(_TEXT, line).strip()
        parts = [
            Segment(part.language, _apply([*_REWRITING.get(part.language, ()), *_END], part.text))
            for part in sentences(line, languages, MAIN_LANGUAGE)
        ]
        text = "".join(part.text for part in parts).rstrip()
        if not re.search(r"\w", text):
            continue
        # Without a full stop, the voice would run into the next line.
        end = " " if text[-1] in ".!?:,;" else ". "
        parts[-1] = Segment(parts[-1].language, parts[-1].text.rstrip() + end)
        for part in parts:
            _join(found, divide(part, languages, MAIN_LANGUAGE))
    if found:
        found[0] = Segment(found[0].language, found[0].text.lstrip())
        found[-1] = Segment(found[-1].language, found[-1].text.rstrip())
    return found


def _join(found: list[Segment], more: list[Segment]) -> None:
    """Every change of the voice can be heard, so there are only the necessary ones."""
    for segment in more:
        if found and found[-1].language == segment.language:
            found[-1] = Segment(segment.language, found[-1].text + segment.text)
        else:
            found.append(segment)


def speakable(markdown: str) -> str:
    return "".join(segment.text for segment in segments(markdown))
