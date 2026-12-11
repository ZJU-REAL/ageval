"""Shared token usage normalization across OpenAI, Anthropic, and plugin clients.

Observational — never PASS. Missing backend usage stays omitted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ageval.evidence.usage import sealed_extra, sealed_usage

_COMMON_RESERVED = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "cost",
        "cost_usd",
    }
)
_OPENAI_RESERVED = _COMMON_RESERVED | {
    "total_tokens",
    "prompt_tokens_details",
    "completion_tokens_details",
}
_ANTHROPIC_RESERVED = _COMMON_RESERVED | {"cache_read_input_tokens"}
_TOKEN_COUNT_KEYS = (
    ("prompt_tokens", "input_tokens"),
    ("completion_tokens", "output_tokens"),
    ("cached_tokens", "cached_read_tokens"),
)


def _as_number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return value


def _as_int(value: Any, *, non_negative: bool = False) -> int | None:
    num = _as_number(value)
    if num is None or num != int(num):
        return None
    result = int(num)
    return None if (non_negative and result < 0) else result


def _pick_int(data: Mapping[str, Any], *keys: str, non_negative: bool = False) -> int | None:
    for key in keys:
        if key in data and (found := _as_int(data[key], non_negative=non_negative)) is not None:
            return found
    return None


def _extract_cost(
    raw: Mapping[str, Any], extra: dict[str, object], *, allow_cost_object: bool
) -> float | int | None:
    cost_usd = _as_number(raw.get("cost_usd")) if "cost_usd" in raw else None
    cost_raw = raw.get("cost")
    if cost_usd is None and isinstance(cost_raw, int | float) and not isinstance(cost_raw, bool):
        cost_usd = _as_number(cost_raw)
    elif allow_cost_object and isinstance(cost_raw, Mapping):
        amount = _as_number(cost_raw.get("amount"))
        cur = cost_raw.get("currency")
        if amount is not None and (cur.strip().upper() if isinstance(cur, str) else "") in {
            "",
            "USD",
        }:
            cost_usd = amount
        else:
            extra["cost"] = dict(cost_raw)
    return cost_usd


def _seal(
    raw: Mapping[str, Any],
    *,
    response_id: Any,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    cached_tokens: int | None,
    extra: dict[str, object],
    reserved: frozenset[str],
    allow_cost_object: bool,
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    cost_usd = _extract_cost(raw, extra, allow_cost_object=allow_cost_object)
    if isinstance(response_id, str) and response_id.strip():
        extra["id"] = response_id.strip()
    for key, value in raw.items():
        if key not in reserved:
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


def _empty_fallback(response_id: Any) -> tuple[None, dict[str, object] | None]:
    if isinstance(response_id, str) and response_id.strip():
        return None, sealed_extra({"id": response_id.strip()})
    return None, None


def normalize_openai_usage(
    raw: Any, *, response_id: Any = None
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Fold an OpenAI Chat/Responses ``usage`` object into sealed usage + extra."""
    if not isinstance(raw, Mapping) or not raw:
        return _empty_fallback(response_id)
    extra: dict[str, object] = {}
    prompt_tokens = _pick_int(raw, "prompt_tokens", "input_tokens")
    completion_tokens = _pick_int(raw, "completion_tokens", "output_tokens", "text_tokens")
    cached_tokens = _pick_int(raw, "cached_tokens")
    if isinstance(pd := raw.get("prompt_tokens_details"), Mapping):
        if cached_tokens is None:
            cached_tokens = _as_int(pd.get("cached_tokens"))
        for k, v in pd.items():
            if k != "cached_tokens":
                extra[k if k not in extra else f"prompt_{k}"] = v
    if isinstance(cd := raw.get("completion_tokens_details"), Mapping):
        if "reasoning_tokens" in cd:
            extra["reasoning_tokens"] = cd["reasoning_tokens"]
        if completion_tokens is None:
            completion_tokens = _as_int(cd.get("text_tokens"))
        for k, v in cd.items():
            if k != "reasoning_tokens":
                extra[k if k not in extra else f"completion_{k}"] = v
    if (total := _pick_int(raw, "total_tokens")) is not None:
        extra["total_tokens"] = total
    return _seal(
        raw,
        response_id=response_id,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        extra=extra,
        reserved=_OPENAI_RESERVED,
        allow_cost_object=True,
    )


def normalize_anthropic_usage(
    raw: Any, *, response_id: Any = None
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """Fold an Anthropic Messages ``usage`` object into sealed usage + extra."""
    if not isinstance(raw, Mapping) or not raw:
        return _empty_fallback(response_id)
    return _seal(
        raw,
        response_id=response_id,
        prompt_tokens=_pick_int(raw, "input_tokens", "prompt_tokens"),
        completion_tokens=_pick_int(raw, "output_tokens", "completion_tokens"),
        cached_tokens=_pick_int(raw, "cache_read_input_tokens", "cached_tokens"),
        extra={},
        reserved=_ANTHROPIC_RESERVED,
        allow_cost_object=False,
    )


def extract_token_counts(raw: Mapping[str, Any]) -> dict[str, int]:
    """Read integer prompt/completion/cached token counts from a provider response."""
    if not isinstance(usage := raw.get("usage"), Mapping):
        return {}
    out: dict[str, int] = {}
    for canonical, alias in _TOKEN_COUNT_KEYS:
        for key in (canonical, alias):
            val = usage.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                out[canonical] = val
                break
    return out


def _message_usage_dict(message: Mapping[str, Any]) -> Mapping[str, Any] | None:
    extra = message.get("extra")
    if (
        isinstance(extra, Mapping)
        and isinstance(resp := extra.get("response"), Mapping)
        and isinstance(nested := resp.get("usage"), Mapping)
    ):
        return nested
    top = message.get("usage")
    return top if isinstance(top, Mapping) else None


def _cached_tokens_from_usage(usage: Mapping[str, Any]) -> int | None:
    if (cached := _as_int(usage.get("cached_tokens"), non_negative=True)) is not None:
        return cached
    for details_key in ("prompt_tokens_details", "input_tokens_details"):
        if (
            isinstance(details := usage.get(details_key), Mapping)
            and (cached := _as_int(details.get("cached_tokens"), non_negative=True)) is not None
        ):
            return cached
    return None


def sum_messages_usage(messages: Any) -> dict[str, object] | None:
    """Aggregate token usage and positive cost across a sequence of chat/responses turns."""
    if not isinstance(messages, list):
        return None
    totals: dict[str, int] = {}
    cost: float | None = None
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        if (usage := _message_usage_dict(message)) is not None:
            for key, val in (
                (
                    "prompt_tokens",
                    _pick_int(usage, "prompt_tokens", "input_tokens", non_negative=True),
                ),
                (
                    "completion_tokens",
                    _pick_int(usage, "completion_tokens", "output_tokens", non_negative=True),
                ),
                ("cached_tokens", _cached_tokens_from_usage(usage)),
            ):
                if val is not None:
                    totals[key] = totals.get(key, 0) + val
        if isinstance(extra := message.get("extra"), Mapping):
            num = _as_number(extra.get("cost"))
            if num is not None and num > 0:
                cost = (cost or 0.0) + float(num)
    out: dict[str, object] = dict(totals)
    if cost is not None:
        out["cost_usd"] = cost
    return out or None
