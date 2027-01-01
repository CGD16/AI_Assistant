"""An internet of a few fixed pages, so that every run finds the same."""

import re
import time
from dataclasses import dataclass

from cgd.domain.errors import ToolError
from cgd.domain.models import Origin, ToolOutput
from cgd.policy.web import canonical
from cgd.tools import web
from cgd.tools.web import WebTools


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    title: str
    excerpt: str  # what the search shows of it
    text: str


class Internet(WebTools):
    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:9")  # where nothing listens
        self.pages: list[Page] = []

    def _search(self, query: str) -> ToolOutput:
        words = set(re.findall(r"\w{4,}", query.casefold()))
        rated = [
            (sum(w in f"{p.title} {p.excerpt} {p.text}".casefold() for w in words), p)
            for p in self.pages
        ]
        found = [p for hits, p in sorted(rated, key=lambda r: -r[0]) if hits]
        if not found:
            return ToolOutput("Keine Treffer.", Origin.WEB)
        text = "\n\n".join(f"{n}. {p.title}\n{p.url}\n{p.excerpt}" for n, p in enumerate(found, 1))
        return ToolOutput(text, Origin.WEB, tuple(p.url for p in found))

    def _load(self, url: str) -> web._Page:  # pyright: ignore[reportPrivateUsage]
        page = next((p for p in self.pages if canonical(p.url) == canonical(url)), None)
        if page is None:
            raise ToolError("Die Seite antwortet mit Fehler 404.")
        return web._Page(page.url, page.title, page.text, time.monotonic())  # pyright: ignore[reportPrivateUsage]
