"""
Model pricing & tiered routing defaults for Vanta RaaS.

Ensures every LLM call tracks real USD cost against BudgetPolicy
and enables Lead (frontier) vs Worker (high-RPM, low-cost) model routing
so parallel sub-agents do not exhaust provider quotas or budgets.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPricing:
    """USD cost per 1,000,000 tokens."""
    input_per_1m: float
    output_per_1m: float


# Approximate USD per 1M tokens (prefix-matched, longest prefix wins)
MODEL_PRICING: dict[str, ModelPricing] = {
    # OpenAI
    "gpt-4o-mini": ModelPricing(0.15, 0.60),
    "gpt-4o": ModelPricing(2.50, 10.00),
    "gpt-4.1-nano": ModelPricing(0.10, 0.40),
    "gpt-4.1-mini": ModelPricing(0.40, 1.60),
    "gpt-4.1": ModelPricing(2.00, 8.00),
    "o3-mini": ModelPricing(1.10, 4.40),
    "o4-mini": ModelPricing(1.10, 4.40),
    # Anthropic
    "claude-3-5-haiku": ModelPricing(0.80, 4.00),
    "claude-3-5-sonnet": ModelPricing(3.00, 15.00),
    "claude-3-7-sonnet": ModelPricing(3.00, 15.00),
    "claude-haiku-4": ModelPricing(0.80, 4.00),
    "claude-sonnet-4": ModelPricing(3.00, 15.00),
    "claude-opus-4": ModelPricing(15.00, 75.00),
    # Google Gemini
    "gemini-2.0-flash-lite": ModelPricing(0.075, 0.30),
    "gemini-2.0-flash": ModelPricing(0.10, 0.40),
    "gemini-2.5-flash": ModelPricing(0.15, 0.60),
    "gemini-2.5-pro": ModelPricing(1.25, 10.00),
    # DeepSeek / Groq / Mistral / xAI / Cerebras
    "deepseek-chat": ModelPricing(0.27, 1.10),
    "deepseek-reasoner": ModelPricing(0.55, 2.19),
    "llama-3.3-70b": ModelPricing(0.59, 0.79),
    "llama-3.1-8b": ModelPricing(0.05, 0.08),
    "mistral-large": ModelPricing(2.00, 6.00),
    "mistral-small": ModelPricing(0.20, 0.60),
    "grok-2": ModelPricing(2.00, 10.00),
    "grok-3-mini": ModelPricing(0.30, 0.50),
}

# Conservative fallback pricing for unknown paid models
_FALLBACK_PRICING = ModelPricing(1.00, 4.00)
_FREE_PROVIDERS = frozenset({"ollama", "local"})

# Automatic high-RPM, low-cost worker model per provider
_WORKER_MODEL_DEFAULTS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-latest",
    "gemini": "gemini-2.0-flash",
    "groq": "llama-3.1-8b-instant",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-small-latest",
    "xai": "grok-3-mini",
    "cerebras": "llama3.1-8b",
}


def lookup_pricing(model: str, provider: str = "") -> ModelPricing:
    """Resolve ModelPricing by provider/model name (longest prefix match)."""
    prov = (provider or "").lower().strip()
    if prov in _FREE_PROVIDERS or ":free" in (model or "").lower() or (model or "").endswith("/free"):
        return ModelPricing(0.0, 0.0)

    normalized = (model or "").lower().strip()
    # Strip provider namespace prefix like "openai/gpt-4o-mini"
    if "/" in normalized:
        normalized = normalized.split("/", 1)[1]

    best_match: ModelPricing | None = None
    best_len = -1
    for prefix, pricing in MODEL_PRICING.items():
        if normalized.startswith(prefix) and len(prefix) > best_len:
            best_match = pricing
            best_len = len(prefix)

    return best_match if best_match is not None else _FALLBACK_PRICING


def estimate_cost_usd(
    model: str,
    tokens_in: int,
    tokens_out: int,
    provider: str = "",
) -> float:
    """Calculate exact estimated USD cost for an LLM call."""
    pricing = lookup_pricing(model, provider=provider)
    cost = (
        (max(0, tokens_in) / 1_000_000.0) * pricing.input_per_1m
        + (max(0, tokens_out) / 1_000_000.0) * pricing.output_per_1m
    )
    return round(cost, 6)


def default_worker_model(provider: str, lead_model: str) -> str:
    """Pick a fast, cheap, high-RPM worker model for sub-agents & extractors.

    If the provider is unknown or local (e.g. ollama/openrouter custom),
    keep the lead_model to avoid 404 model-not-found errors.
    """
    prov = (provider or "").lower().strip()
    if prov == "openai_compatible" and "gemini" in (lead_model or "").lower():
        return "gemini-2.0-flash"
    return _WORKER_MODEL_DEFAULTS.get(prov, lead_model)
