"""Checks amounts, dates and calculations of an answer against what was really read.

Everything here is computed. A model that has misread or guessed a number would confirm it.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, DivisionByZero, InvalidOperation

NUMBER = r"\d+(?:[.,'\u00a0\u202f]\d+)*"
CURRENCY = r"(?:€|\$|£|(?:euro|eur|usd|dollar|chf|franken|gbp|pfund|cent)\b)"
SCALE = re.compile(r"\s*(Tsd|Tausend|Mio|Million(?:en)?|Mrd|Milliarden?)\b", re.IGNORECASE)
SCALES = {"ts": 3, "ta": 3, "mi": 6, "mr": 9}
MONEY = re.compile(
    rf"(?P<a>{NUMBER})(?P<scale>\s*(?:Tsd|Tausend|Mio|Million(?:en)?|Mrd|Milliarden?)\b\.?)?"
    rf"\s*{CURRENCY}|(?:€|\$|£)\s*(?P<b>{NUMBER})",
    re.IGNORECASE,
)
PERCENT = re.compile(rf"(?P<a>{NUMBER})\s*(?:%|Prozent\b)", re.IGNORECASE)
DURATION = re.compile(
    rf"(?P<a>{NUMBER})\s*(?:Tagen?|Wochen?|Monaten?|Jahren?|Stunden?|Minuten?"
    r"|days?|weeks?|months?|years?|hours?|minutes?)\b",
    re.IGNORECASE,
)
ANY_NUMBER = re.compile(rf"(?<![\d.,]){NUMBER}")

MONTHS = (
    "jan", "feb", "mär|mar|mrz", "apr", "mai|may", "jun", "jul", "aug", "sep", "okt|oct", "nov",
    "dez|dec",
)  # fmt: skip
NAMES = (
    r"(?:jan(?:uar|uary)?|feb(?:ruar|ruary)?|märz|mär|mrz|mar(?:ch)?|apr(?:il)?|mai|may|jun[ie]?"
    r"|jul[iy]?|aug(?:ust)?|sept?(?:ember)?|o[kc]t(?:ober)?|nov(?:ember)?|de[zc](?:ember)?)\b"
)
DATE = re.compile(
    rf"""
    (?<![\d.])(?:
      (?P<y1>\d{{4}})-(?P<m1>\d{{2}})-(?P<d1>\d{{2}})(?!\d)
    | (?P<d2>\d{{1,2}})\.\s?(?P<m2>\d{{1,2}})\.(?:\s?(?P<y2>\d{{4}}|\d{{2}})(?![\d.]))?
    | (?P<d3>\d{{1,2}})(?:\.|st|nd|rd|th)?\s*(?P<n3>{NAMES})\.?(?:,?\s*(?P<y3>\d{{4}})\b)?
    | (?P<n4>{NAMES})\.?\s*(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?\b(?!:|\.\d)(?:,\s*(?P<y4>\d{{4}}))?
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)
TIME = re.compile(
    r"(?<![\d.,:])(?P<h>[01]?\d|2[0-4])(?::(?P<m>[0-5]\d)(?!\d)|\.(?P<n>[0-5]\d)(?=\s*(?:Uhr|h\b)))?"
    r"(?P<half>\s*[ap]\.?m\b)?(?P<unit>\s*(?:Uhr|h)\b)?",
    re.IGNORECASE,
)
WEEKDAYS = {
    word: number
    for number, words in enumerate(
        (
            "montag monday", "dienstag tuesday", "mittwoch wednesday", "donnerstag thursday",
            "freitag friday", "samstag sonnabend saturday", "sonntag sunday",
        )
    )
    for word in words.split()
}  # fmt: skip
GERMAN_DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
DAY_AND_DATE = re.compile(
    rf"\b(?P<day>{'|'.join(WEEKDAYS)})\b[\s,(]*(?:den\s|dem\s|der\s|the\s)?\s*(?={DATE.pattern})",
    re.VERBOSE | re.IGNORECASE,
)

# The head of a day in a calendar names no month, as in "DI 5: Zahnarzt".
CALENDAR_DAY = re.compile(
    r"^\W*(mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)[a-zä]*[.,]*\s*(\d{1,2})\.?"
    r"(?=:\s|\s*$|\s\(|\s\|)",
    re.IGNORECASE | re.MULTILINE,
)
SHORT_DAYS = {
    name: number
    for number, names in enumerate(
        ("mo mon", "di tue", "mi wed", "do thu", "fr fri", "sa sat", "so sun")
    )
    for name in names.split()
}  # fmt: skip
CLOSE = 14  # days around today, in which a weekday and a number mean one certain date

UNIT = r"(?:\s?(?:€|\$|£|EUR|Euro|%|km|kg|m|g|l|h|Std\.?|Stunden|Tage|Stück))?"
TERM = rf"-?{NUMBER}{UNIT}"
EQUATION = re.compile(
    rf"(?<![\w.,+*/×·÷^(])(?<!\^\s)(?P<left>{TERM}(?:\s*[+−–×·*÷/]\s*{TERM}|\s+[-:x]\s+{TERM})+)"
    rf"\s*=\s*(?P<right>{TERM})(?!\s*[+−–×·*÷/=^(]|\s[-:x]\s|[\w])",
    re.IGNORECASE,
)
UNSURE = "(?)"  # behind texts on the screen that may be misread
# Numbers and places that the program itself has added to what was on the screen.
OWN_NUMBERS = re.compile(r"^\[\d+\] | \(\d{1,4}, \d{1,4}\)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Facts:
    """The numbers, days and times that a text contains, in every way they can be read."""

    numbers: frozenset[Decimal] = frozenset()
    days: frozenset[tuple[int, int, int]] = frozenset()  # day, month and year, which may be 0
    times: frozenset[tuple[int, int]] = frozenset()

    def __or__(self, other: "Facts") -> "Facts":
        return Facts(self.numbers | other.numbers, self.days | other.days, self.times | other.times)


@dataclass(slots=True)
class Evidence:
    """What was read for an answer. Texts that may be misread are kept apart."""

    sure: Facts = field(default_factory=Facts)
    unsure: Facts = field(default_factory=Facts)

    def add(self, text: str) -> None:
        lines = [line for line in text.splitlines() if any(c.isdigit() for c in line)]
        self.sure |= facts(_plain(line for line in lines if UNSURE not in line))
        self.unsure |= facts(_plain(line for line in lines if UNSURE in line))


def calendar_days(text: str, today: date) -> Facts:
    """The dates that the heads of a calendar mean, which is open near the present day."""
    return Facts(days=frozenset((d.day, d.month, d.year) for d in days_named(text, today)))


def days_named(text: str, today: date) -> list[date]:
    near = [today + timedelta(days=n) for n in range(-CLOSE, CLOSE + 1)]
    heads = {(SHORT_DAYS[m[1].lower()], int(m[2])) for m in CALENDAR_DAY.finditer(text)}
    return [day for day in near if (day.weekday(), day.day) in heads]


def _plain(lines: Iterator[str] | Sequence[str]) -> str:
    return "\n".join(OWN_NUMBERS.sub("", line.replace(UNSURE, "").rstrip()) for line in lines)


def facts(text: str) -> Facts:
    if not any(c.isdigit() for c in text):
        return Facts()
    numbers = {value for m in ANY_NUMBER.finditer(text) for value in readings(m[0])}
    days = {day for m in DATE.finditer(text) if (day := _day(m))}
    return Facts(frozenset(numbers), frozenset(days), frozenset(_times(text)))


def unsupported(text: str, evidence: Evidence, today: date) -> tuple[list[str], list[str]]:
    """Amounts, percentages, durations, dates and times that were not read anywhere, and those
    that were only read unsurely."""
    missing: list[str] = []
    unsure: list[str] = []
    for claim, is_in in _claims(text, today):
        if not is_in(evidence.sure):
            (unsure if is_in(evidence.unsure) else missing).append(claim)
    return list(dict.fromkeys(missing)), list(dict.fromkeys(unsure))


def _claims(text: str, today: date) -> Iterator[tuple[str, "_Test"]]:
    for match in (
        *MONEY.finditer(text),
        *PERCENT.finditer(text),
        *DURATION.finditer(text),
    ):
        groups = match.groupdict()
        scale = SCALES[s.strip()[:2].lower()] if (s := groups.get("scale")) else 0
        yield match[0].strip(), _Amount(groups["a"] or groups["b"] or "", scale)
    near = {today + timedelta(days=n) for n in (-1, 0, 1)}  # known from the time of the message
    for match in DATE.finditer(text):
        if (day := _day(match)) and not any(_same_day(day, (d.day, d.month, d.year)) for d in near):
            yield match[0].strip(), _Day(day)
    without_dates = DATE.sub(lambda m: " " * len(m[0]), text)
    for match in TIME.finditer(without_dates):
        if match["m"] or match["n"]:
            for time in _time(match):
                yield match[0].strip(), _Time(time)


class _Test:
    def __call__(self, known: Facts) -> bool:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class _Amount(_Test):
    text: str
    scale: int

    def __call__(self, known: Facts) -> bool:
        """Rounded values count as well, as far as the answer states them."""
        for value in readings(self.text):
            digits = -int(value.as_tuple().exponent)  # as written, so "12,50" has two
            if value in known.numbers or value.scaleb(self.scale) in known.numbers:
                return True
            step = Decimal(1).scaleb(self.scale - digits)
            wanted = value.scaleb(self.scale)
            if any(abs(n - wanted) * 2 <= step and n % step != 0 for n in known.numbers):
                return True
        return False


@dataclass(frozen=True, slots=True)
class _Day(_Test):
    day: tuple[int, int, int]

    def __call__(self, known: Facts) -> bool:
        return any(_same_day(self.day, other) for other in known.days)


@dataclass(frozen=True, slots=True)
class _Time(_Test):
    time: tuple[int, int]

    def __call__(self, known: Facts) -> bool:
        return self.time in known.times


def readings(number: str) -> set[Decimal]:
    """The values that a number can have: "1.234" is a thousand in German, but not in English."""
    plain = re.sub(r"['\u00a0\u202f]", "", number)
    found: set[Decimal] = set()
    for thousands, point in ((".", ","), (",", ".")):
        whole, _, rest = plain.partition(point)
        groups = whole.split(thousands)
        is_grouped = len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:])
        if (is_grouped or len(groups) == 1) and (rest.isdigit() or not rest):
            found.add(Decimal("".join(groups) + (f".{rest}" if rest else "")))
    return found


def _day(match: re.Match[str]) -> tuple[int, int, int] | None:
    g = match.groupdict()
    if name := g["n3"] or g["n4"]:
        month = next(n for n, m in enumerate(MONTHS, 1) if re.match(m, name, re.IGNORECASE))
    else:
        month = int(g["m1"] or g["m2"])
    day = int(g["d1"] or g["d2"] or g["d3"] or g["d4"])
    year = int(g["y1"] or g["y2"] or g["y3"] or g["y4"] or 0)
    if 0 < year < 100:
        year += 2000
    return (day, month, year) if 1 <= day <= 31 and 1 <= month <= 12 else None


def _same_day(a: tuple[int, int, int], b: tuple[int, int, int]) -> bool:
    return a[:2] == b[:2] and (a[2] == b[2] or not a[2] or not b[2])


def _times(text: str) -> Iterator[tuple[int, int]]:
    for match in TIME.finditer(text):
        if any(match[name] for name in ("m", "n", "half", "unit")):
            yield from _time(match)


def _time(match: re.Match[str]) -> Iterator[tuple[int, int]]:
    hour, minute = int(match["h"]), int(match["m"] or match["n"] or 0)
    if half := (match["half"] or "").strip().lower():
        hour = hour % 12 + (12 if half.startswith("p") else 0)
    yield hour % 24, minute


# What contradicts itself, whatever was read


def contradictions(text: str, today: date) -> list[str]:
    """Wrong calculations, and dates with a wrong weekday or that do not exist."""
    return [*_wrong_equations(text), *_wrong_days(text, today)]


def _wrong_equations(text: str) -> Iterator[str]:
    for match in EQUATION.finditer(re.sub(r"\*\*|__", "", text)):
        results = [_value(match["left"], style) for style in ".,"]
        right = re.match(rf"-?{NUMBER}", match["right"])
        assert right
        if None in results or "%" in match[0]:
            continue
        stated = [_number(right[0], style) for style in ".,"]
        pairs = [
            (r, s) for r, s in zip(results, stated, strict=True) if r is not None and s is not None
        ]
        # Rounding as precisely as the result is written is no mistake.
        if pairs and not any(_is_rounded(result, said) for result, said in pairs):
            yield f"„{match[0].strip()}“ stimmt nicht, richtig ist {_shown(pairs[0][0])}"


def _is_rounded(result: Decimal, said: Decimal) -> bool:
    step = Decimal(1).scaleb(int(said.as_tuple().exponent))
    return result == said or (result % step != 0 and abs(result - said) < step)


def _number(text: str, thousands: str) -> Decimal | None:
    point = "," if thousands == "." else "."
    plain = re.sub(r"['\u00a0\u202f]", "", text).replace(thousands, "").replace(point, ".")
    try:
        return Decimal(plain)
    except InvalidOperation:
        return None


def _value(calculation: str, thousands: str) -> Decimal | None:
    parts = re.findall(rf"({NUMBER}){UNIT}|([-+−–×·*÷/:x])", calculation, re.IGNORECASE)
    terms: list[Decimal] = []
    operator, sign = "+", 1
    is_start = True  # where a minus belongs to the number
    for number, symbol in parts:
        if symbol:
            if is_start and symbol == "-":
                sign = -1
            else:
                operator = symbol
            is_start = True
            continue
        value = _number(number, thousands)
        if value is None:
            return None
        value, sign, is_start = value * sign, 1, False
        try:
            if operator in "×·*xX":
                terms[-1] *= value
            elif operator in "÷/:":
                terms[-1] /= value
            else:
                terms.append(value if operator == "+" else -value)
        except (DivisionByZero, InvalidOperation):
            return None
    return sum(terms, Decimal(0))


def _shown(value: Decimal) -> str:
    text = f"{value.quantize(Decimal('0.0001')).normalize():f}"
    return text.replace(".", ",")


def _wrong_days(text: str, today: date) -> Iterator[str]:
    for match in DAY_AND_DATE.finditer(text):
        found = DATE.match(text, match.end())
        day = _day(found) if found else None
        if not found or not day:
            continue
        try:
            # Without a year, the next or the last one can be meant.
            years = [day[2]] if day[2] else [today.year - 1, today.year, today.year + 1]
            real = [date(year, day[1], day[0]).weekday() for year in years if _exists(day, year)]
        except ValueError:
            continue
        if not real:
            yield f"den {found[0].strip()} gibt es nicht"
        elif WEEKDAYS[match["day"].lower()] not in real:
            right = GERMAN_DAYS[real[len(real) // 2]]
            yield f"der {found[0].strip()} ist ein {right}, kein {match['day']}"


def _exists(day: tuple[int, int, int], year: int) -> bool:
    try:
        date(year, day[1], day[0])
    except ValueError:
        return False
    return True
