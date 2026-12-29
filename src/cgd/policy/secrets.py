"""Finds credentials in texts, so that they reach neither the model nor what is saved."""

import re

from cgd.domain.grants import Grant
from cgd.policy.memory import CARD, IBAN, is_card_number, is_credential

REMOVED = "[Zugangsdaten entfernt]"
NOT_SAVED = "[Nachricht mit sensiblen Daten, nicht gespeichert]"
# Only what is certainly a secret: files are read in order to be changed.
KEYS = re.compile(
    r"""
    -----BEGIN\ [A-Z ]*PRIVATE\ KEY-----[\s\S]*?(?:-----END\ [A-Z ]*PRIVATE\ KEY-----|\Z)
    | \beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+
    | \b(?:AKIA|ASIA)[0-9A-Z]{16}\b
    | \b(?:ghp|gho|ghs|ghu|github_pat|glpat|xox[abprs]|hf)[-_][\w-]{16,}
    | \bsk[-_](?:ant|proj|live|test|or)[-_][\w-]{12,} | \bsk-[A-Za-z0-9]{32,}
    | \bAIza[\w-]{35}\b
    """,
    re.VERBOSE,
)
# On the screen, the label and the value are often all there is.
LABELLED = re.compile(
    r"(?i)\b(passwor[dt]|passphrase|kennwort|geheimzahl|zugangscode|pin|puk|tan|cvv|cvc|token|"
    r"secret|api[-_ ]?key|api[- ]?schlüssel)(\s*[:=]\s*)(\S+)"
)


def without_keys(text: str) -> str:
    """For files and the output of programs."""
    return KEYS.sub(REMOVED, text)


def without_secrets(text: str, grant: Grant | None = None) -> str:
    """For what is on the screen, also bank details. What a grant covers stays."""
    if not (grant and grant.logins):
        text = LABELLED.sub(rf"\1\2{REMOVED}", without_keys(text))
    if grant and grant.finances:
        return text
    text = IBAN.sub(REMOVED, text)
    return CARD.sub(lambda m: REMOVED if is_card_number(m[0]) else m[0], text)


def for_saving(text: str) -> str:
    """What may be kept of a message that the user wrote while sensitive data were open."""
    safe = without_secrets(text)
    return NOT_SAVED if is_credential(safe.replace(REMOVED, "")) else safe


def is_secret_text(text: str) -> bool:
    """Whether the assistant must not type it."""
    return bool(KEYS.search(text) or IBAN.search(text) or is_credential(text))
