"""
Pluggable async Search Providers for Vanta RaaS.

All providers return Vanta's canonical `SearchResult(url, title, snippet)` and raise
`SearchQuotaError` on HTTP 402/429 so `SearchRouter` can immediately place the
provider on cooldown and fail over to the next healthy backend.
"""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from typing import Optional

import httpx

from integrations.searxng import SearchResult, search_searxng

logger = logging.getLogger(__name__)


class SearchQuotaError(RuntimeError):
    """Raised when a search provider returns 402/429 (rate-limited or quota exhausted)."""

    def __init__(self, provider: str, message: str, retry_after: float = 60.0, hard_quota: bool = False):
        super().__init__(message)
        self.provider = provider
        self.retry_after = retry_after
        self.hard_quota = hard_quota


class SearchProvider(ABC):
    name: str = "base"
    default_rpm: int = 30
    default_concurrency: int = 4

    @abstractmethod
    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        ...


class TavilySearchProvider(SearchProvider):
    name = "tavily"
    default_rpm = 30
    default_concurrency = 3

    def __init__(self, api_key: str, search_depth: str = "basic", timeout: float = 20.0):
        self.api_key = api_key
        self.search_depth = search_depth
        self.timeout = timeout

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        payload = {
            "api_key": self.api_key,
            "query": query,
            "max_results": max(1, min(10, num_results)),
            "search_depth": self.search_depth,
            "include_answer": False,
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post("https://api.tavily.com/search", json=payload)

        if resp.status_code in (402, 429):
            retry = _parse_retry_after(resp.headers.get("retry-after"), default=60.0)
            raise SearchQuotaError(
                self.name,
                f"Tavily HTTP {resp.status_code}: {resp.text[:200]}",
                retry_after=retry,
                hard_quota=(resp.status_code == 402),
            )
        resp.raise_for_status()
        data = resp.json()
        return [
            SearchResult(
                url=item.get("url", ""),
                title=item.get("title", ""),
                snippet=item.get("content", ""),
            )
            for item in data.get("results", [])[:num_results]
            if item.get("url")
        ]


class ExaSearchProvider(SearchProvider):
    name = "exa"
    default_rpm = 25
    default_concurrency = 3

    def __init__(self, api_key: str, timeout: float = 20.0):
        self.api_key = api_key
        self.timeout = timeout

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        headers = {"x-api-key": self.api_key, "Content-Type": "application/json"}
        payload = {
            "query": query,
            "numResults": max(1, min(10, num_results)),
            "type": "auto",
            "contents": {"highlights": {"maxCharacters": 500}},
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post("https://api.exa.ai/search", json=payload, headers=headers)

        if resp.status_code in (402, 429):
            retry = _parse_retry_after(resp.headers.get("retry-after"), default=60.0)
            raise SearchQuotaError(
                self.name,
                f"Exa HTTP {resp.status_code}: {resp.text[:200]}",
                retry_after=retry,
                hard_quota=(resp.status_code == 402),
            )
        resp.raise_for_status()
        data = resp.json()
        results: list[SearchResult] = []
        for item in data.get("results", [])[:num_results]:
            url = item.get("url", "")
            if not url:
                continue
            highlights = item.get("highlights") or []
            snippet = " ".join(highlights) if isinstance(highlights, list) else str(item.get("text", "")[:500])
            results.append(SearchResult(url=url, title=item.get("title", ""), snippet=snippet))
        return results


class SearXNGSearchProvider(SearchProvider):
    name = "searxng"
    default_rpm = 60
    default_concurrency = 6

    def __init__(self, base_url: str):
        self.base_url = base_url

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        return await search_searxng(query, self.base_url, num_results=num_results)


class ArxivSearchProvider(SearchProvider):
    """Free academic preprint search (polite 20 RPM pacing per arXiv guidelines)."""
    name = "arxiv"
    default_rpm = 20
    default_concurrency = 2

    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        params = {
            "search_query": f"all:{query}",
            "start": 0,
            "max_results": max(1, min(10, num_results)),
            "sortBy": "relevance",
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get("https://export.arxiv.org/api/query", params=params)

        if resp.status_code == 429:
            raise SearchQuotaError(self.name, "arXiv HTTP 429", retry_after=30.0)
        resp.raise_for_status()
        return _parse_arxiv_atom(resp.text, num_results)


class DuckDuckGoSearchProvider(SearchProvider):
    """Zero-key open-web search via DuckDuckGo HTML endpoint (no API key required)."""

    name = "duckduckgo"
    default_rpm = 20
    default_concurrency = 2

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        import re
        from urllib.parse import parse_qs, unquote, urlparse

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
        clean_q = re.sub(r"\s+", " ", (query or "").strip())[:180]
        if not clean_q:
            return []

        async with httpx.AsyncClient(timeout=self.timeout, headers=headers, follow_redirects=True) as client:
            resp = await client.post("https://html.duckduckgo.com/html/", data={"q": clean_q})

        if resp.status_code in (202, 429):
            raise SearchQuotaError(self.name, f"DuckDuckGo HTTP {resp.status_code}", retry_after=30.0)
        resp.raise_for_status()
        html = resp.text

        results: list[SearchResult] = []
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
            for block in soup.select(".result"):
                a = block.select_one("a.result__a")
                if not a:
                    continue
                raw_href = a.get("href") or ""
                url = raw_href
                if "uddg=" in raw_href:
                    qs = parse_qs(urlparse(raw_href).query)
                    if qs.get("uddg"):
                        url = unquote(qs["uddg"][0])
                if not url.startswith(("http://", "https://")):
                    continue
                title = a.get_text(" ", strip=True)
                snip_el = block.select_one(".result__snippet")
                snippet = snip_el.get_text(" ", strip=True) if snip_el else ""
                results.append(SearchResult(url=url, title=title, snippet=snippet[:600]))
                if len(results) >= num_results:
                    break
        except Exception:
            for match in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
                raw_href, raw_title = match.group(1), match.group(2)
                url = raw_href
                if "uddg=" in raw_href:
                    qs = parse_qs(urlparse(raw_href).query)
                    if qs.get("uddg"):
                        url = unquote(qs["uddg"][0])
                if not url.startswith(("http://", "https://")):
                    continue
                title = re.sub(r"<[^>]+>", "", raw_title).strip()
                results.append(SearchResult(url=url, title=title, snippet=""))
                if len(results) >= num_results:
                    break

        return results


class WikipediaSearchProvider(SearchProvider):
    """Official MediaWiki API fallback when SearXNG/Tavily/Exa are unavailable."""
    name = "wikipedia"
    default_rpm = 30
    default_concurrency = 3

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def search(self, query: str, num_results: int = 5) -> list[SearchResult]:
        headers = {"User-Agent": "VantaDeepResearch/2.0 (https://github.com/obhisaysavi/Vanta)"}

        async def _query_wiki(q: str) -> list[dict]:
            params = {
                "action": "query",
                "list": "search",
                "srsearch": q,
                "srlimit": max(1, min(10, num_results)),
                "format": "json",
                "utf8": 1,
            }
            async with httpx.AsyncClient(timeout=self.timeout, headers=headers) as client:
                resp = await client.get("https://en.wikipedia.org/w/api.php", params=params)
            if resp.status_code == 429:
                raise SearchQuotaError(self.name, "Wikipedia HTTP 429", retry_after=30.0)
            resp.raise_for_status()
            return resp.json().get("query", {}).get("search", [])

        items = await _query_wiki(query)
        if len(items) < 2:
            # Retry with concise high-signal keywords (strip years, question words, and boilerplate)
            import re
            stop = {
                "what", "when", "where", "which", "about", "current", "state", "evidence",
                "regarding", "major", "challenges", "bottlenecks", "counterarguments",
                "quantitative", "metrics", "timelines", "details", "production", "pitfalls",
                "recommendations", "context", "last", "years", "overview", "analysis",
                "2023", "2024", "2025", "2026", "the", "and", "for", "with", "from", "how",
            }
            tokens = [t for t in re.findall(r"[A-Za-z0-9\-]{3,}", query) if t.lower() not in stop]
            short_q = " ".join(tokens[:4])
            if short_q and short_q.lower() != query.lower():
                extra = await _query_wiki(short_q)
                seen_titles = {it.get("title") for it in items}
                for it in extra:
                    if it.get("title") not in seen_titles:
                        items.append(it)
                        seen_titles.add(it.get("title"))

        results: list[SearchResult] = []
        for item in items[:num_results]:
            title = item.get("title", "")
            if not title:
                continue
            slug = title.replace(" ", "_")
            url = f"https://en.wikipedia.org/wiki/{slug}"
            snippet = item.get("snippet", "").replace('<span class="searchmatch">', "").replace("</span>", "")
            results.append(SearchResult(url=url, title=title, snippet=snippet))
        return results


def _parse_arxiv_atom(xml_text: str, limit: int) -> list[SearchResult]:
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results: list[SearchResult] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    for entry in root.findall("atom:entry", ns)[:limit]:
        url = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
        title = " ".join((entry.findtext("atom:title", default="", namespaces=ns) or "").split())
        summary = " ".join((entry.findtext("atom:summary", default="", namespaces=ns) or "").split())
        if url:
            results.append(SearchResult(url=url, title=title, snippet=summary[:600]))
    return results


def _parse_retry_after(val: Optional[str], default: float = 60.0) -> float:
    if not val:
        return default
    try:
        return max(1.0, float(val))
    except ValueError:
        return default
