"""Which web addresses may be loaded. The local network is never reachable for the assistant."""

import re
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv6Address, IPv6Network, ip_address
from urllib.parse import SplitResult, urlsplit

PORTS = {"http": 80, "https": 443}
NAT64 = IPv6Network("64:ff9b::/96")
IN_TEXT = re.compile(
    r"https?://[^\s<>\"„“”]+|(?<![\w@./-])(?:[\w-]+\.)+[^\W\d_]{2,}(?:/[^\s<>\"„“”]*)?", re.I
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


def is_named_site(url: str, question: str) -> bool:
    """Whether it is only the home page of a site that the user named, as in "Öffne YouTube"."""
    parts = _split(url)
    if parts is None or refusal(url) or parts.path not in ("", "/") or parts.query:
        return False
    labels = (parts.hostname or "").removeprefix("www.").split(".")
    name = labels[0].replace("-", " ")
    words = re.sub(r"[-_]", " ", question.casefold())
    return (
        len(labels) == 2
        and not parts.fragment
        and len(name) > 2
        and re.search(rf"\b{re.escape(name)}\b", words) is not None
    )


def _split(url: str) -> SplitResult | None:
    if any(c.isspace() or not c.isprintable() for c in url) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for invalid numbers
    except ValueError:
        return None
    return parts
