"""
Quota-safe Rich PageReader for Vanta RaaS.

Features:
- In-memory TTL URL cache (zero duplicate fetches/credits across sub-agents/jobs).
- Optional Firecrawl / Crawl4AI adapters with automatic 402/429 cooldown failover
  to Vanta's free fast-HTTP + Playwright `fetch_url`.
- PDF text extraction (via `pypdf` when installed) for papers & filings.
- Enforces Vanta's Sentinel URL policy & SSRF protection before any outbound call.
"""
from __future__ import annotations

import io
import logging
import time
from typing import Callable, Optional

import httpx

from integrations.fetcher import FetchedPage, MAX_CONTENT_CHARS, _is_safe_url, _calculate_trust_score, fetch_url
from integrations.search.router import ProviderQuotaGuard

logger = logging.getLogger(__name__)


class PageReader:
    def __init__(
        self,
        firecrawl_api_key: Optional[str] = None,
        crawl4ai_url: Optional[str] = None,
        cache_ttl_s: float = 900.0,
        fallback_fetch_fn: Callable = fetch_url,
    ):
        self.firecrawl_api_key = firecrawl_api_key
        self.crawl4ai_url = crawl4ai_url
        self._cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, FetchedPage]] = {}
        self._fallback_fetch = fallback_fetch_fn
        self._firecrawl_guard = ProviderQuotaGuard(max_rpm=20, max_concurrency=3)
        self._crawl4ai_guard = ProviderQuotaGuard(max_rpm=40, max_concurrency=4)

    async def read(self, url: str, url_policy: Optional[dict] = None) -> FetchedPage:
        # 1. Cache lookup
        now = time.time()
        cached = self._cache.get(url)
        if cached and (now - cached[0]) < self._cache_ttl_s:
            return cached[1]

        # 2. Sentinel URL policy + SSRF check before any paid or free reader runs
        try:
            from core.sentinel.policy import check_url_policy
            verdict = check_url_policy(
                url,
                allowed_domains=(url_policy or {}).get("allowed_domains"),
                denied_domains=(url_policy or {}).get("denied_domains"),
            )
            if not verdict.allowed:
                return FetchedPage(url=url, title="", text="", success=False, error=f"URL policy: {verdict.reason}")
        except Exception as exc:
            logger.warning("Sentinel check error in PageReader for %s: %s", url, exc)

        if not _is_safe_url(url):
            return FetchedPage(url=url, title="", text="", success=False, error="Unsafe URL: blocked by SSRF protection.")

        # 3. PDF fast path
        if url.lower().split("?", 1)[0].endswith(".pdf"):
            pdf_page = await self._read_pdf(url)
            if pdf_page and pdf_page.success:
                self._cache[url] = (time.time(), pdf_page)
                return pdf_page

        # 4. Optional Crawl4AI (self-hosted, zero API cost)
        if self.crawl4ai_url and self._crawl4ai_guard.is_available():
            page = await self._read_with_crawl4ai(url)
            if page and page.success:
                self._cache[url] = (time.time(), page)
                return page

        # 5. Optional Firecrawl (paid API — quota guarded with 402/429 cooldown failover)
        if self.firecrawl_api_key and self._firecrawl_guard.is_available():
            page = await self._read_with_firecrawl(url)
            if page and page.success:
                self._cache[url] = (time.time(), page)
                return page

        # 6. Free fast HTTP + Playwright fallback
        page = await self._fallback_fetch(url, url_policy=url_policy)
        if page and page.success:
            self._cache[url] = (time.time(), page)
        return page

    async def _read_with_firecrawl(self, url: str) -> Optional[FetchedPage]:
        async with self._firecrawl_guard.semaphore():
            if not self._firecrawl_guard.is_available():
                return None
            self._firecrawl_guard.record_call()
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    resp = await client.post(
                        "https://api.firecrawl.dev/v1/scrape",
                        headers={"Authorization": f"Bearer {self.firecrawl_api_key}"},
                        json={"url": url, "formats": ["markdown"], "onlyMainContent": True},
                    )
                if resp.status_code in (402, 429):
                    self._firecrawl_guard.set_cooldown(60.0, hard_quota=(resp.status_code == 402))
                    logger.warning("Firecrawl HTTP %d; cooling down and falling back to HTTP reader", resp.status_code)
                    return None
                if not resp.is_success:
                    return None
                data = resp.json().get("data", {})
                md = (data.get("markdown") or "").strip()
                title = (data.get("metadata") or {}).get("title", "") or url
                if len(md) >= 120:
                    return FetchedPage(
                        url=url,
                        title=title,
                        text=md[:MAX_CONTENT_CHARS],
                        success=True,
                        trust_score=_calculate_trust_score(url),
                    )
            except Exception as exc:
                logger.debug("Firecrawl read error for %s: %s", url, exc)
            return None

    async def _read_with_crawl4ai(self, url: str) -> Optional[FetchedPage]:
        async with self._crawl4ai_guard.semaphore():
            if not self._crawl4ai_guard.is_available():
                return None
            self._crawl4ai_guard.record_call()
            try:
                endpoint = f"{self.crawl4ai_url.rstrip('/')}/crawl"
                async with httpx.AsyncClient(timeout=20.0) as client:
                    resp = await client.post(endpoint, json={"urls": [url], "priority": 5})
                if not resp.is_success:
                    return None
                payload = resp.json()
                results = payload.get("results") or payload.get("result") or []
                item = results[0] if isinstance(results, list) and results else (results if isinstance(results, dict) else {})
                md = (item.get("markdown") or item.get("cleaned_html") or "").strip()
                if len(md) >= 120:
                    return FetchedPage(
                        url=url,
                        title=item.get("title") or url,
                        text=md[:MAX_CONTENT_CHARS],
                        success=True,
                        trust_score=_calculate_trust_score(url),
                    )
            except Exception as exc:
                logger.debug("Crawl4AI read error for %s: %s", url, exc)
            return None

    async def _read_pdf(self, url: str) -> Optional[FetchedPage]:
        try:
            from pypdf import PdfReader
        except ImportError:
            return None
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                resp = await client.get(url)
            if not resp.is_success:
                return None
            reader = PdfReader(io.BytesIO(resp.content))
            chunks: list[str] = []
            total = 0
            for page in reader.pages[:25]:
                txt = (page.extract_text() or "").strip()
                if txt:
                    chunks.append(txt)
                    total += len(txt)
                    if total >= MAX_CONTENT_CHARS:
                        break
            combined = "\n\n".join(chunks)[:MAX_CONTENT_CHARS]
            if combined:
                return FetchedPage(
                    url=url,
                    title=url.rsplit("/", 1)[-1],
                    text=combined,
                    success=True,
                    trust_score=_calculate_trust_score(url),
                )
        except Exception as exc:
            logger.debug("PDF extraction failed for %s: %s", url, exc)
        return None
