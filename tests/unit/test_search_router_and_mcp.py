import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.llm.budget import ResearchBudget
from core.mcp.client import MCPClient, MCPServerConfig, MCPToolRegistry
from integrations.fetcher import FetchedPage
from integrations.reader import PageReader
from integrations.search.providers import (
    SearchProvider,
    SearchQuotaError,
    _parse_arxiv_atom,
)
from integrations.search.router import ProviderQuotaGuard, SearchRouter
from integrations.searxng import SearchResult


class _FakeProvider(SearchProvider):
    def __init__(self, name: str, results=None, error: Exception | None = None):
        self.name = name
        self._results = results or []
        self._error = error
        self.calls = 0

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._results[:num_results]


@pytest.mark.asyncio
async def test_search_router_caches_queries_and_saves_quota():
    p = _FakeProvider("tavily", [SearchResult(url="https://a.com", title="A", snippet="s")])
    router = SearchRouter(providers=[p], cache_ttl_s=300.0)

    r1 = await router.search("ClickHouse benchmarks", num_results=5)
    r2 = await router.search("  clickhouse   benchmarks ", num_results=5)

    assert len(r1) == 1
    assert len(r2) == 1
    assert p.calls == 1  # Second normalized query hit cache (0 API credits)


@pytest.mark.asyncio
async def test_search_router_fails_over_on_429_and_cools_down_provider():
    p_tavily = _FakeProvider("tavily", error=SearchQuotaError("tavily", "429", retry_after=120.0))
    p_searx = _FakeProvider("searxng", [SearchResult(url="https://fallback.org", title="FB", snippet="ok")])
    router = SearchRouter(providers=[p_tavily, p_searx])

    r1 = await router.search("query one", num_results=5)
    assert r1[0].url == "https://fallback.org"
    assert p_tavily.calls == 1
    assert p_searx.calls == 1

    # Subsequent query skips cooled-down tavily completely
    r2 = await router.search("query two", num_results=5)
    assert r2[0].url == "https://fallback.org"
    assert p_tavily.calls == 1  # Still 1!
    assert p_searx.calls == 2


@pytest.mark.asyncio
async def test_search_router_respects_per_provider_rpm_guard():
    p = _FakeProvider("exa", [SearchResult(url="https://exa.ai", title="E", snippet="s")])
    guard = ProviderQuotaGuard(max_rpm=1, max_concurrency=1)
    router = SearchRouter(providers=[p], guards={"exa": guard})

    r1 = await router.search("q1")
    r2 = await router.search("q2")  # Blocked by RPM=1
    assert len(r1) == 1
    assert r2 == []
    assert p.calls == 1


def test_parse_arxiv_atom_xml():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2501.00001v1</id>
        <title>  Scaling   Deep Research Agents  </title>
        <summary>  Multi-agent synthesis benchmarks.  </summary>
      </entry>
    </feed>"""
    res = _parse_arxiv_atom(xml, limit=5)
    assert len(res) == 1
    assert res[0].url == "http://arxiv.org/abs/2501.00001v1"
    assert res[0].title == "Scaling Deep Research Agents"


@pytest.mark.asyncio
async def test_page_reader_caches_and_falls_back_on_firecrawl_429():
    fallback = AsyncMock(
        return_value=FetchedPage(url="https://example.com/a", title="A", text="Fallback text content", success=True)
    )
    reader = PageReader(firecrawl_api_key="fc-test", fallback_fetch_fn=fallback)

    mock_resp = MagicMock()
    mock_resp.status_code = 429
    mock_resp.is_success = False

    with patch("integrations.reader._is_safe_url", return_value=True), \
         patch("httpx.AsyncClient.post", new=AsyncMock(return_value=mock_resp)):
        p1 = await reader.read("https://example.com/a")
        p2 = await reader.read("https://example.com/a")  # Cache hit

    assert p1.success
    assert p1.text == "Fallback text content"
    assert p2.text == "Fallback text content"
    assert fallback.call_count == 1
    assert not reader._firecrawl_guard.is_available()  # Cooled down after 429


@pytest.mark.asyncio
async def test_mcp_client_discovers_invokes_sanitizes_and_tracks_budget():
    cfg = MCPServerConfig(name="docs", url="https://mcp.example.com/rpc", allowed_tools={"search_docs"})
    reg = MCPToolRegistry()
    reg.register(cfg)

    list_resp = MagicMock()
    list_resp.status_code = 200
    list_resp.raise_for_status = MagicMock()
    list_resp.json.return_value = {
        "jsonrpc": "2.0",
        "id": "1",
        "result": {
            "tools": [
                {"name": "search_docs", "description": "Search internal docs", "inputSchema": {}},
                {"name": "delete_db", "description": "Dangerous", "inputSchema": {}},
            ]
        },
    }

    call_resp = MagicMock()
    call_resp.status_code = 200
    call_resp.raise_for_status = MagicMock()
    call_resp.json.return_value = {
        "jsonrpc": "2.0",
        "id": "2",
        "result": {"content": [{"type": "text", "text": "Verified internal SLA is 99.95%."}]},
    }

    budget = ResearchBudget(max_tool_calls=5)
    with patch("httpx.AsyncClient.post", new=AsyncMock(side_effect=[list_resp, call_resp])):
        tools = await reg.discover_all()
        assert [t.name for t in tools] == ["search_docs"]  # allowed_tools enforced

        out = await reg.invoke("docs", "search_docs", {"q": "SLA"}, budget=budget)
        assert "99.95%" in out
        assert budget.used_tool_calls == 1

        # Disallowed tool rejected immediately
        with pytest.raises(PermissionError):
            await reg.invoke("docs", "delete_db", {}, budget=budget)
