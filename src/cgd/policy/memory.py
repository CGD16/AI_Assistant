"""What must not be remembered, and what a search query reveals of the memory."""

import re
from collections.abc import Iterable

IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[0-9A-Z]{4}){3,7}(?: ?[0-9A-Z]{1,3})?\b")
SECRET_WORD = (
    r"(?:passwort|passwörter|password|passphrase|kennwort|geheimzahl|zugangscode"
    r"|api[- ]?key|api[- ]?schlüssel|\b(?:pin|puk|tan|cvv|cvc|token|secret))"
)
SECRETS = re.compile(
    rf"""
    {SECRET_WORD}(?![-\w]) [^.!?\n]{{0,40}}? (?: \b(?:ist|lautet|heißt|is|war)\b | [:=] ) \s* \S
    | \b(?:pin|puk|tan|cvv|cvc|geheimzahl|zugangscode)\b \D{{0,12}} \d{{3,}}
    | -----BEGIN | \beyJ[\w-]{{10,}}\.[\w-]+ | \bAKIA[0-9A-Z]{{16}}\b
    | \b(?:sk|pk|ghp|gho|ghs|glpat|xox[abp]|hf|github_pat)[-_][\w-]{{12,}}
    """,
    re.VERBOSE | re.IGNORECASE,
)
CARD = re.compile(r"(?<![\d+])(?!00)\d(?:[ -]?\d){14,18}(?!\d)")
RANDOM = re.compile(r"(?<![\w/.:~-])(?!/)(?=\S*[a-z])(?=\S*[A-Z])(?=\S*\d)[A-Za-z0-9+/=_-]{20,}")

WORD = re.compile(r"\w+")
COMMON = frozenset(
    {
        "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem", "einer", "ich",
        "sie", "wir", "ihr", "ihre", "mein", "meine", "meinen", "sein", "seine", "ist", "hat",
        "war", "wird", "mag", "will", "soll", "heißt", "wohnt", "arbeitet", "bevorzugt", "nutzt",
        "nutzer", "und", "oder", "aber", "für", "mit", "von", "bei", "auf", "aus", "nach", "vor",
        "über", "unter", "zum", "zur", "nicht", "kein", "keine", "immer", "nie", "the", "his",
        "her", "has", "likes", "lives", "works", "uses", "wants", "prefers", "user",
    }
)  # fmt: skip


def is_credential(text: str) -> bool:
    text = IBAN.sub("", text)
    return bool(
        SECRETS.search(text)
        or RANDOM.search(text)
        or any(_is_card_number(m[0]) for m in CARD.finditer(text))
    )


def revealed(query: str, facts: Iterable[str], questions: Iterable[str]) -> list[str]:
    """Words of a search query that come from the memory and not from the conversation.

    Only names, nouns and numbers count. This finds the usual case, in which the assistant adds
    what it knows, but cannot find paraphrases.
    """
    known = {
        word.casefold()
        for fact in facts
        for word in WORD.findall(fact)
        if len(word) > 2 and (word[0].isupper() or any(c.isdigit() for c in word))
    } - COMMON
    typed = {word.casefold() for question in questions for word in WORD.findall(question)}
    return [
        word
        for word in dict.fromkeys(WORD.findall(query))
        if any(_same(word.casefold(), other) for other in known)
        and not any(_same(word.casefold(), other) for other in typed)
    ]


def _same(a: str, b: str) -> bool:
    """Equal, or one begins with the other, as in "Leipzig" and "Leipziger"."""
    return a == b or (min(len(a), len(b)) > 3 and (a.startswith(b) or b.startswith(a)))


def _is_card_number(text: str) -> bool:
    digits = [int(c) for c in reversed(text) if c.isdigit()]
    total = sum(d if i % 2 == 0 else sum(divmod(2 * d, 10)) for i, d in enumerate(digits))
    return total % 10 == 0
