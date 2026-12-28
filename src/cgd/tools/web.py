"""Internet search and reading web pages. Everything returned here was written by strangers."""

import socket
import ssl
import time
import warnings
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from ipaddress import ip_address
from threading import Lock
from typing import Annotated, Any
from urllib.parse import urljoin

import httpx
from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.models import Action, Origin, Risk, ToolCall, ToolOutput
from cgd.policy.web import canonical, is_public, refusal
from cgd.tools.arguments import Arguments

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # about a proxy library that is not needed here
    import trafilatura

MAX_RESULTS = 8
MAX_PAGE_BYTES = 3_000_000
MAX_PART_CHARS = 8000
MAX_REDIRECTS = 5
FETCH_SECONDS = 20
CACHE_SECONDS = 600
CACHED_PAGES = 10
START_SEARCH = "docker compose -f deploy/searxng/compose.yaml up -d"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; personal-assistant)",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
    "Accept-Language": "de,en;q=0.7",
}


class WebSearch(Arguments):
    """Search the internet. Returns titles, addresses and short excerpts."""

    query: Annotated[str, Field(min_length=2, max_length=300)]


class FetchUrl(Arguments):
    """Read the text of a web page. Long pages are returned in parts."""

    url: Annotated[str, Field(min_length=4, max_length=2000)]
    part: int = Field(default=1, ge=1)


@dataclass(frozen=True, slots=True)
class _Page:
    url: str
    title: str
    text: str
    loaded: float


class WebTools:
    def __init__(self, searxng_url: str):
        self._searxng = searxng_url.rstrip("/")
        self._tls = ssl.create_default_context()
        self._pages: OrderedDict[str, _Page] = OrderedDict()
        self._lock = Lock()  # tools run in threads

    def prepare(self, call: ToolCall, arguments: WebSearch | FetchUrl) -> Action:
        if isinstance(arguments, WebSearch):
            query = " ".join(arguments.query.split())
            if len(query) < 2:
                raise ToolError("Die Suchanfrage ist leer.")
            return Action(call, Risk.READ, f"Internetsuche: „{query}“", query=query)
        url = arguments.url.strip()
        if "://" not in url:
            url = f"https://{url}"
        return Action(call, Risk.READ, f"Webseite lesen: {url}", url=url)

    def execute(self, action: Action, arguments: WebSearch | FetchUrl) -> ToolOutput:
        if isinstance(arguments, WebSearch):
            return self._search(action.query)
        return self._read(action.url, arguments.part)

    # Searching

    def _search(self, query: str) -> ToolOutput:
        try:
            response = httpx.get(
                f"{self._searxng}/search",
                params={"q": query, "format": "json"},
                headers={"X-Real-IP": "127.0.0.1"},  # SearXNG logs an error without it
                timeout=15,
                trust_env=False,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.ConnectError as e:
            raise ToolError(f"Die Suchmaschine läuft nicht. Starten mit: {START_SEARCH}") from e
        except (httpx.HTTPError, ValueError) as e:
            raise ToolError(f"Die Suchmaschine antwortet nicht richtig: {_reason(e)}") from e
        results = [r for r in data.get("results", []) if refusal(r.get("url") or "") is None]
        if not results:
            if failed := data.get("unresponsive_engines"):
                names = ", ".join(str(engine[0]) for engine in failed)
                raise ToolError(f"Keine Ergebnisse, diese Suchmaschinen antworten nicht: {names}")
            return ToolOutput("Keine Treffer.", Origin.WEB)
        results = results[:MAX_RESULTS]
        text = "\n\n".join(f"{i}. {_result(r)}" for i, r in enumerate(results, 1))
        return ToolOutput(text, Origin.WEB, tuple(r["url"] for r in results))

    # Reading pages

    def _read(self, url: str, part: int) -> ToolOutput:
        page = self._page(url)
        parts = max(1, -(-len(page.text) // MAX_PART_CHARS))
        if part > parts:
            raise ToolError(f"Die Seite hat nur {parts} Teile.")
        text = page.text[(part - 1) * MAX_PART_CHARS : part * MAX_PART_CHARS]
        head = f"{page.title}\n{page.url}".strip()
        if parts > 1:
            head += f"\n(Teil {part} von {parts})"
        return ToolOutput(f"{head}\n\n{text}", Origin.WEB)

    def _page(self, url: str) -> _Page:
        key = canonical(url)
        with self._lock:
            page = self._pages.get(key)
        if page and time.monotonic() - page.loaded < CACHE_SECONDS:
            return page
        page = self._load(url)
        with self._lock:
            self._pages[key] = page
            self._pages.move_to_end(key)
            while len(self._pages) > CACHED_PAGES:
                self._pages.popitem(last=False)
        return page

    def _load(self, url: str) -> _Page:
        deadline = time.monotonic() + FETCH_SECONDS
        for _ in range(MAX_REDIRECTS + 1):
            # Every redirect is checked again, because the page decides where it leads.
            if reason := refusal(url):
                raise ToolError(reason)
            try:
                result = self._request(url, deadline)
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise ToolError(f"Die Seite ist nicht erreichbar: {_reason(e)}") from e
            if isinstance(result, _Page):
                return result
            url = urljoin(url, result)
        raise ToolError("Die Seite leitet zu oft weiter.")

    def _request(self, url: str, deadline: float) -> _Page | str:
        """The page, or the address it redirects to."""
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii")
        error: Exception | None = None
        for address in _public_addresses(host, target.port or PORT[target.scheme]):
            # Connecting to the checked address itself: a second lookup could return another one.
            # A client per request, since a reused connection might belong to another host.
            with httpx.Client(verify=self._tls, trust_env=False, timeout=10) as client:
                request = client.build_request(
                    "GET",
                    target.copy_with(host=address),
                    headers={**HEADERS, "Host": host},
                    extensions={"sni_hostname": host},
                )
                try:
                    response = client.send(request, stream=True)
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    error = e
                    if time.monotonic() > deadline:
                        break
                    continue
                try:
                    return _receive(url, response, deadline)
                finally:
                    response.close()
        raise error or httpx.ConnectError("keine Adresse")


PORT = {"http": 80, "https": 443}


def _public_addresses(host: str, port: int) -> Iterator[str]:
    try:
        found = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise ToolError(f"{host} wurde nicht gefunden.") from e
    addresses = list(dict.fromkeys(str(entry[4][0]) for entry in found))
    if not all(is_public(ip_address(address)) for address in addresses):
        raise ToolError(f"{host} führt ins eigene Netz und wird nicht geladen.")
    yield from addresses[:3]


def _receive(url: str, response: httpx.Response, deadline: float) -> _Page | str:
    if response.has_redirect_location:
        return response.headers["Location"]
    if response.is_error:
        raise ToolError(f"Die Seite antwortet mit Fehler {response.status_code}.")
    kind = response.headers.get("Content-Type", "text/html").partition(";")[0].strip().lower()
    is_html = kind in ("text/html", "application/xhtml+xml")
    if not (is_html or kind.startswith("text/") or kind.endswith(("json", "xml"))):
        raise ToolError(f"Das ist keine Textseite, sondern {kind}. PDF fehlt noch.")
    data = bytearray()
    note = ""
    for chunk in response.iter_bytes():
        data += chunk
        if len(data) > MAX_PAGE_BYTES:
            del data[MAX_PAGE_BYTES:]
            note = "\n\n[Seite zu groß, der Rest fehlt]"
            break
        if time.monotonic() > deadline:
            raise ToolError("Die Seite lädt zu langsam.")
    title, text = _extract(bytes(data), response.charset_encoding) if is_html else ("", "")
    if not is_html:
        text = _decode(bytes(data), response.charset_encoding or "utf-8")
    if not text.strip():
        raise ToolError("Die Seite enthält keinen lesbaren Text (vielleicht nur mit JavaScript).")
    return _Page(str(httpx.URL(url)), title, text.strip() + note, time.monotonic())


def _extract(data: bytes, charset: str | None) -> tuple[str, str]:
    html: Any = _decode(data, charset) if charset else data
    tree: Any = trafilatura.load_html(html)
    if tree is None:
        return "", ""
    title = " ".join((tree.findtext(".//title") or "").split())[:200]
    text = trafilatura.extract(tree, output_format="markdown", include_comments=False)
    return title, text or trafilatura.html2txt(html) or ""


def _decode(data: bytes, charset: str) -> str:
    try:
        return data.decode(charset, errors="replace")
    except LookupError:
        return data.decode(errors="replace")


def _result(result: dict[str, Any]) -> str:
    date = str(result.get("publishedDate") or "")[:10]
    title = _line(result.get("title"), 150) + (f" ({date})" if date else "")
    return f"{title}\n{result['url']}\n{_line(result.get('content'), 350)}".strip()


def _line(text: str | None, length: int) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= length else line[: length - 1] + "…"


def _reason(error: Exception) -> str:
    match error:
        case httpx.HTTPStatusError():
            return f"Fehler {error.response.status_code}"
        case httpx.TimeoutException():
            return "Zeitüberschreitung"
        case _:
            return str(error) or type(error).__name__
