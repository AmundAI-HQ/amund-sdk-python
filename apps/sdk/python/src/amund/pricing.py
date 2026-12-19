"""LLM model pricing table and cost calculation."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("amund")

# Load pricing data from bundled JSON
_PRICING_FILE = Path(__file__).parent / "data" / "pricing.json"
_pricing_cache: dict[str, Any] | None = None


def _load_pricing() -> dict[str, Any]:
    global _pricing_cache
    if _pricing_cache is None:
        with open(_PRICING_FILE) as f:
            _pricing_cache = json.load(f)
    return _pricing_cache


# Region/vendor prefixes stripped from routed model ids (LiteLLM/OpenRouter/Bedrock).
_REGION_PREFIXES = ("us.", "eu.", "apac.", "global.")
_VENDOR_PREFIXES = (
    "anthropic.",
    "meta.",
    "mistral.",
    "cohere.",
    "amazon.",
    "ai21.",
    "deepseek.",
    "openai.",
    "google.",
    "qwen.",
)


def _normalize_candidates(model: str) -> list[str]:
    """Canonical-key candidates for a (possibly provider-prefixed) model id.

    Mirrors the server cost_engine normalizer: handles "openai/gpt-4o",
    "openrouter/openai/gpt-4o", "vertex_ai/gemini-2.5-pro", and Bedrock
    "us.anthropic.claude-3-5-sonnet-20241022-v2:0". Most-specific first.
    """
    cands: list[str] = []
    seen: set[str] = set()

    def add(x: str) -> None:
        if x and x not in seen:
            seen.add(x)
            cands.append(x)

    add(model)
    if "/" in model:
        parts = model.split("/")
        for i in range(1, len(parts)):
            add("/".join(parts[i:]))

    base = cands[-1]
    for region in _REGION_PREFIXES:
        if base.startswith(region):
            base = base[len(region) :]
            add(base)
            break
    for vendor in _VENDOR_PREFIXES:
        if base.startswith(vendor):
            base = base[len(vendor) :]
            add(base)
            break
    if ":" in base:
        add(base.split(":", 1)[0])

    return cands


_TIER_WORDS = frozenset(
    {
        "mini",
        "nano",
        "micro",
        "lite",
        "pro",
        "max",
        "turbo",
        "flash",
        "plus",
        "ultra",
        "large",
        "small",
        # Modality variants share a family prefix but bill differently
        # ("gemini-2.5-flash-image" outputs image tokens at $30/MTok, not $2.50).
        "image",
        "tts",
        "audio",
        "live",
        "realtime",
        "embedding",
        "transcribe",
        "omni",
        "robotics",
    }
)

# Words that may follow a priced key without changing the price: "-latest",
# "-preview", "-exp", "-stable". Any other word must carry a digit (a date,
# "v1", "001") to count as a pure version suffix.
_ALIAS_WORDS = frozenset({"latest", "preview", "exp", "experimental", "stable"})

_SUFFIX_SPLIT = re.compile(r"[-@:._/]+")
_MINOR_VERSION = re.compile(r"^\.\d")


def _suffix_words(rest: str) -> list[str]:
    return [w for w in _SUFFIX_SPLIT.split(rest.lower()) if w]


def _is_version_suffix(rest: str) -> bool:
    # A prefix stands in for a dated/versioned/aliased ID ("-20260205", "-latest",
    # "-v1:0"), never for a different size tier: "gpt-5-nano" must not be billed
    # as "gpt-5" (25x over, MHQ-1264). Unpriced beats wrongly priced.
    # ".6" after "gpt-5" is a different minor version, not a date: "gpt-5.6"
    # must not be billed as "gpt-5".
    if _MINOR_VERSION.match(rest):
        return False
    # Every word is checked, not only the first: "gemini-2.5-flash-preview-tts"
    # is a TTS model, not "gemini-2.5-flash".
    return not any(w in _TIER_WORDS for w in _suffix_words(rest))


def _is_pure_version_suffix(rest: str) -> bool:
    # Reverse matching (a short alias resolving to a longer catalog key) is only
    # safe when the key's extra part is a date/version/alias tag. A word such as
    # "lite", "sol" or "argon" names a different model: "gemini-3.5-flash" must
    # not be billed at the "gemini-3.5-flash-lite" rate.
    words = _suffix_words(rest)
    return bool(words) and all(
        w in _ALIAS_WORDS or any(c.isdigit() for c in w) for w in words
    )


def _match_one(pricing: dict, model: str) -> dict[str, float] | None:
    # Exact match
    if model in pricing:
        return pricing[model]
    # Prefix match: "claude-opus-4-6-20260205" matches "claude-opus-4-6"
    best_key = None
    for key in pricing:
        if (
            model.startswith(key)
            and _is_version_suffix(model[len(key) :])
            and (best_key is None or len(key) > len(best_key))
        ):
            best_key = key
    if best_key is not None:
        return pricing[best_key]
    # Reverse: alias "claude-opus-4-6" matches "claude-opus-4-6-20260205", but
    # only across a version suffix, and the closest (shortest) key wins.
    best_key = None
    for key in pricing:
        if (
            key.startswith(model)
            and _is_pure_version_suffix(key[len(model) :])
            and (best_key is None or len(key) < len(best_key))
        ):
            best_key = key
    if best_key is not None:
        return pricing[best_key]
    return None


def get_model_pricing(model: str) -> dict[str, float] | None:
    """Look up pricing for a model ID.

    Handles full IDs (claude-opus-4-6-20260205), aliases (claude-opus-4-6), and
    provider-routed ids from LangGraph/LiteLLM/OpenRouter/Bedrock/Vertex
    (e.g. "openai/gpt-4o", "us.anthropic.claude-3-5-sonnet-20241022-v2:0") via
    exact, longest-prefix, and provider-prefix normalization.
    """
    pricing = _load_pricing()
    for cand in _normalize_candidates(model):
        hit = _match_one(pricing, cand)
        if hit is not None:
            return hit

    logger.debug("amund: no pricing found for model=%s", model)
    return None


def calculate_cost(
    input_tokens: int,
    output_tokens: int,
    model: str,
    cached_input_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float | None:
    """Calculate total cost in USD for a model invocation.

    Returns None if the model is not in the pricing table.
    """
    pricing = get_model_pricing(model)
    if pricing is None:
        return None

    input_per_mtok = pricing.get("input_per_mtok", 0)
    output_per_mtok = pricing.get("output_per_mtok", 0)
    cached_per_mtok = pricing.get("cached_per_mtok", input_per_mtok)
    cache_write_per_mtok = pricing.get("cache_write_per_mtok", 0)

    standard_input = max(0, input_tokens - cached_input_tokens)
    input_cost = (standard_input / 1_000_000) * input_per_mtok
    cached_cost = (cached_input_tokens / 1_000_000) * cached_per_mtok
    write_cost = (cache_write_tokens / 1_000_000) * cache_write_per_mtok
    output_cost = (output_tokens / 1_000_000) * output_per_mtok

    return input_cost + cached_cost + write_cost + output_cost
