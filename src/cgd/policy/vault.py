"""Shows files with credentials to the model with references in place of the values.

A reference such as ‹geheim:API_KEY› says that there is something and what it is called. When the
model writes it back, the program puts the real value in its place again. So the model can work
with such a file without ever knowing what must not get out.
"""

import base64
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any, cast
from urllib.parse import quote

from cgd.domain.errors import ToolError

REFERENCE = re.compile(r"‹geheim(?::([^›\n]*))?›")
NAMELESS = "‹geheim›"
MIN_CHARS = 5  # anything shorter would also be found where it means something else
MIN_TOKEN = 8

SECRETISH = re.compile(
    r"pass|pwd|\bpin\b|token|secret|key|cred|auth|priv|salt|cert|sign|dsn|login|cookie|session|jwt"
    r"|hook|connection|geheim|kennw|schlüssel",
    re.IGNORECASE,
)
# Everything that does not obviously look like a setting is hidden.
HARMLESS = re.compile(
    r"""
    | true | false | yes | no | on | off | null | none | \d{1,5}(?:\.\d{1,3})? | [a-z][a-z_-]{0,11}
    | (?:https?://)?
      (?:localhost | (?:\d{1,3}\.){3}\d{1,3} | (?:[a-z][a-z-]{0,20}\.){1,3}[a-z]{2,6})
      (?::\d{1,5})? (?:/(?:[a-z]{1,12}|v\d))? /?
    """,
    re.VERBOSE | re.IGNORECASE,
)
ENTRY = re.compile(
    r"""^(?P<before>[-+]?\s*(?:-\s+)?(?:\#+\s*)?(?:export\s+|set\s+)?["']?)
    (?P<name>[A-Za-z_][\w.-]*)(?P<sign>["']?\s*(?:=|:(?=\s|$))\s*)(?P<value>.*?)(?P<after>\s*,?\s*)$""",
    re.VERBOSE,
)
# Structure without contents, also of a comparison of two versions.
FRAME = re.compile(
    r"[-+]?[\s\[\]{}(),]*|\[[\w. -]{1,40}\]|(?:---|\+\+\+) (?:vorher|nachher)|@@.*@@"
)
COMMENT = re.compile(r"[-+]?\s*(?:#|//|;)[^\d:=]*")


def mask(text: str) -> str:
    """The text of a protected file, with references in place of what could be a secret."""
    return "\n".join(line for line, _, _ in _lines(text)) + ("\n" if text.endswith("\n") else "")


def names(text: str) -> tuple[str, ...]:
    """What is referred to, for the list of actions. Never a value."""
    return tuple(dict.fromkeys(m[1] or "ohne Namen" for m in REFERENCE.finditer(text)))


def restore(text: str, original: str) -> str:
    """Put the real values of a file back in the place of their references."""
    raw = {name: value for _, name, value in _lines(original) if name}

    def value(match: re.Match[str]) -> str:
        if match[1] in raw:
            return raw[match[1]]
        raise ToolError(
            f"{match[0]} gibt es in dieser Datei nicht. Ein Verweis steht nur für einen Wert, der "
            "schon darin ist. Ändere einzelne Stellen mit edit_file. In andere "
            "Dateien gehört er nicht: Programme lesen den Wert aus der Umgebung oder aus der .env."
        )

    return REFERENCE.sub(value, text)


def secrets_in(text: str) -> dict[str, str]:
    """The hidden values of a protected file, each with its reference."""
    found: dict[str, str] = {}
    for line, name, raw in _lines(text):
        if name:
            value = raw.strip().strip("\"'")
            for form in (raw.strip(), value, re.split(r"\s+#", value)[0].strip("\"' ")):
                found.setdefault(form, _reference(name))
            # The password inside an address is a secret of its own.
            if inner := re.search(r"://[^:/@\s]*:([^@\s]+)@", value):
                found.setdefault(inner[1], _reference(name))
            if "://" in value:  # an address may contain a code
                for part in re.split(r"[/?&=#]", value.partition("://")[2])[1:]:
                    if len(part) >= MIN_TOKEN and not part.isalpha():
                        found.setdefault(part, _reference(name))
        elif NAMELESS in line:
            for token in re.findall(r"[^\s\"',;:={}\[\]()]+", raw):
                # An ordinary word would be hidden in every sentence.
                if len(token) >= MIN_TOKEN and (len(token) >= 12 or not token.isalpha()):
                    found.setdefault(token, NAMELESS)
    try:
        content = json.loads(text)
    except ValueError:
        content = None
    for name, value in _strings(content):
        if not _is_harmless(name, value):
            found.setdefault(value, _reference(name) if name else NAMELESS)
    return {value: ref for value, ref in found.items() if len(value) >= MIN_CHARS}


def conceal(text: str, secrets: Mapping[str, str]) -> str:
    """Hide known values wherever they turn up, for example in the output of a program."""
    for value in sorted(secrets, key=len, reverse=True):
        for form in _spellings(value):
            text = text.replace(form, secrets[value])
    return text


def _spellings(value: str) -> Iterable[str]:
    yield value
    if (quoted := quote(value, safe="")) != value:
        yield quoted
    if (escaped := json.dumps(value)[1:-1]) != value:
        yield escaped
    if len(value) >= MIN_TOKEN:
        yield base64.b64encode(value.encode()).decode().rstrip("=")


def _reference(name: str) -> str:
    return f"‹geheim:{name}›"


def _is_harmless(name: str, value: str) -> bool:
    value = value.strip()
    if value[:1] in ("'", '"'):
        if len(value) < 2 or value[-1] != value[0]:
            return False  # goes on in the next line
        value = value[1:-1]
    return not SECRETISH.search(name) and HARMLESS.fullmatch(value) is not None


def _lines(text: str) -> Iterable[tuple[str, str, str]]:
    """Each line as it is shown, with the name and the original of what is hidden in it."""
    known: dict[str, list[str]] = {}
    for line in text.splitlines():
        entry = ENTRY.match(line)
        if entry:
            name, raw = entry["name"], entry["value"]
            if (
                FRAME.fullmatch(raw)
                or REFERENCE.fullmatch(raw.strip("\"'"))
                or _is_harmless(name, raw)
            ):
                yield line, "", ""
                continue
            # The same name may occur several times, for example in sections.
            values = known.setdefault(name, [])
            if raw not in values:
                values.append(raw)
            number = values.index(raw) + 1
            name = name if number == 1 else f"{name}#{number}"
            shown = entry["before"] + entry["name"] + entry["sign"] + _reference(name)
            yield shown + entry["after"], name, raw
        elif (
            FRAME.fullmatch(line)
            or REFERENCE.fullmatch(line.strip())
            or COMMENT.fullmatch(line)
            and not SECRETISH.search(line)
        ):
            yield line, "", ""
        else:
            yield NAMELESS, "", line


def _strings(content: Any, name: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(content, dict):
        for key, value in cast(dict[str, Any], content).items():
            yield from _strings(value, key)
    elif isinstance(content, list):
        for value in cast(list[Any], content):
            yield from _strings(value, name)
    elif isinstance(content, str):
        yield name, content
