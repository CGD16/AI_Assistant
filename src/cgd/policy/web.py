"""Which web addresses may be loaded. The local network is never reachable for the assistant."""

import re
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address
from urllib.parse import SplitResult, urlsplit

from cgd.domain.models import Exposure

PORTS = {"http": 80, "https": 443}
NAT64 = IPv6Network("64:ff9b::/96")
IN_TEXT = re.compile(
    r"https?://[^\s<>\"„“”]+|(?<![\w@./-])(?:[\w-]+\.)+[^\W\d_]{2,}(?:/[^\s<>\"„“”]*)?", re.I
)

# Sites that nobody can use to collect what others have put into an address.
EVERYDAY = re.compile(
    r"(?:^|\.)(?:google\.(?:com|de|at|ch)|youtube\.com|bing\.com|duckduckgo\.com|ecosia\.org"
    r"|startpage\.com|wikipedia\.org|openstreetmap\.org|amazon\.(?:com|de)|bahn\.de)$"
)


def refusal(url: str) -> str | None:
    """Why the address is refused, or None. Host names still have to be resolved and checked."""
    parts = _split(url)
    if parts is None or parts.scheme not in PORTS or not parts.hostname:
        return "Das ist keine gültige Webadresse (http oder https)."
    if parts.username is not None or parts.password is not None:
        return "Adressen mit Zugangsdaten werden nicht geladen."
    if parts.port not in (None, PORTS[parts.scheme]):
        return "Nur die üblichen Ports 80 und 443 sind erlaubt."
    try:
        address = ip_address(parts.hostname)
    except ValueError:
        return None
    return None if is_public(address) else "Adressen im eigenen Netz werden nicht geladen."


def is_public(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour
        if address in NAT64:
            inner = IPv4Address(int(address) & 0xFFFFFFFF)
        if inner is not None:
            return is_public(inner)
        if address.teredo or address.is_site_local:
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def canonical(url: str) -> str:
    """Equal for spellings that lead to the same page and carry the same information."""
    parts = _split(url if "://" in url else f"https://{url}")
    if parts is None:
        return url
    host = (parts.hostname or "").removeprefix("www.").rstrip(".")
    query = f"?{parts.query}" if parts.query else ""
    return f"{host}{parts.path.rstrip('/')}{query}"


def urls_in(text: str) -> Iterator[str]:
    """Addresses in something the user typed, also without https://."""
    for match in IN_TEXT.finditer(text):
        url = match[0].rstrip(".,;:!?'*_`]}")
        if url.endswith(")") and "(" not in url:
            url = url.rstrip(").,;:!?")
        yield url


def could_reveal(url: str, exposure: Exposure) -> bool:
    """Whether a web page may have made the assistant put something private into an address.

    Only the owner of a site sees its addresses, so well-known sites and those that the user has
    named or found are harmless. Elsewhere, a query or a long code could contain anything.
    """
    if not exposure.web or is_known(url, exposure):
        return False
    parts = _split(url if "://" in url else f"https://{url}")
    if parts is None:
        return True
    host = (parts.hostname or "").rstrip(".")
    if EVERYDAY.search(host) or _is_named(host, exposure.questions):
        return False
    pieces = [*re.split(r"[/_.-]", parts.path), *host.split(".")]
    is_long = len(parts.path) > 150 or len(host) > 60
    return bool(parts.query) or is_long or any(len(piece) > 30 for piece in pieces)


def names_host(host: str, questions: tuple[str, ...]) -> bool:
    """Whether the user has mentioned the site."""
    typed = [canonical(url).partition("/")[0] for text in questions for url in urls_in(text)]
    return host.removeprefix("www.") in typed or _is_named(host, questions)


def is_known(url: str, exposure: Exposure) -> bool:
    """Whether the user has typed the address, or a search has found it."""
    known = {canonical(link) for link in exposure.links}
    known.update(canonical(link) for text in exposure.questions for link in urls_in(text))
    return canonical(url) in known


def _is_named(host: str, questions: tuple[str, ...]) -> bool:
    labels = host.split(".")
    name = labels[-2].replace("-", " ") if len(labels) > 1 else ""
    words = re.sub(r"[-_]", " ", " ".join(questions).casefold())
    return len(name) > 2 and re.search(rf"\b{re.escape(name)}\b", words) is not None


def _split(url: str) -> SplitResult | None:
    if any(c.isspace() or not c.isprintable() for c in url) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for invalid numbers
    except ValueError:
        return None
    return parts
