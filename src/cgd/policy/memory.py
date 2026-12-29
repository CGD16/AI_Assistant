"""What must not be remembered."""

import re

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


def is_credential(text: str) -> bool:
    text = IBAN.sub("", text)
    return bool(
        SECRETS.search(text)
        or RANDOM.search(text)
        or any(is_card_number(m[0]) for m in CARD.finditer(text))
    )


def is_card_number(text: str) -> bool:
    digits = [int(c) for c in reversed(text) if c.isdigit()]
    total = sum(d if i % 2 == 0 else sum(divmod(2 * d, 10)) for i, d in enumerate(digits))
    return total % 10 == 0
