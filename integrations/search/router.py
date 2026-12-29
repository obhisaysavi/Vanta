"""
Quota-Safe SearchRouter with per-provider RPM/concurrency guards,
automatic 429/402 cooldown failover, and TTL query caching.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from integrations.search.providers import (
    ArxivSearchProvider,
    DuckDuckGoSearchProvider,
    ExaSearchProvider,
    SearchProvider,
    SearchQuotaError,
    SearXNGSearchProvider,
    TavilySearchProvider,
    WikipediaSearchProvider,
)
from integrations.searxng import SearchResult

logger = logging.getLogger(__name__)


@dataclass
class ProviderQuotaGuard:
    """Tracks per-provider RPM sliding window, concurrency semaphore, and cooldown."""
    max_rpm: int = 30
    max_concurrency: int = 3
    max_session_queries: int = 0  # 0 = unlimited
    _timestamps: deque = field(default_factory=deque)
    _cooldown_until: float = 0.0
    _session_count: int = 0
    _semaphore: Optional[asyncio.Semaphore] = field(default=None, repr=False)

    def semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max(1, self.max_concurrency))
        return self._semaphore

    def is_available(self, now: Optional[float] = None) -> bool:
        t = now if now is not None else time.time()
        if self._cooldown_until > t:
            return False
        if self.max_session_queries > 0 and self._session_count >= self.max_session_queries:
            return False
        cutoff = t - 60.0
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if self.max_rpm > 0 and len(self._timestamps) >= self.max_rpm:
            return False
        return True

    def record_call(self, now: Optional[float] = None) -> None:
        t = now if now is not None else time.time()
        self._timestamps.append(t)
        self._session_count += 1

    def set_cooldown(self, seconds: float, hard_quota: bool = False) -> None:
        dur = max(300.0, seconds) if hard_quota else max(5.0, seconds)
        self._cooldown_until = max(self._cooldown_until, time.time() + dur)


class SearchRouter:
    """Routes search queries across multiple providers with caching & quota failover."""

    def __init__(
        self,
        providers: list[SearchProvider],
        cache_ttl_s: float = 900.0,
        guards: Optional[dict[str, ProviderQuotaGuard]] = None,
    ):
        self._providers = list(providers)
        self._cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, list[SearchResult]]] = {}
        self._guards: dict[str, ProviderQuotaGuard] = guards or {}
        for p in self._providers:
            if p.name not in self._guards:
                self._guards[p.name] = ProviderQuotaGuard(
                    max_rpm=p.default_rpm,
                    max_concurrency=p.default_concurrency,
                )

    @classmethod
    def from_config(
        cls,
        searxng_url: str,
        tavily_api_key: Optional[str] = None,
        exa_api_key: Optional[str] = None,
        include_academic: bool = False,
        include_public_fallback: bool = True,
    ) -> "SearchRouter":
        providers: list[SearchProvider] = []
        if tavily_api_key:
            providers.append(TavilySearchProvider(api_key=tavily_api_key))
        if exa_api_key:
            providers.append(ExaSearchProvider(api_key=exa_api_key))
        if searxng_url:
            providers.append(SearXNGSearchProvider(base_url=searxng_url))
        if include_public_fallback:
            providers.append(DuckDuckGoSearchProvider())
            providers.append(WikipediaSearchProvider())
        if include_academic:
            providers.append(ArxivSearchProvider())
        elif include_public_fallback:
            providers.append(ArxivSearchProvider())
        return cls(providers=providers)

    def _cache_key(self, query: str, num_results: int, preferred: Optional[str]) -> str:
        norm = " ".join((query or "").strip().lower().split())
        return f"{preferred or 'auto'}:{num_results}:{norm}"

    async def search(
        self,
        query: str,
        num_results: int = 5,
        preferred_provider: Optional[str] = None,
    ) -> list[SearchResult]:
        key = self._cache_key(query, num_results, preferred_provider)
        now = time.time()
        cached = self._cache.get(key)
        if cached and (now - cached[0]) < self._cache_ttl_s:
            return list(cached[1])

        ordered = list(self._providers)
        if preferred_provider:
            ordered.sort(key=lambda p: 0 if p.name == preferred_provider else 1)

        last_err: Optional[Exception] = None
        for provider in ordered:
            guard = self._guards[provider.name]
            if not guard.is_available():
                logger.info("Skipping search provider '%s' (rate limit / cooldown)", provider.name)
                continue

            async with guard.semaphore():
                if not guard.is_available():
                    continue
                guard.record_call()
                try:
                    results = await provider.search(query, num_results=num_results)
                    if results:
                        self._cache[key] = (time.time(), list(results))
                        return results
                except SearchQuotaError as exc:
                    logger.warning(
                        "Search provider '%s' hit quota/429 (hard=%s, cooldown=%.0fs); failing over",
                        provider.name, exc.hard_quota, exc.retry_after,
                    )
                    guard.set_cooldown(exc.retry_after, hard_quota=exc.hard_quota)
                    last_err = exc
                except Exception as exc:
                    logger.warning("Search provider '%s' failed (%s); failing over", provider.name, exc)
                    last_err = exc

        if last_err is not None:
            logger.warning("All search providers exhausted for query '%s': %s", query[:80], last_err)
        return []

    async def search_compat(self, query: str, base_url: str = "", num_results: int = 5) -> list[SearchResult]:
        """Drop-in signature compatible with `search_searxng(query, base_url, num_results)`."""
        return await self.search(query, num_results=num_results)
