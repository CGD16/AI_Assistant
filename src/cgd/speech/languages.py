"""Finds out which words of a text belong to which language.

A word counts as foreign if it is much more frequent in another language than in the language of
its sentence. Words that both languages have, such as "in" or "die", never switch the language.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass
from functools import lru_cache

from wordfreq import zipf_frequency

# All frequencies are on the Zipf scale: 3 is once per million words, 6 once per thousand words.
CLEARLY_MORE = 1.0
FAR_MORE = 1.5  # German texts contain "the" and "of" often, too, but only in English names
SENTENCE_MARGIN = 0.6
COMMON = 5.3  # in the language of the sentence: "in", "also", "Land"
FAMILIAR = 4.0
FUNCTION_WORD = 6.0  # in the other language: "the", "of"
LONG_RUN = 3  # as many foreign words may take a common word such as "in" along

# Words of a language that the frequencies take for foreign ones, because another has them as well.
# An "s" at the end needs no entry of its own, neither here nor below.
_OWN = {
    "de": """
        addition alert all alternative am an arrest art atom autograph bad bald band bang bare bark
        barrel bat best bin binder bit boot born brand bring bug butt chinese college curriculum
        dental desperate die dispute dressing drill drink element environment er exile exploitation
        fault fern final finite fort gang genius gift gram granite half handle happen held hell her
        hold hose hut imperial in infant infinite interim juvenile just kick kind lack lag lake last
        lateral legal lend letter list lose lost lot made man manual material met militant mine
        most muslim nasal not note noun orbital order orthodox paper pan passport plaque plot pole
        potent potential profitable rang rank rat rate relative relaxed rise rock rot salt see seen
        sensitive separate simple so sole spring stand stare stark still stop substrate such tag
        taste tell term till toll tote trunk variable vice wand war was white will wo
        """,
    "en": """
        bald bitten dies flog gross hast kilo mutter rang tag
        """,
}
# Words that are said as in English although German texts use them just as often, and which the
# German voice would say wrongly. Others, such as "Software" or "Browser", it says properly.
_BORROWED = {
    "en": """
        admin backend backup benchmark boolean bugfix cache changelog chatbot cloud compiler
        container cookie debugging django endpoint feedback frontend gaming github gitlab gmail
        handler headset hostname integer javascript kotlin launcher layout localhost logfile loop
        mixtape node outlook pipeline playlist plugin podcast proxy pytest python queue reboot
        repository roadmap rollback runtime rust sandbox scheduler scrum setup smartphone smartwatch
        sound spotify sprint stack steam streaming string swift switch template thread timeout
        toolbar toolkit trackpad typescript upgrade wallpaper whitepaper widget workspace youtube
        """,
}
_own = {language: frozenset(words.split()) for language, words in _OWN.items()}
_borrowed = {language: frozenset(words.split()) for language, words in _BORROWED.items()}

# "PullRequest" is two words. Digits belong to none.
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_HUMP = re.compile(r"(?<=[a-zß-ÿ])(?=[A-ZÀ-Þ][a-zß-ÿ])")
_SENTENCE = re.compile(r"(?<=[.!?:;])[\"“”»)]*\s+")
_ENDING = re.compile(r"\.[A-Za-z]\w{0,4}\b")
_JOINT = re.compile(r"[\s,/&+\"“”„()'’-]*")


@dataclass(frozen=True)
class Segment:
    language: str
    text: str


@dataclass
class _Word:
    start: int
    end: int
    language: str | None  # the foreign language that it could belong to
    rank: int


# How strongly a word speaks for the other language. A loose one is taken along only between two
# others, a neutral one also beside one, and only a clear one switches the language by itself.
_BASE, _SHARED, _LOOSE, _NEUTRAL, _FREQUENT, _CLEAR = range(6)


@lru_cache(maxsize=20_000)
def _frequency(word: str, language: str) -> float:
    return zipf_frequency(word, language)


def sentences(text: str, languages: Collection[str], main: str) -> list[Segment]:
    """The language of each sentence. Without a clear sign, it stays that of the one before."""
    parts: list[Segment] = []
    start = 0
    for end in [*(match.end() for match in _SENTENCE.finditer(text)), len(text)]:
        part, start = text[start:end], end
        language = _main_language(part, languages, main) or (parts[-1].language if parts else main)
        if parts and parts[-1].language == language:
            parts[-1] = Segment(language, parts[-1].text + part)
        elif part:
            parts.append(Segment(language, part))
    return parts


def _main_language(text: str, languages: Collection[str], main: str) -> str | None:
    words = [word.lower() for word in _split(text)]
    totals = dict.fromkeys(languages, 0.0)
    known = 0
    for word in words:
        found = {language: _frequency(word, language) for language in languages}
        if len(word) > 1 and any(found.values()):
            known += 1
            for language, frequency in found.items():
                totals[language] += frequency
    if not known:
        return None
    best = max(totals, key=lambda language: totals[language])
    if best != main and totals[best] - totals[main] < SENTENCE_MARGIN * known:
        return main if totals[main] else None
    return best


def _split(text: str) -> list[str]:
    return [part for word in _WORD.findall(text) for part in _HUMP.split(word)]


def divide(sentence: Segment, languages: Collection[str], main: str) -> list[Segment]:
    """Separate the foreign words. The parts, joined, give the text of the sentence again."""
    text, base = sentence.text, sentence.language
    # The voices of other languages say "Berlin" well enough.
    margin = CLEARLY_MORE if base == main else 2 * CLEARLY_MORE
    segments: list[Segment] = []
    done = 0
    for start, end, language in _foreign(_classified(text, base, languages, margin), text):
        if text[done:start].strip():
            segments.append(Segment(base, text[done:start]))
        else:
            start = done
        segments.append(Segment(language, text[start:end]))
        done = end
    rest = text[done:]
    if segments and not re.search(r"\w", rest):  # the full stop belongs to the last word
        segments[-1] = Segment(segments[-1].language, segments[-1].text + rest)
    elif rest:
        segments.append(Segment(base, rest))
    return segments


def _classified(text: str, base: str, languages: Collection[str], margin: float) -> list[_Word]:
    words: list[_Word] = []
    for match in _WORD.finditer(text):
        ending = _ENDING.match(text, match.start() - 1) if match.start() else None
        if ending and words and words[-1].end == match.start() - 1:
            words[-1].end = match.end()  # "report.py" stays together
            continue
        # "LibreOffice" is known by one of its parts, but stays together.
        forms = {match[0], *_HUMP.split(match[0])}
        found = [_classify(form, base, languages, margin) for form in forms]
        language, rank = max(found, key=lambda form: form[1])
        words.append(_Word(match.start(), match.end(), language, rank))
    return words


def _classify(
    written: str, base: str, languages: Collection[str], margin: float
) -> tuple[str | None, int]:
    word = written.lower()
    others = [language for language in languages if language != base]
    if not others or (len(written) > 1 and written.isupper()) or re.search("[äöüß]", word):
        return None, _BASE
    stem = word.removesuffix("s") if len(word) > 3 else word
    for language in others:
        if not {word, stem}.isdisjoint(_borrowed.get(language, ())):
            return language, _CLEAR
    here = _frequency(word, base)
    most = max(_frequency(word, language) for language in others)
    # "Documents" is English and French. The language that is listed first is preferred.
    language = next(x for x in others if most - _frequency(word, x) < CLEARLY_MORE)
    there = _frequency(word, language)
    more = there - here
    known = not {word, stem}.isdisjoint(_own.get(base, ()))
    if (
        known
        or (here >= COMMON and there >= COMMON and more < FAR_MORE)
        or _is_genitive(word, stem, base, language)
    ):
        return language, _SHARED
    if more >= margin and (here < COMMON or more >= FAR_MORE) and len(word) > 1:
        return language, _FREQUENT if there >= FUNCTION_WORD or len(word) < 3 else _CLEAR
    if there and more >= (0 if written[0].isupper() else CLEARLY_MORE / 2):
        return language, _NEUTRAL
    if there and here < COMMON and more > -CLEARLY_MORE / 2:
        return language, _LOOSE
    return None, _BASE


def _is_genitive(word: str, stem: str, base: str, other: str) -> bool:
    """Such as "Problems" and "Plans", which look like English plurals."""
    here = _frequency(stem, base)
    return word != stem and here >= FAMILIAR and _frequency(stem, other) - here < CLEARLY_MORE / 2


def _foreign(words: list[_Word], text: str) -> list[tuple[int, int, str]]:
    """Runs of foreign words, as start, end and language."""
    runs: list[tuple[int, int, str]] = []
    run: list[_Word] = []
    for word in [*words, None]:
        joined = (
            word is not None
            and word.rank != _BASE
            and (not run or (word.language == run[0].language))
            and (not run or _JOINT.fullmatch(text, run[-1].end, word.start) is not None)
        )
        if not joined:
            runs += _cut(run)
            run = []
        if word is not None and word.rank != _BASE:
            # "Release Note": two capitalised words in a row belong together.
            before = run[-1] if run else None
            if word.rank == _SHARED and before and before.rank != _SHARED:
                between = text[before.end : word.start]
                title = text[before.start].isupper() or before.rank == _FREQUENT
                if between == " " and title and text[word.start].isupper():
                    word.rank = _NEUTRAL
            run.append(word)
    return runs


def _cut(run: list[_Word]) -> list[tuple[int, int, str]]:
    """Without the common words at both ends, and divided at those in between."""
    if not run:
        return []
    is_long = sum(word.rank >= _FREQUENT for word in run) >= LONG_RUN
    if not is_long:
        parts: list[list[_Word]] = [[]]
        for word, after in zip(run, [*run[1:], None], strict=True):
            enclosed = parts[-1] and after and after.rank >= _NEUTRAL
            if word.rank == _SHARED or (word.rank == _LOOSE and not enclosed):
                parts.append([])
            else:
                parts[-1].append(word)
    else:
        while run[0].rank <= _LOOSE:
            run = run[1:]
        while run[-1].rank <= _LOOSE:
            run = run[:-1]
        parts = [run]
    return [
        (part[0].start, part[-1].end, part[0].language)
        for part in parts
        if part and part[0].language and (is_long or any(word.rank == _CLEAR for word in part))
    ]
