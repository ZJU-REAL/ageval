"""Declarative semantic comparator for MCP replay outputs and state artifacts.

Compares structured JSON values with deterministic first-divergence reporting:
- Mapping comparison is key-order independent (keys traversed in sorted order).
- Sequence comparison is order-sensitive.
- Booleans never equal integers (``True != 1``, ``False != 0``).
- Declared ``ignore_fields`` prune only matching volatile fields/paths and never
  mask changes on non-ignored fields or harvested state.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ageval.evidence.redaction import redact_value

SEMANTIC_COMPARATOR_ID = "mcp_semantic_json"
EXACT_JSON_COMPARATOR_ID = "exact_json"
SUPPORTED_MCP_COMPARATORS = frozenset({SEMANTIC_COMPARATOR_ID, EXACT_JSON_COMPARATOR_ID})

_PREVIEW_LIMIT = 140


@dataclass(frozen=True, slots=True)
class SemanticComparatorConfig:
    """Declarative comparator selection and volatile-field ignore rules."""

    comparator_id: str = SEMANTIC_COMPARATOR_ID
    ignore_fields: tuple[str, ...] = ()

    def as_options(self) -> dict[str, object]:
        out: dict[str, object] = {}
        if self.ignore_fields:
            out["ignore_fields"] = list(self.ignore_fields)
        return out


@dataclass(frozen=True, slots=True)
class SemanticDiff:
    """First semantic difference between a recorded JSON value and an observed one."""

    path: str
    kind: str
    summary: str


def normalize_ignore_fields(raw: Sequence[str] | None) -> tuple[str, ...]:
    """Strip, validate, and deduplicate volatile field / path rules."""
    if not raw:
        return ()
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def _strip_scope(rule: str, *, scope: str, artifact_id: str = "") -> str | None:
    """Return the path expression if *rule* applies to *scope* (else None)."""
    if rule.startswith("output:"):
        return rule[len("output:") :].strip() if scope == "output" else None
    if rule.startswith("artifact:"):
        if scope != "artifact":
            return None
        rest = rule[len("artifact:") :]
        if ":" in rest:
            target_id, _, expr = rest.partition(":")
            if target_id.strip() and target_id.strip() != artifact_id:
                return None
            return expr.strip() or None
        return rest.strip() or None
    return rule


def _tokenize_rule(expr: str) -> tuple[bool, tuple[str, ...]]:
    """Parse a path rule into ``(is_bare_key, tokens)``.

    - Bare key (no ``.``, no ``[``, no ``$``, no ``*``): matches any dict key
      with that exact name at any depth.
    - Path expression (e.g. ``$.timestamp``, ``meta.request_id``,
      ``items[*].updated_at``, ``*.timestamp``): matched segment-by-segment
      from the root.
    """
    text = expr.strip()
    if not text:
        return False, ()
    if text.startswith("$."):
        text = text[2:]
        is_rooted = True
    elif text.startswith("$"):
        text = text[1:].lstrip(".")
        is_rooted = True
    else:
        is_rooted = False

    if not is_rooted and "." not in text and "[" not in text and "*" not in text:
        return True, (text,)

    tokens: list[str] = []
    for part in text.split("."):
        if not part:
            continue
        cursor = part
        while "[" in cursor:
            head, _, tail = cursor.partition("[")
            if head:
                tokens.append(head)
            idx, sep, rest = tail.partition("]")
            if not sep:
                tokens.append("[" + tail)
                cursor = ""
                break
            tokens.append(f"[{idx}]")
            cursor = rest
        if cursor:
            tokens.append(cursor)
    return False, tuple(tokens)


def _path_matches(path_tokens: tuple[str, ...], rule_tokens: tuple[str, ...]) -> bool:
    if len(path_tokens) != len(rule_tokens):
        return False
    for actual, pat in zip(path_tokens, rule_tokens, strict=True):
        if pat == "*":
            continue
        if pat == "[*]":
            if not (actual.startswith("[") and actual.endswith("]")):
                return False
            continue
        if actual != pat:
            return False
    return True


def _is_ignored(
    path_tokens: tuple[str, ...],
    key_name: str | None,
    parsed_rules: Sequence[tuple[bool, tuple[str, ...]]],
) -> bool:
    for is_bare, tokens in parsed_rules:
        if not tokens:
            continue
        if is_bare:
            if key_name is not None and key_name == tokens[0]:
                return True
            continue
        if _path_matches(path_tokens, tokens):
            return True
    return False


def _compile_rules(
    ignore_fields: Sequence[str],
    *,
    scope: str,
    artifact_id: str = "",
) -> tuple[tuple[bool, tuple[str, ...]], ...]:
    compiled: list[tuple[bool, tuple[str, ...]]] = []
    for raw in ignore_fields:
        expr = _strip_scope(raw, scope=scope, artifact_id=artifact_id)
        if not expr:
            continue
        parsed = _tokenize_rule(expr)
        if parsed[1]:
            compiled.append(parsed)
    return tuple(compiled)


def prune_volatile(
    value: object,
    ignore_fields: Sequence[str],
    *,
    scope: str = "output",
    artifact_id: str = "",
) -> object:
    """Return a copy of *value* with only matching volatile fields pruned."""
    rules = _compile_rules(ignore_fields, scope=scope, artifact_id=artifact_id)
    if not rules:
        return value
    return _prune_node(value, (), rules)


def _prune_node(
    value: object,
    path_tokens: tuple[str, ...],
    rules: Sequence[tuple[bool, tuple[str, ...]]],
) -> object:
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for key in sorted(value, key=str):
            key_s = str(key)
            child_path = (*path_tokens, key_s)
            if _is_ignored(child_path, key_s, rules):
                continue
            out[key_s] = _prune_node(value[key], child_path, rules)
        return out
    if isinstance(value, list | tuple):
        items: list[object] = []
        for idx, item in enumerate(value):
            child_path = (*path_tokens, f"[{idx}]")
            if _is_ignored(child_path, None, rules):
                continue
            items.append(_prune_node(item, child_path, rules))
        return items
    return value


def _format_path(tokens: tuple[str, ...]) -> str:
    if not tokens:
        return "$"
    out = "$"
    for tok in tokens:
        if tok.startswith("["):
            out += tok
        else:
            out += f".{tok}"
    return out


def _preview(value: object) -> str:
    cleaned = redact_value(value)
    try:
        rendered = json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    except TypeError:
        rendered = repr(cleaned)
    if len(rendered) > _PREVIEW_LIMIT:
        return rendered[: _PREVIEW_LIMIT - 3] + "..."
    return rendered


def first_semantic_diff(
    recorded: object,
    observed: object,
    *,
    ignore_fields: Sequence[str] = (),
    scope: str = "output",
    artifact_id: str = "",
) -> SemanticDiff | None:
    """Return the first deterministic semantic JSON difference, or None."""
    left = prune_volatile(recorded, ignore_fields, scope=scope, artifact_id=artifact_id)
    right = prune_volatile(observed, ignore_fields, scope=scope, artifact_id=artifact_id)
    return _compare_nodes(left, right, ())


def _compare_nodes(
    recorded: object,
    observed: object,
    path_tokens: tuple[str, ...],
) -> SemanticDiff | None:
    if isinstance(recorded, bool) != isinstance(observed, bool):
        return SemanticDiff(
            path=_format_path(path_tokens),
            kind="type_mismatch",
            summary=f"expected {_preview(recorded)}, got {_preview(observed)}",
        )
    if isinstance(recorded, Mapping) and isinstance(observed, Mapping):
        rec_keys = sorted(str(k) for k in recorded)
        obs_keys = sorted(str(k) for k in observed)
        rec_map = {str(k): v for k, v in recorded.items()}
        obs_map = {str(k): v for k, v in observed.items()}
        for key in sorted(set(rec_keys) | set(obs_keys)):
            child_path = (*path_tokens, key)
            if key not in obs_map:
                return SemanticDiff(
                    path=_format_path(child_path),
                    kind="missing_key",
                    summary=f"missing key {key!r} (expected {_preview(rec_map[key])})",
                )
            if key not in rec_map:
                return SemanticDiff(
                    path=_format_path(child_path),
                    kind="extra_key",
                    summary=f"unexpected key {key!r} (got {_preview(obs_map[key])})",
                )
            diff = _compare_nodes(rec_map[key], obs_map[key], child_path)
            if diff is not None:
                return diff
        return None
    if isinstance(recorded, list | tuple) and isinstance(observed, list | tuple):
        shared = min(len(recorded), len(observed))
        for idx in range(shared):
            diff = _compare_nodes(recorded[idx], observed[idx], (*path_tokens, f"[{idx}]"))
            if diff is not None:
                return diff
        if len(recorded) != len(observed):
            return SemanticDiff(
                path=_format_path(path_tokens),
                kind="length_mismatch",
                summary=f"list length expected {len(recorded)}, got {len(observed)}",
            )
        return None
    if type(recorded) is not type(observed):
        if (
            isinstance(recorded, int | float)
            and isinstance(observed, int | float)
            and recorded == observed
        ):
            return None
        return SemanticDiff(
            path=_format_path(path_tokens),
            kind="type_mismatch",
            summary=f"expected {_preview(recorded)}, got {_preview(observed)}",
        )
    if recorded != observed:
        return SemanticDiff(
            path=_format_path(path_tokens),
            kind="value_mismatch",
            summary=f"expected {_preview(recorded)}, got {_preview(observed)}",
        )
    return None


def extract_comparable_mcp_payload(
    structured: object,
    text: str,
    raw_output: object = None,
) -> tuple[bool, object]:
    """Extract the canonical comparable JSON payload for one MCP tool response.

    Returns ``(is_json, payload)``. Prefers ``structuredContent`` when present;
    otherwise attempts JSON decoding of ``text``; falls back to raw text.
    """
    if structured is not None:
        return True, structured
    if isinstance(raw_output, Mapping) and raw_output.get("structuredContent") is not None:
        return True, raw_output.get("structuredContent")
    stripped = text.strip()
    if stripped:
        try:
            return True, json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return False, text


def mcp_action_divergence(
    planned: Mapping[str, object],
    *,
    observed_is_error: bool,
    observed_structured: object,
    observed_text: str,
    observed_raw_output: object = None,
    config: SemanticComparatorConfig | None = None,
) -> dict[str, object] | None:
    """First semantic difference for one executed MCP tool call, or None."""
    cfg = config or SemanticComparatorConfig()
    ignore = () if cfg.comparator_id == EXACT_JSON_COMPARATOR_ID else cfg.ignore_fields
    server = str(planned.get("server") or "")
    tool_name = str(planned.get("tool_name") or "")
    base: dict[str, object] = {
        "ordinal": planned.get("ordinal"),
        "tool_call_id": str(planned.get("tool_call_id") or ""),
        "recorded_exit_code": None,
        "observed_exit_code": None,
        "server": server,
        "tool_name": tool_name,
    }
    recorded_is_error = planned.get("recorded_is_error")
    if isinstance(recorded_is_error, bool) and recorded_is_error != observed_is_error:
        return {
            **base,
            "field": "is_error",
            "path": "$.isError",
            "diff_summary": f"expected isError={recorded_is_error}, got {observed_is_error}",
        }

    rec_is_json, rec_payload = extract_comparable_mcp_payload(
        planned.get("recorded_structured_content"),
        str(planned.get("recorded_output") or ""),
        planned.get("recorded_raw_output"),
    )
    obs_is_json, obs_payload = extract_comparable_mcp_payload(
        observed_structured,
        observed_text,
        observed_raw_output,
    )
    if rec_is_json and obs_is_json:
        diff = first_semantic_diff(rec_payload, obs_payload, ignore_fields=ignore, scope="output")
        if diff is not None:
            return {
                **base,
                "field": "semantic_output",
                "path": diff.path,
                "diff_summary": diff.summary,
            }
        return None

    if rec_payload != obs_payload:
        return {
            **base,
            "field": "semantic_output",
            "path": "$",
            "diff_summary": f"expected {_preview(rec_payload)}, got {_preview(obs_payload)}",
        }
    return None


def semantic_artifact_divergence(
    artifact_id: str,
    source_bytes: bytes,
    child_bytes: bytes | None,
    *,
    config: SemanticComparatorConfig | None = None,
) -> dict[str, object] | None:
    """Compare one harvested artifact semantically (JSON) or byte-for-byte."""
    base: dict[str, object] = {
        "ordinal": None,
        "tool_call_id": "",
        "artifact_id": artifact_id,
        "recorded_exit_code": None,
        "observed_exit_code": None,
    }
    if child_bytes is None:
        return {
            **base,
            "field": "semantic_artifact",
            "path": "$",
            "diff_summary": f"artifact {artifact_id!r} missing in replay",
        }
    cfg = config or SemanticComparatorConfig()
    ignore = () if cfg.comparator_id == EXACT_JSON_COMPARATOR_ID else cfg.ignore_fields
    try:
        rec_doc = json.loads(source_bytes.decode("utf-8"))
        obs_doc = json.loads(child_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        if source_bytes != child_bytes:
            return {
                **base,
                "field": "artifact",
                "diff_summary": f"artifact {artifact_id!r} bytes differ",
            }
        return None
    diff = first_semantic_diff(
        rec_doc,
        obs_doc,
        ignore_fields=ignore,
        scope="artifact",
        artifact_id=artifact_id,
    )
    if diff is None:
        return None
    return {
        **base,
        "field": "semantic_artifact",
        "path": diff.path,
        "diff_summary": diff.summary,
    }
