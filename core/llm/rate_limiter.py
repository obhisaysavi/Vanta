"""
Redis-backed + in-memory fallback per-credential rate limiter for Vanta LLM Gateway.

Protects API quotas across both multi-worker Redis deployments and single-process
local/dev runs. Includes AIMD (Additive Increase, Multiplicative Decrease) adaptive
concurrency throttling so parallel sub-agents automatically slow down before
exhausting RPM/TPM or triggering sustained 429s.

Redis key schema:
  vanta:llm:cred:{credential_id}:rpm       — sliding window request counter (EXPIRE = window)
  vanta:llm:cred:{credential_id}:tpm       — sliding window token counter
  vanta:llm:cred:{credential_id}:active    — current concurrent call count (INCR/DECR)
  vanta:llm:cred:{credential_id}:cooldown  — unix timestamp until which this cred is on cooldown
  vanta:llm:provider:{provider}:active     — global provider concurrency
  vanta:llm:job:{job_id}:active            — per-job concurrency
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lua: atomic check-and-reserve for RPM + TPM + active slots
# ---------------------------------------------------------------------------

_LUA_RESERVE = """
local rpm_key    = KEYS[1]
local tpm_key    = KEYS[2]
local active_key = KEYS[3]
local cooldown_key = KEYS[4]

local max_rpm    = tonumber(ARGV[1])
local max_tpm    = tonumber(ARGV[2])
local max_active = tonumber(ARGV[3])
local est_tokens = tonumber(ARGV[4])
local now        = tonumber(ARGV[5])
local rpm_window = tonumber(ARGV[6])   -- seconds (60)

-- Check cooldown
local cooldown = redis.call('GET', cooldown_key)
if cooldown and tonumber(cooldown) > now then
    return {-1, 'cooldown', tonumber(cooldown)}
end

-- Check RPM
local cur_rpm = tonumber(redis.call('GET', rpm_key) or 0)
if max_rpm > 0 and cur_rpm >= max_rpm then
    return {-1, 'rpm', cur_rpm}
end

-- Check TPM
local cur_tpm = tonumber(redis.call('GET', tpm_key) or 0)
if max_tpm > 0 and cur_tpm + est_tokens > max_tpm then
    return {-1, 'tpm', cur_tpm}
end

-- Check concurrency
local cur_active = tonumber(redis.call('GET', active_key) or 0)
if max_active > 0 and cur_active >= max_active then
    return {-1, 'active', cur_active}
end

-- Reserve
local new_rpm = redis.call('INCR', rpm_key)
if new_rpm == 1 then
    redis.call('EXPIRE', rpm_key, rpm_window)
end
local new_tpm = redis.call('INCRBY', tpm_key, est_tokens)
if new_tpm == est_tokens then
    redis.call('EXPIRE', tpm_key, rpm_window)
end
redis.call('INCR', active_key)

return {1, 'ok', 0}
"""

_LUA_RELEASE = """
local active_key = KEYS[1]
local tpm_key    = KEYS[2]
local est_tokens = tonumber(ARGV[1])
local actual_tokens = tonumber(ARGV[2])

-- Decrement concurrency
local cur = tonumber(redis.call('GET', active_key) or 0)
if cur > 0 then
    redis.call('DECR', active_key)
end

-- Reconcile token estimate vs actual
local delta = actual_tokens - est_tokens
if delta ~= 0 then
    local new_tpm = redis.call('INCRBY', tpm_key, delta)
    -- Clamp to 0 — never go negative
    if tonumber(new_tpm) < 0 then
        redis.call('SET', tpm_key, 0)
    end
end

return 1
"""


@dataclass
class CredentialLimits:
    """Configurable limits per credential (or provider defaults)."""
    max_rpm: int = 0           # 0 = use provider-safe default or unlimited
    max_tpm: int = 0
    max_concurrent: int = 2
    rpm_window_seconds: int = 60


@dataclass
class ProviderLimits:
    max_concurrent: int = 16
    safe_default_rpm: int = 0
    safe_default_tpm: int = 0


@dataclass
class JobLimits:
    max_concurrent: int = 2


# Conservative provider-wide defaults to prevent quota exhaustion under parallel fan-out
_PROVIDER_DEFAULTS: dict[str, ProviderLimits] = {
    "openai": ProviderLimits(max_concurrent=12, safe_default_rpm=60, safe_default_tpm=120_000),
    "anthropic": ProviderLimits(max_concurrent=6, safe_default_rpm=40, safe_default_tpm=80_000),
    "openrouter": ProviderLimits(max_concurrent=6, safe_default_rpm=30, safe_default_tpm=80_000),
    "openai_compatible": ProviderLimits(max_concurrent=8, safe_default_rpm=45, safe_default_tpm=100_000),
    "ollama": ProviderLimits(max_concurrent=4, safe_default_rpm=0, safe_default_tpm=0),
    "groq": ProviderLimits(max_concurrent=3, safe_default_rpm=25, safe_default_tpm=30_000),
    "cerebras": ProviderLimits(max_concurrent=4, safe_default_rpm=30, safe_default_tpm=60_000),
    "deepseek": ProviderLimits(max_concurrent=8, safe_default_rpm=50, safe_default_tpm=100_000),
    "mistral": ProviderLimits(max_concurrent=6, safe_default_rpm=40, safe_default_tpm=80_000),
    "xai": ProviderLimits(max_concurrent=6, safe_default_rpm=40, safe_default_tpm=80_000),
}


@dataclass
class ReservationToken:
    """Returned by reserve(); must be released via release() after the call."""
    credential_id: str
    provider: str
    job_id: Optional[str]
    estimated_tokens: int
    _released: bool = field(default=False, repr=False)


@dataclass
class _LocalCredWindow:
    """In-memory sliding window + AIMD state for single-worker / no-Redis mode."""
    req_timestamps: deque = field(default_factory=deque)
    token_events: deque = field(default_factory=deque)  # (ts, tokens)
    active: int = 0
    cooldown_until: float = 0.0
    # AIMD adaptive concurrency state
    throttle_factor: float = 1.0  # (0.25 .. 1.0]
    consecutive_ok: int = 0
    rate_limit_hits: int = 0


class RateLimiter:
    """
    Redis-backed per-credential rate limiter with full in-memory fallback
    and AIMD adaptive concurrency throttling.
    """

    def __init__(self, redis_client=None, enforce_local_limits: bool = False):
        self._redis = redis_client
        self._enforce_local_limits = enforce_local_limits
        self._reserve_script = None
        self._release_script = None
        self._local_creds: dict[str, _LocalCredWindow] = {}
        self._local_prov_active: dict[str, int] = {}
        self._local_job_active: dict[str, int] = {}

    def _cred_key(self, cid: str, suffix: str) -> str:
        return f"vanta:llm:cred:{cid}:{suffix}"

    def _provider_key(self, provider: str, suffix: str) -> str:
        return f"vanta:llm:provider:{provider}:{suffix}"

    def _job_key(self, job_id: str, suffix: str) -> str:
        return f"vanta:llm:job:{job_id}:{suffix}"

    def _get_local_cred(self, cid: str) -> _LocalCredWindow:
        win = self._local_creds.get(cid)
        if win is None:
            win = _LocalCredWindow()
            self._local_creds[cid] = win
        return win

    def _prune_window(self, win: _LocalCredWindow, now: float, window_s: int) -> None:
        cutoff = now - window_s
        while win.req_timestamps and win.req_timestamps[0] <= cutoff:
            win.req_timestamps.popleft()
        while win.token_events and win.token_events[0][0] <= cutoff:
            win.token_events.popleft()

    # ------------------------------------------------------------------ #
    # AIMD Adaptive Concurrency Throttling                                #
    # ------------------------------------------------------------------ #

    def effective_concurrency(self, credential_id: str, base_concurrency: int) -> int:
        """Return throttled concurrency limit (min 1) for a credential."""
        if base_concurrency <= 1:
            return max(1, base_concurrency)
        win = self._local_creds.get(credential_id)
        if not win:
            return base_concurrency
        return max(1, int(round(base_concurrency * win.throttle_factor)))

    def record_success(self, credential_id: str) -> None:
        """Additive increase: recover concurrency after 5 consecutive clean calls."""
        win = self._get_local_cred(credential_id)
        win.consecutive_ok += 1
        if win.consecutive_ok >= 5 and win.throttle_factor < 1.0:
            win.throttle_factor = min(1.0, round(win.throttle_factor + 0.25, 2))
            win.consecutive_ok = 0

    def record_rate_limit_hit(self, credential_id: str) -> float:
        """Multiplicative decrease: halve concurrency factor on 429/pressure."""
        win = self._get_local_cred(credential_id)
        win.rate_limit_hits += 1
        win.consecutive_ok = 0
        win.throttle_factor = max(0.25, round(win.throttle_factor * 0.5, 2))
        return win.throttle_factor

    async def _ensure_scripts(self):
        if self._redis is None:
            return
        if self._reserve_script is None:
            self._reserve_script = self._redis.register_script(_LUA_RESERVE)
        if self._release_script is None:
            self._release_script = self._redis.register_script(_LUA_RELEASE)

    def _resolve_effective_limits(
        self,
        credential_id: str,
        provider: str,
        cred_limits: CredentialLimits,
        provider_limits: Optional[ProviderLimits],
    ) -> tuple[int, int, int, ProviderLimits]:
        pl = provider_limits or _PROVIDER_DEFAULTS.get(provider, ProviderLimits())
        eff_rpm = cred_limits.max_rpm if cred_limits.max_rpm > 0 else pl.safe_default_rpm
        eff_tpm = cred_limits.max_tpm if cred_limits.max_tpm > 0 else pl.safe_default_tpm
        eff_conc = self.effective_concurrency(credential_id, cred_limits.max_concurrent)
        return eff_rpm, eff_tpm, eff_conc, pl

    async def reserve(
        self,
        credential_id: str,
        provider: str,
        job_id: Optional[str],
        estimated_tokens: int,
        cred_limits: CredentialLimits = CredentialLimits(),
        provider_limits: Optional[ProviderLimits] = None,
        job_limits: JobLimits = JobLimits(),
    ) -> tuple[bool, str, ReservationToken]:
        """
        Atomically check limits and reserve capacity.

        Returns (allowed, reason, token).
        If allowed=False, reason explains which limit was hit.
        Token is always returned; if allowed=False it's a no-op token.
        """
        token = ReservationToken(
            credential_id=credential_id,
            provider=provider,
            job_id=job_id,
            estimated_tokens=estimated_tokens,
        )

        eff_rpm, eff_tpm, eff_conc, pl = self._resolve_effective_limits(
            credential_id, provider, cred_limits, provider_limits
        )

        if self._redis is None:
            if not self._enforce_local_limits:
                return True, "ok", token
            return self._reserve_local(
                token=token,
                eff_rpm=eff_rpm,
                eff_tpm=eff_tpm,
                eff_conc=eff_conc,
                window_s=cred_limits.rpm_window_seconds,
                pl=pl,
                job_limits=job_limits,
            )

        await self._ensure_scripts()

        now = int(time.time())

        # 1. Check + reserve credential-level limits
        result = await self._reserve_script(
            keys=[
                self._cred_key(credential_id, "rpm"),
                self._cred_key(credential_id, "tpm"),
                self._cred_key(credential_id, "active"),
                self._cred_key(credential_id, "cooldown"),
            ],
            args=[
                eff_rpm,
                eff_tpm,
                eff_conc,
                estimated_tokens,
                now,
                cred_limits.rpm_window_seconds,
            ],
        )

        if result[0] != 1:
            reason = result[1] if len(result) > 1 else "unknown"
            logger.debug("Credential %s blocked by %s", credential_id, reason)
            token._released = True  # nothing was reserved
            return False, f"cred_{reason}", token

        # 2. Check provider concurrency
        prov_active_key = self._provider_key(provider, "active")
        cur_prov = int(await self._redis.get(prov_active_key) or 0)
        if pl.max_concurrent > 0 and cur_prov >= pl.max_concurrent:
            await self._release_token_internal(credential_id, estimated_tokens, 0)
            token._released = True
            return False, "provider_active", token
        await self._redis.incr(prov_active_key)
        await self._redis.expire(prov_active_key, 300)

        # 3. Per-job concurrency
        if job_id:
            job_active_key = self._job_key(job_id, "active")
            cur_job = int(await self._redis.get(job_active_key) or 0)
            if job_limits.max_concurrent > 0 and cur_job >= job_limits.max_concurrent:
                await self._release_token_internal(credential_id, estimated_tokens, 0)
                await self._redis.decr(prov_active_key)
                token._released = True
                return False, "job_active", token
            await self._redis.incr(job_active_key)
            await self._redis.expire(job_active_key, 300)

        return True, "ok", token

    def _reserve_local(
        self,
        token: ReservationToken,
        eff_rpm: int,
        eff_tpm: int,
        eff_conc: int,
        window_s: int,
        pl: ProviderLimits,
        job_limits: JobLimits,
    ) -> tuple[bool, str, ReservationToken]:
        now = time.time()
        win = self._get_local_cred(token.credential_id)
        self._prune_window(win, now, window_s)

        if win.cooldown_until > now:
            token._released = True
            return False, "cred_cooldown", token

        if eff_rpm > 0 and len(win.req_timestamps) >= eff_rpm:
            token._released = True
            return False, "cred_rpm", token

        cur_tpm = sum(t for _, t in win.token_events)
        if eff_tpm > 0 and cur_tpm + token.estimated_tokens > eff_tpm:
            token._released = True
            return False, "cred_tpm", token

        if eff_conc > 0 and win.active >= eff_conc:
            token._released = True
            return False, "cred_active", token

        cur_prov = self._local_prov_active.get(token.provider, 0)
        if pl.max_concurrent > 0 and cur_prov >= pl.max_concurrent:
            token._released = True
            return False, "provider_active", token

        if token.job_id:
            cur_job = self._local_job_active.get(token.job_id, 0)
            if job_limits.max_concurrent > 0 and cur_job >= job_limits.max_concurrent:
                token._released = True
                return False, "job_active", token

        # Commit reservation
        win.req_timestamps.append(now)
        win.token_events.append((now, token.estimated_tokens))
        win.active += 1
        self._local_prov_active[token.provider] = cur_prov + 1
        if token.job_id:
            self._local_job_active[token.job_id] = self._local_job_active.get(token.job_id, 0) + 1
        return True, "ok", token

    async def _release_token_internal(self, credential_id: str, estimated: int, actual: int):
        if self._redis is None:
            return
        await self._release_script(
            keys=[
                self._cred_key(credential_id, "active"),
                self._cred_key(credential_id, "tpm"),
            ],
            args=[estimated, actual],
        )

    async def release(
        self,
        token: ReservationToken,
        actual_tokens: int = 0,
    ):
        """Release reservation; reconcile estimated vs actual token use."""
        if token._released:
            return
        token._released = True

        if self._redis is None:
            if not self._enforce_local_limits:
                return
            win = self._get_local_cred(token.credential_id)
            win.active = max(0, win.active - 1)
            delta = actual_tokens - token.estimated_tokens
            if delta != 0:
                win.token_events.append((time.time(), delta))
            cur_p = self._local_prov_active.get(token.provider, 0)
            self._local_prov_active[token.provider] = max(0, cur_p - 1)
            if token.job_id:
                cur_j = self._local_job_active.get(token.job_id, 0)
                self._local_job_active[token.job_id] = max(0, cur_j - 1)
            return

        await self._release_token_internal(
            token.credential_id, token.estimated_tokens, actual_tokens
        )

        # Release provider slot
        prov_active_key = self._provider_key(token.provider, "active")
        cur = int(await self._redis.get(prov_active_key) or 0)
        if cur > 0:
            await self._redis.decr(prov_active_key)

        # Release job slot
        if token.job_id:
            job_active_key = self._job_key(token.job_id, "active")
            cur_j = int(await self._redis.get(job_active_key) or 0)
            if cur_j > 0:
                await self._redis.decr(job_active_key)

    async def set_cooldown(self, credential_id: str, seconds: float):
        """Place credential in cooldown (e.g. after 429 with Retry-After)."""
        if self._redis is None and not self._enforce_local_limits:
            return
        until = time.time() + max(0.0, float(seconds)) + 2.0  # +2s safety buffer
        win = self._get_local_cred(credential_id)
        win.cooldown_until = max(win.cooldown_until, until)
        if self._redis is None:
            return
        await self._redis.set(
            self._cred_key(credential_id, "cooldown"),
            int(until),
            ex=int(seconds) + 10,
        )
        logger.info("Credential %s on cooldown for %.0fs", credential_id, seconds)

    async def clear_cooldown(self, credential_id: str):
        win = self._local_creds.get(credential_id)
        if win:
            win.cooldown_until = 0.0
        if self._redis is None:
            return
        await self._redis.delete(self._cred_key(credential_id, "cooldown"))

    async def cooldown_remaining(self, credential_id: str) -> float:
        """Seconds remaining in cooldown, or 0 if not cooling down."""
        local_rem = 0.0
        win = self._local_creds.get(credential_id)
        if win:
            local_rem = max(0.0, win.cooldown_until - time.time())
        if self._redis is None:
            return local_rem
        val = await self._redis.get(self._cred_key(credential_id, "cooldown"))
        if not val:
            return local_rem
        remaining = float(val) - time.time()
        return max(local_rem, max(0.0, remaining))

    async def ingest_rate_limit_headers(
        self, credential_id: str, headers: dict
    ):
        """Parse OpenAI, Anthropic, and generic provider rate-limit headers.

        Proactively paces requests before remaining RPM/TPM hits zero.
        """
        if not headers:
            return
        lower = {str(k).lower(): v for k, v in headers.items()}

        # Retry-After (standard)
        retry_after = lower.get("retry-after")
        if retry_after:
            try:
                await self.set_cooldown(credential_id, float(retry_after))
                self.record_rate_limit_hit(credential_id)
            except ValueError:
                pass

        # Remaining requests (OpenAI / Groq / Anthropic)
        rem_req = (
            lower.get("x-ratelimit-remaining-requests")
            or lower.get("anthropic-ratelimit-requests-remaining")
        )
        if rem_req is not None:
            try:
                if int(rem_req) <= 1:
                    reset = (
                        lower.get("x-ratelimit-reset-requests")
                        or lower.get("anthropic-ratelimit-requests-reset")
                        or "15s"
                    )
                    secs = min(60.0, _parse_reset_duration(reset))
                    await self.set_cooldown(credential_id, secs)
                    self.record_rate_limit_hit(credential_id)
            except (ValueError, TypeError):
                pass

        # Remaining tokens (OpenAI / Groq / Anthropic)
        rem_tok = (
            lower.get("x-ratelimit-remaining-tokens")
            or lower.get("anthropic-ratelimit-tokens-remaining")
        )
        if rem_tok is not None:
            try:
                if int(rem_tok) < 2000:
                    reset = (
                        lower.get("x-ratelimit-reset-tokens")
                        or lower.get("anthropic-ratelimit-tokens-reset")
                        or "15s"
                    )
                    secs = min(60.0, _parse_reset_duration(reset))
                    await self.set_cooldown(credential_id, secs)
                    self.record_rate_limit_hit(credential_id)
            except (ValueError, TypeError):
                pass


def _parse_reset_duration(s: str) -> float:
    """Parse '1.234s', '1234ms', '1m30s', or plain int into seconds."""
    s = str(s).strip()
    if s.endswith("ms"):
        return float(s[:-2]) / 1000.0
    if "m" in s and s.endswith("s"):
        try:
            mins, rest = s.split("m", 1)
            return float(mins) * 60.0 + float(rest[:-1] or 0.0)
        except ValueError:
            return 60.0
    if s.endswith("s"):
        return float(s[:-1])
    try:
        return float(s)
    except ValueError:
        return 60.0
