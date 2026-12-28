import pytest

from cgd.config import Settings
from cgd.domain.errors import ToolError
from cgd.domain.models import ToolCall, ToolOutput
from cgd.tools.web import FetchUrl, WebSearch, WebTools

pytestmark = pytest.mark.network


def run(arguments: WebSearch | FetchUrl) -> ToolOutput:
    tools = WebTools(Settings().searxng_url)
    return tools.execute(tools.prepare(ToolCall("x", {}), arguments), arguments)


def test_search_finds_pages():
    output = run(WebSearch(query="Python programming language"))
    assert any("python.org" in link for link in output.links)


def test_reads_a_page_over_https():
    assert "Example Domain" in run(FetchUrl(url="https://example.com")).text


@pytest.mark.parametrize(
    "url", ["https://expired.badssl.com/", "https://wrong.host.badssl.com/", "http://localhost/"]
)
def test_refuses_bad_certificates_and_this_computer(url: str):
    with pytest.raises(ToolError):
        run(FetchUrl(url=url))
