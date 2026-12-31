"""What stays closed even if the user opens sensitive data for a session: `.env` and SSH.

Only a grant for a project opens its `.env` files, and the model never sees their values.
"""

import re

TEMPLATES = r"(?:example|sample|template|dist)"
# Without real values: ".env.example" as well as ".example.env".
HARMLESS = re.compile(rf"\.env\.{TEMPLATES}|\.?{TEMPLATES}\.env", re.IGNORECASE)
NAMES = re.compile(
    r"\.ssh | \.env(\..+)? | .+\.env | \.envrc | id_(rsa|dsa|ecdsa|ed25519)(_sk)?(\..+)?",
    re.VERBOSE | re.IGNORECASE,
)
ENV = re.compile(r"\.env(\..+)?|.+\.env|\.envrc", re.IGNORECASE)
# In the title of a window or in a command.
MENTIONED = re.compile(
    rf"""
    (?<!example)(?<!sample)(?<!template)(?<!dist)\.env\b(?!\.{TEMPLATES}\b)
    | \.envrc\b | \.ssh\b | \bid_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?\b
    """,
    re.VERBOSE | re.IGNORECASE,
)


def is_env(name: str) -> bool:
    return bool(ENV.fullmatch(name)) and not HARMLESS.fullmatch(name)


def is_forbidden(name: str) -> bool:
    """Whether a file or folder of this name is never opened."""
    return bool(NAMES.fullmatch(name)) and not HARMLESS.fullmatch(name)
