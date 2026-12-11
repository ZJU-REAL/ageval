"""Shared token usage normalization across OpenAI, Anthropic, and plugin clients.

Observational — never PASS. Missing backend usage stays omitted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ageval.evidence.usage import sealed_extra, sealed_usage

_OPENAI_RESERVED = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_tokens_details",
        "completion_tokens_details",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "cost",
        "cost_usd",
    }
)

_ANTHROPIC_RESERVED = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "cost",
        "cost_usd",
    }
)

_TOKEN_COUNT_KEYS = (
    ("prompt_tokens", "input_tokens"),
    ("completion_tokens", "output_tokens"),
    ("cached_tokens", "cached_read_tokens"),
)


def as_int(value: Any, *, non_negative: bool = False) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value != int(value):
        return None
    result = int(value)
    if non_negative and result < 0:
        return None
    return result


def as_number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value):
        return None
    return value


def as_positive_cost(value: Any) -> float | None:
    number = as_number(value)
    if number is None or number <= 0:
        return None
    return float(number)


def pick_int(data: Mapping[str, Any], *keys: str, non_negative: bool = False) -> int | None:
    for key in keys:
        if key not in data:
            continue
        found = as_int(data[key], non_negative=non_negative)
        if found is not None:
            return found
    return None


def _extract_cost(
    raw: Mapping[str, Any],
    extra: dict[str, Any],
    *,
    allow_cost_object: bool,
) -> float | int | None:
    cost_usd: float | int | None = None
    if "cost_usd" in raw:
        cost_usd = as_number(raw.get("cost_usd"))
    cost_raw = raw.get("cost")
    if cost_usd is None and isinstance(cost_raw, int | float) and not isinstance(cost_raw, bool):
        cost_usd = as_number(cost_raw)
    elif allow_cost_object and isinstance(cost_raw, Mapping):
        amount = as_number(cost_raw.get("amount"))
        currency = cost_raw.get("currency")
        cur = currency.strip().upper() if isinstance(currency, str) else ""
        if amount is not None and cur in {"", "USD"}:
            cost_usd = amount
        else:
            extra["cost"] = dict(cost_raw)
    return cost_usd


def normalize_openai_usage(
    raw: Any,
    *,
    response_id: Any = None,
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Fold an OpenAI Chat/Responses ``usage`` object into sealed usage + extra."""
    if not isinstance(raw, Mapping) or not raw:
        if isinstance(response_id, str) and response_id.strip():
            return None, sealed_extra({"id": response_id.strip()})
        return None, None

    extra: dict[str, Any] = {}
    prompt_tokens = pick_int(raw, "prompt_tokens", "input_tokens")
    completion_tokens = pick_int(raw, "completion_tokens", "output_tokens", "text_tokens")
    cached_tokens = pick_int(raw, "cached_tokens")

    prompt_details = raw.get("prompt_tokens_details")
    if isinstance(prompt_details, Mapping):
        if cached_tokens is None:
            cached_tokens = as_int(prompt_details.get("cached_tokens"))
        for key, value in prompt_details.items():
            if key == "cached_tokens":
                continue
            dest = key if key not in extra else f"prompt_{key}"
            extra[dest] = value

    completion_details = raw.get("completion_tokens_details")
    if isinstance(completion_details, Mapping):
        if "reasoning_tokens" in completion_details:
            extra["reasoning_tokens"] = completion_details["reasoning_tokens"]
        text_tokens = as_int(completion_details.get("text_tokens"))
        if completion_tokens is None and text_tokens is not None:
            completion_tokens = text_tokens
        for key, value in completion_details.items():
            if key == "reasoning_tokens":
                continue
            dest = key if key not in extra else f"completion_{key}"
            extra[dest] = value

    total = pick_int(raw, "total_tokens")
    if total is not None:
        extra["total_tokens"] = total

    cost_usd = _extract_cost(raw, extra, allow_cost_object=True)

    if isinstance(response_id, str) and response_id.strip():
        extra["id"] = response_id.strip()

    for key, value in raw.items():
        if key not in _OPENAI_RESERVED:
            extra.setdefault(key, value)

    return (
        sealed_usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
        ),
        sealed_extra(extra or None),
    )


def normalize_anthropic_usage(
    raw: Any,
    *,
    response_id: Any = None,
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Fold an Anthropic Messages ``usage`` object into sealed usage + extra."""
    if not isinstance(raw, Mapping) or not raw:
        if isinstance(response_id, str) and response_id.strip():
            return None, sealed_extra({"id": response_id.strip()})
        return None, None

    extra: dict[str, Any] = {}
    prompt_tokens = pick_int(raw, "input_tokens", "prompt_tokens")
    completion_tokens = pick_int(raw, "output_tokens", "completion_tokens")
    cached_tokens = pick_int(raw, "cache_read_input_tokens", "cached_tokens")
    cost_usd = _extract_cost(raw, extra, allow_cost_object=False)

    if isinstance(response_id, str) and response_id.strip():
        extra["id"] = response_id.strip()

    for key, value in raw.items():
        if key not in _ANTHROPIC_RESERVED:
            extra.setdefault(key, value)

    return (
        sealed_usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
        ),
        sealed_extra(extra or None),
    )


def extract_token_counts(raw: Mapping[str, Any]) -> dict[str, int]:
    """Read integer prompt/completion/cached token counts from a provider response."""
    usage = raw.get("usage")
    if not isinstance(usage, Mapping):
        return {}
    out: dict[str, int] = {}
    for canonical, alias in _TOKEN_COUNT_KEYS:
        value = usage.get(canonical)
        if not isinstance(value, int) or isinstance(value, bool):
            value = usage.get(alias)
        if isinstance(value, int) and not isinstance(value, bool):
            out[canonical] = value
    return out


def _message_usage_dict(message: Mapping[str, Any]) -> Mapping[str, Any] | None:
    extra = message.get("extra")
    if isinstance(extra, Mapping):
        response = extra.get("response")
        if isinstance(response, Mapping):
            nested = response.get("usage")
            if isinstance(nested, Mapping):
                return nested
    top = message.get("usage")
    return top if isinstance(top, Mapping) else None


def _cached_tokens_from_usage(usage: Mapping[str, Any]) -> int | None:
    cached = as_int(usage.get("cached_tokens"), non_negative=True)
    if cached is not None:
        return cached
    for details_key in ("prompt_tokens_details", "input_tokens_details"):
        details = usage.get(details_key)
        if isinstance(details, Mapping):
            cached = as_int(details.get("cached_tokens"), non_negative=True)
            if cached is not None:
                return cached
    return None


def sum_messages_usage(messages: Any) -> dict[str, object] | None:
    """Aggregate token usage and positive cost across a sequence of chat/responses turns."""
    if not isinstance(messages, list):
        return None
    prompt = completion = cached = 0
    saw_prompt = saw_completion = saw_cached = False
    cost = 0.0
    saw_cost = False
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        usage = _message_usage_dict(message)
        if usage is not None:
            prompt_n = pick_int(usage, "prompt_tokens", "input_tokens", non_negative=True)
            completion_n = pick_int(usage, "completion_tokens", "output_tokens", non_negative=True)
            cached_n = _cached_tokens_from_usage(usage)
            if prompt_n is not None:
                prompt += prompt_n
                saw_prompt = True
            if completion_n is not None:
                completion += completion_n
                saw_completion = True
            if cached_n is not None:
                cached += cached_n
                saw_cached = True
        extra = message.get("extra")
        if isinstance(extra, Mapping):
            reported = as_positive_cost(extra.get("cost"))
            if reported is not None:
                cost += reported
                saw_cost = True
    out: dict[str, object] = {}
    if saw_prompt:
        out["prompt_tokens"] = prompt
    if saw_completion:
        out["completion_tokens"] = completion
    if saw_cached:
        out["cached_tokens"] = cached
    if saw_cost:
        out["cost_usd"] = cost
    return out or None


__all__ = [
    "as_int",
    "as_number",
    "as_positive_cost",
    "extract_token_counts",
    "normalize_anthropic_usage",
    "normalize_openai_usage",
    "pick_int",
    "sum_messages_usage",
]
