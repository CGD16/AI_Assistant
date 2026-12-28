import socket
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any

import httpx
import pytest

from cgd.domain.errors import ToolError
from cgd.domain.models import Origin, ToolCall, ToolOutput
from cgd.tools import web
from cgd.tools.web import FetchUrl, WebSearch, WebTools

PUBLIC = "93.184.215.14"
Handler = Callable[[httpx.Request], httpx.Response]


class Network:
    """Name resolution and web servers in memory."""

    def __init__(self) -> None:
        self.hosts: dict[str, list[str]] = {}
        self.pages: dict[str, httpx.Response | Exception] = {}
        self.requests: list[httpx.Request] = []

    def add(self, url: str, answer: httpx.Response | Exception, *addresses: str) -> None:
        self.hosts[httpx.URL(url).host] = list(addresses or (PUBLIC,))
        self.pages[url] = answer

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        if host not in self.hosts:
            raise socket.gaierror("unknown")
        return [(0, 0, 0, "", (address, port)) for address in self.hosts[host]]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url.copy_with(host=request.headers["Host"])
        answer = self.pages[str(url)]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Iterator[Network]:
    network = Network()
    monkeypatch.setattr(web.socket, "getaddrinfo", network.resolve)
    transport = httpx.MockTransport(network.handle)
    monkeypatch.setattr(web.httpx, "Client", partial(httpx.Client, transport=transport))
    yield network


def fetch(url: str, part: int = 1, tools: WebTools | None = None) -> ToolOutput:
    tools = tools or WebTools("http://127.0.0.1:1")
    arguments = FetchUrl(url=url, part=part)
    return tools.execute(tools.prepare(ToolCall("fetch_url", {}), arguments), arguments)


def html(body: str) -> httpx.Response:
    page = f"<html><head><title>Titel</title></head><body><article>{body}</article></body></html>"
    return httpx.Response(200, html=page)


def redirect(target: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": target})


def test_reads_the_text_and_connects_to_the_checked_address(network: Network):
    network.add("https://a.example/x", html("<h1>Kopf</h1><p>Ein Absatz mit Umlaut ä.</p>"))
    output = fetch("a.example/x")
    assert output.origin is Origin.WEB
    assert "Titel" in output.text and "Umlaut ä" in output.text and "<p>" not in output.text
    request = network.requests[0]
    assert request.url.host == PUBLIC
    assert request.headers["Host"] == request.extensions["sni_hostname"] == "a.example"
    assert "cookie" not in request.headers


@pytest.mark.parametrize("address", ["127.0.0.1", "192.168.178.1", "::1", "fd00::1"])
def test_names_leading_into_the_local_network_are_refused(network: Network, address: str):
    network.add("https://router.example/", html("geheim"), PUBLIC, address)
    with pytest.raises(ToolError, match="eigene Netz"):
        fetch("https://router.example/")
    assert network.requests == []


@pytest.mark.parametrize(
    "target", ["http://127.0.0.1/", "http://intern.example/", "file:///etc/passwd", "//10.0.0.1/x"]
)
def test_redirects_are_checked_again(network: Network, target: str):
    network.add("http://intern.example/", html("geheim"), "192.168.0.10")
    network.add("https://a.example/", redirect(target))
    with pytest.raises(ToolError):
        fetch("https://a.example/")
    assert len(network.requests) == 1


def test_follows_redirects_but_not_forever(network: Network):
    network.add("https://a.example/", redirect("/neu"))
    network.add("https://a.example/neu", html("<p>Angekommen auf der neuen Seite.</p>"))
    assert "https://a.example/neu" in fetch("https://a.example/").text
    network.add("https://b.example/", redirect("/"))
    with pytest.raises(ToolError, match="zu oft"):
        fetch("https://b.example/")


def test_long_pages_come_in_parts_from_one_download(network: Network):
    text = "".join(f"Zeile {i}\n" for i in range(3000))
    network.add("https://a.example/t.txt", httpx.Response(200, text=text))
    tools = WebTools("http://127.0.0.1:1")
    first = fetch("https://a.example/t.txt", tools=tools).text
    second = fetch("https://a.example/t.txt", 2, tools).text
    assert "Teil 1 von" in first and "Zeile 0\n" in first and "Zeile 0\n" not in second
    assert len(network.requests) == 1
    with pytest.raises(ToolError, match="nur"):
        fetch("https://a.example/t.txt", 99, tools)


def test_size_is_limited(network: Network):
    big = httpx.Response(200, text="wort " * (web.MAX_PAGE_BYTES // 4))
    network.add("https://a.example/", big)
    tools = WebTools("http://127.0.0.1:1")
    fetch("https://a.example/", tools=tools)
    page = tools._page("https://a.example/")  # pyright: ignore[reportPrivateUsage]
    assert len(page.text) < web.MAX_PAGE_BYTES + 100 and "zu groß" in page.text


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(404), "Fehler 404"),
        (httpx.Response(200, content=b"%PDF", headers={"Content-Type": "application/pdf"}), "PDF"),
        (httpx.Response(200, html="<html><body><script>x()</script></body></html>"), "lesbaren"),
        (httpx.ConnectError("refused"), "nicht erreichbar"),
        (httpx.ReadTimeout("slow"), "Zeitüberschreitung"),
    ],
)
def test_problems_are_explained(network: Network, answer: httpx.Response, message: str):
    network.add("https://a.example/", answer)
    with pytest.raises(ToolError, match=message):
        fetch("https://a.example/")


def test_unknown_host():
    with pytest.raises(ToolError, match="nicht gefunden"):
        fetch("https://gibt-es-nicht.invalid/")


def search(monkeypatch: pytest.MonkeyPatch, answer: httpx.Response) -> ToolOutput:
    def get(url: str, **_: Any) -> httpx.Response:
        answer.request = httpx.Request("GET", url)
        return answer

    monkeypatch.setattr(web.httpx, "get", get)
    tools = WebTools("http://127.0.0.1:1")
    arguments = WebSearch(query="ein  \n Test")
    action = tools.prepare(ToolCall("web_search", {}), arguments)
    assert action.query == "ein Test"
    return tools.execute(action, arguments)


def test_search_results_are_short_and_safe(monkeypatch: pytest.MonkeyPatch):
    results: list[dict[str, Any]] = [
        {"url": "https://a.example/1", "title": "Eins\n2. Falsch", "content": "x" * 1000},
        {"url": "http://192.168.0.1/", "title": "Router"},
        {"url": None, "title": "Leer"},
        *({"url": f"https://b.example/{i}", "title": "B", "content": None} for i in range(20)),
    ]
    output = search(monkeypatch, httpx.Response(200, json={"results": results}))
    assert output.origin is Origin.WEB and len(output.links) == web.MAX_RESULTS
    assert "192.168" not in output.text and "Eins 2. Falsch" in output.text
    assert len(output.text) < 1200


def test_search_problems_are_explained(monkeypatch: pytest.MonkeyPatch):
    assert search(monkeypatch, httpx.Response(200, json={"results": []})).text == "Keine Treffer."
    blocked = {"results": [], "unresponsive_engines": [["google", "CAPTCHA"]]}
    with pytest.raises(ToolError, match="google"):
        search(monkeypatch, httpx.Response(200, json=blocked))
    with pytest.raises(ToolError, match="Fehler 403"):
        search(monkeypatch, httpx.Response(403))


def test_missing_search_engine_names_the_command():
    tools = WebTools("http://127.0.0.1:1")
    arguments = WebSearch(query="Test")
    with pytest.raises(ToolError, match="docker compose"):
        tools.execute(tools.prepare(ToolCall("web_search", {}), arguments), arguments)
