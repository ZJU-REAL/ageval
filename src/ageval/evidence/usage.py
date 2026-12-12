"""Sealed ``terminal.usage`` (token/cost), sibling ``extra``, and canonical display usage.

Observational — never PASS. Unknown first-class quantities are omitted on sealed
terminal rows; do not invent zeros that imply a measurement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

FIRST_CLASS_KEYS = frozenset({"prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd"})


def sealed_usage(
    *,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cached_tokens: int | None = None,
    cost_usd: float | int | None = None,
) -> dict[str, Any] | None:
    """Build layer-C first-class usage. No extra bag."""
    out: dict[str, Any] = {}
    if prompt_tokens is not None:
        out["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        out["completion_tokens"] = completion_tokens
    if cached_tokens is not None:
        out["cached_tokens"] = cached_tokens
    if cost_usd is not None:
        out["cost_usd"] = cost_usd
    return out or None


def sealed_extra(extra: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Vendor/plugin bag for the terminal row sibling ``extra``. Empty omitted."""
    if not extra:
        return None
    out: dict[str, Any] = {}
    for key, value in extra.items():
        if key in FIRST_CLASS_KEYS:
            continue
        out[key] = value
    return out or None


def observational_bag(value: Any) -> dict[str, Any] | None:
    """Non-empty object bag, or None. Observational — never PASS."""
    return value if isinstance(value, dict) and value else None


def terminal_extra(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Sibling ``extra``, else already-sealed ``usage.extra`` on old jsonl."""
    if not isinstance(row, Mapping):
        return None
    sibling = observational_bag(row.get("extra"))
    if sibling is not None:
        return sibling
    usage = row.get("usage")
    if isinstance(usage, Mapping):
        return observational_bag(usage.get("extra"))
    return None


def _as_int(val: object) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float) and val == int(val):
        return int(val)
    return None


def _as_number(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, int | float):
        return None
    return float(val)


def cache_hit_heuristic(
    *,
    input_tokens: int | None,
    cached_read_tokens: int | None,
    total_tokens: int | None = None,
    cached_write_tokens: int | None = None,
) -> dict[str, object]:
    """Infer cache relation + hit rate from usage numbers.

    ACP does **not** fix whether ``cachedReadTokens <= inputTokens``. Entries map
    vendor APIs differently (OpenAI-style inclusion vs Anthropic-style disjoint).
    Heuristic only — not PASS authority, not protocol law.

    - **inclusion** (``0 < cache <= input``): hit = cache / input;
      display total input stays ``input``.
    - **disjoint** (``cache > input``): hit = cache / (input + cache [+ write]);
      display total input = that denominator.
    - Prefer ``total_tokens`` as a weak corroboration when both models are
      plausible (not used to invent a third model).
    - Missing/zero cache -> no rate (explicit zero cache with positive input -> 0.0).
    """
    empty: dict[str, object] = {
        "cache_relation": None,
        "cache_hit_rate": None,
        "display_input_tokens": input_tokens,
    }
    if input_tokens is None or cached_read_tokens is None:
        return empty
    if input_tokens < 0 or cached_read_tokens < 0:
        return empty
    if cached_read_tokens == 0:
        if input_tokens > 0:
            return {
                "cache_relation": "inclusion",
                "cache_hit_rate": 0.0,
                "display_input_tokens": input_tokens,
            }
        return empty

    write = (
        cached_write_tokens
        if isinstance(cached_write_tokens, int) and cached_write_tokens > 0
        else 0
    )

    if cached_read_tokens <= input_tokens and input_tokens > 0:
        relation = "inclusion"
        if (
            total_tokens is not None
            and total_tokens > 0
            and abs(total_tokens - (input_tokens + cached_read_tokens))
            <= max(8, int(0.02 * total_tokens))
            and abs(total_tokens - input_tokens) > max(8, int(0.02 * total_tokens))
        ):
            relation = "disjoint"
    else:
        relation = "disjoint"

    if relation == "inclusion":
        rate = cached_read_tokens / input_tokens if input_tokens > 0 else None
        return {
            "cache_relation": "inclusion",
            "cache_hit_rate": rate,
            "display_input_tokens": input_tokens,
        }

    denom = input_tokens + cached_read_tokens + write
    if denom <= 0:
        return empty
    return {
        "cache_relation": "disjoint",
        "cache_hit_rate": cached_read_tokens / denom,
        "display_input_tokens": denom,
    }


def summarize_actor_usage(
    usage: Mapping[str, object] | None,
    extra: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    """Normalize a terminal usage dict plus sibling extra into canonical display fields.

    First-class names live on ``usage``. Leftovers (context, cache-write) live
    on sibling ``extra``. Observational only; not PASS authority.
    """
    extra_map: Mapping[str, object] = extra if isinstance(extra, Mapping) else {}
    usage_map: Mapping[str, object] = usage if isinstance(usage, Mapping) and usage else {}
    if not usage_map and not extra_map:
        return None

    inp = _as_int(usage_map.get("prompt_tokens"))
    if inp is None:
        inp = _as_int(
            usage_map.get("input_tokens")
            if "input_tokens" in usage_map
            else usage_map.get("inputTokens")
        )
    outp = _as_int(usage_map.get("completion_tokens"))
    if outp is None:
        outp = _as_int(
            usage_map.get("output_tokens")
            if "output_tokens" in usage_map
            else usage_map.get("outputTokens")
        )
    cached_read = _as_int(usage_map.get("cached_tokens"))
    if cached_read is None:
        cached_read = _as_int(
            usage_map.get("cached_read_tokens")
            if "cached_read_tokens" in usage_map
            else usage_map.get("cachedReadTokens")
        )
    if cached_read is None:
        cached_read = _as_int(extra_map.get("cached_read_tokens"))
    cached_write = _as_int(
        extra_map.get("cached_write_tokens")
        if "cached_write_tokens" in extra_map
        else (
            usage_map.get("cached_write_tokens")
            if "cached_write_tokens" in usage_map
            else usage_map.get("cachedWriteTokens")
        )
    )
    total = _as_int(extra_map.get("total_tokens"))
    if total is None:
        total = _as_int(
            usage_map.get("total_tokens")
            if "total_tokens" in usage_map
            else usage_map.get("totalTokens")
        )

    cost_amount: float | None = None
    cost_currency: str | None = None
    cost_usd = _as_number(usage_map.get("cost_usd"))
    if cost_usd is not None:
        cost_amount = cost_usd
        cost_currency = "USD"
    raw_extra_cost = extra_map.get("cost")
    raw_usage_cost = usage_map.get("cost")
    cost_raw = raw_extra_cost if isinstance(raw_extra_cost, Mapping) else raw_usage_cost
    if cost_amount is None and isinstance(cost_raw, Mapping):
        amt = _as_number(cost_raw.get("amount"))
        if amt is not None:
            cost_amount = amt
        cur = cost_raw.get("currency")
        if isinstance(cur, str) and cur.strip():
            cost_currency = cur.strip()

    raw_extra_ctx = extra_map.get("context")
    raw_usage_ctx = usage_map.get("context")
    context_raw = raw_extra_ctx if isinstance(raw_extra_ctx, Mapping) else None
    if context_raw is None and isinstance(raw_usage_ctx, Mapping):
        context_raw = raw_usage_ctx
    context_used = _as_int(context_raw.get("used")) if isinstance(context_raw, Mapping) else None
    context_size = _as_int(context_raw.get("size")) if isinstance(context_raw, Mapping) else None
    # Old evidence: top-level used/size only — keep as context, never as tokens.
    if context_used is None:
        context_used = _as_int(usage_map.get("used"))
    if context_size is None:
        context_size = _as_int(usage_map.get("size"))

    cache_info = cache_hit_heuristic(
        input_tokens=inp,
        cached_read_tokens=cached_read,
        total_tokens=total,
        cached_write_tokens=cached_write,
    )
    raw_rate = cache_info.get("cache_hit_rate")
    cache_hit_rate = raw_rate if isinstance(raw_rate, float) else None
    raw_rel = cache_info.get("cache_relation")
    cache_relation = raw_rel if isinstance(raw_rel, str) else None
    raw_display_in = cache_info.get("display_input_tokens")
    display_input = raw_display_in if isinstance(raw_display_in, int) else inp

    has_tokens = inp is not None or outp is not None
    has_cost = cost_amount is not None
    has_context = context_used is not None or context_size is not None
    if not has_tokens and not has_cost and not has_context:
        return None

    return {
        "input_tokens": inp,
        "output_tokens": outp,
        "total_tokens": total,
        "cached_read_tokens": cached_read,
        "cached_write_tokens": cached_write,
        "cache_hit_rate": cache_hit_rate,
        "cache_relation": cache_relation,
        "display_input_tokens": display_input,
        "cost_amount": cost_amount,
        "cost_currency": cost_currency,
        "context_used": context_used,
        "context_size": context_size,
        "label": format_usage_label(
            input_tokens=display_input,
            output_tokens=outp,
            cache_hit_rate=cache_hit_rate,
            cost_amount=cost_amount,
            cost_currency=cost_currency,
        ),
    }


def aggregate_actor_usage(
    actors: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Aggregate normalized per-actor usage into Attempt-level usage totals."""
    usages = [
        u
        for actor in actors
        if isinstance(actor, Mapping) and isinstance(u := actor.get("usage"), Mapping)
    ]
    if not usages:
        return None
    if len(usages) == 1:
        return dict(usages[0])

    def _sum_int(key: str) -> int | None:
        vals = [v for u in usages if (v := _as_int(u.get(key))) is not None]
        return sum(vals) if vals else None

    inp = _sum_int("input_tokens")
    outp = _sum_int("output_tokens")
    total = _sum_int("total_tokens")
    cached_read = _sum_int("cached_read_tokens")
    cached_write = _sum_int("cached_write_tokens")
    display_input = _sum_int("display_input_tokens")
    if display_input is None:
        display_input = inp

    relations = {rel for u in usages if isinstance(rel := u.get("cache_relation"), str) and rel}
    cache_relation: str | None = next(iter(relations)) if len(relations) == 1 else None
    cache_hit_rate: float | None = None
    if cached_read is not None and display_input is not None and display_input > 0:
        cache_hit_rate = cached_read / display_input

    cost_amount: float | None = None
    cost_currency: str | None = None
    cost_rows = [
        (amt, (str(u.get("cost_currency") or "USD").strip().upper() or "USD"))
        for u in usages
        if (amt := _as_number(u.get("cost_amount"))) is not None
    ]
    if cost_rows:
        currencies = {cur for _, cur in cost_rows}
        if len(currencies) == 1:
            cost_amount = sum(amt for amt, _ in cost_rows)
            cost_currency = next(iter(currencies))

    if inp is None and outp is None and cost_amount is None and display_input is None:
        return None

    return {
        "input_tokens": inp,
        "output_tokens": outp,
        "total_tokens": total,
        "cached_read_tokens": cached_read,
        "cached_write_tokens": cached_write,
        "cache_hit_rate": cache_hit_rate,
        "cache_relation": cache_relation,
        "display_input_tokens": display_input,
        "cost_amount": cost_amount,
        "cost_currency": cost_currency,
        "context_used": None,
        "context_size": None,
        "label": format_usage_label(
            input_tokens=display_input,
            output_tokens=outp,
            cache_hit_rate=cache_hit_rate,
            cost_amount=cost_amount,
            cost_currency=cost_currency,
        ),
    }


def format_usage_label(
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cache_hit_rate: float | None,
    cost_amount: float | int | None,
    cost_currency: str | None,
) -> str | None:
    """Compact Usage column text, e.g. ``in 11.4K / out 140 · cache 75% · $0.012``."""
    parts: list[str] = []
    if input_tokens is not None or output_tokens is not None:
        in_s = _fmt_token_count(input_tokens) if input_tokens is not None else "-"
        out_s = _fmt_token_count(output_tokens) if output_tokens is not None else "-"
        parts.append(f"in {in_s} / out {out_s}")
    if cache_hit_rate is not None:
        pct = max(0.0, min(1.0, float(cache_hit_rate))) * 100.0
        parts.append(f"cache {pct:.0f}%")
    if cost_amount is not None:
        cur = (cost_currency or "").upper()
        if cur in {"", "USD"}:
            parts.append(f"${_fmt_cost(cost_amount)}")
        else:
            parts.append(f"{_fmt_cost(cost_amount)} {cur}")
    if not parts:
        return None
    return " · ".join(parts)


def _fmt_token_count(n: int) -> str:
    if n >= 1_000_000:
        v = n / 1_000_000
        return f"{int(v)}M" if v == int(v) else f"{v:.1f}M"
    if n >= 1000:
        v = n / 1000
        return f"{int(v)}K" if v == int(v) else f"{v:.1f}K"
    return str(n)


def _fmt_cost(amount: float | int) -> str:
    if isinstance(amount, int) or float(amount) == int(amount):
        if float(amount) == 0:
            return "0"
        return f"{float(amount):.4g}"
    return f"{float(amount):.4g}"


def format_latency_ms(total_ms: float | None, invokes: int) -> str | None:
    if total_ms is None:
        return None
    seconds = total_ms / 1000.0
    if seconds >= 10:
        body = f"{seconds:.0f}s"
    elif seconds >= 1:
        body = f"{seconds:.1f}s".replace(".0s", "s")
    else:
        body = f"{total_ms:.0f}ms"
    if invokes > 0:
        return f"{body} ({invokes})"
    return body


def format_duration_ms(ms: float | None) -> str | None:
    """Human duration label (``1m 12s``, ``4m 27s``, ``830ms``)."""
    if ms is None or not isinstance(ms, int | float) or isinstance(ms, bool):
        return None
    val = max(0.0, float(ms))
    if val < 1000:
        return f"{int(round(val))}ms"
    total_s = val / 1000.0
    if total_s < 60:
        if total_s < 10:
            return f"{total_s:.1f}s"
        return f"{int(round(total_s))}s"
    minutes = int(total_s // 60)
    seconds = int(round(total_s - minutes * 60))
    if seconds == 60:
        minutes += 1
        seconds = 0
    return f"{minutes}m {seconds:02d}s" if seconds else f"{minutes}m"
