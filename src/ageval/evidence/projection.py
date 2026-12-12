"""Canonical seal-time trial display projection for ``ageval.evidence.summary/1``.

Computed once when ``summary.json`` is written so local Viewer and Hub read one
projection instead of re-parsing ``lock.json``, ``trajectory.jsonl``,
``agent/invocations/*/metadata.json``, and ``evaluation/checks.json`` on read.
Observational only — never PASS authority.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, TypeGuard

from ageval.config.profiles import (
    display_agent_name,
    effective_profile,
    reasoning_effort_from_profile,
)
from ageval.evidence.checks import CHECKS_REL, normalize_check_row
from ageval.evidence.identity import dataset_ref
from ageval.evidence.trajectory import TRAJECTORY_FILENAME
from ageval.evidence.usage import (
    aggregate_actor_usage,
    format_duration_ms,
    format_latency_ms,
    summarize_actor_usage,
    terminal_extra,
)

PROJECTION_SCHEMA_VERSION: Final[str] = "ageval.trial.projection/1"
TOKEN_TIMING_SCHEMA: Final[str] = "ageval.token_timing/1"
_TRANSPORT_ACP = "acp"


def is_canonical_projection(raw: object) -> TypeGuard[Mapping[str, object]]:
    """True when *raw* is a sealed canonical trial projection object."""
    return isinstance(raw, Mapping) and raw.get("schema") == PROJECTION_SCHEMA_VERSION


def _nonempty_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _read_json_mapping(path: Path) -> Mapping[str, object]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _overlay_bindings(lock: Mapping[str, object]) -> dict[str, dict[str, object]]:
    overlay = lock.get("job_overlay")
    if not isinstance(overlay, Mapping):
        return {}
    bindings = overlay.get("agent_profiles")
    if not isinstance(bindings, Mapping):
        return {}
    out: dict[str, dict[str, object]] = {}
    for key, raw in bindings.items():
        if isinstance(key, str) and key and isinstance(raw, Mapping):
            out[key] = dict(raw)
    return out


def _projected_acp_entry(profile: Mapping[str, object] | None) -> str | None:
    if not isinstance(profile, Mapping):
        return None
    entry = _nonempty_str(profile.get("entry"))
    if entry is not None:
        return entry
    opts = profile.get("options")
    if isinstance(opts, Mapping):
        return _nonempty_str(opts.get("entry"))
    return None


def _display_binding(
    profile: Mapping[str, object],
    overlay_binding: Mapping[str, object] | None,
) -> dict[str, object]:
    src: dict[str, object] = dict(overlay_binding) if overlay_binding else dict(profile)
    entry = _projected_acp_entry(src) or _projected_acp_entry(profile)
    if entry and src.get("entry") != entry:
        src["entry"] = entry
    return src


def _actor_agent_name(
    profile: Mapping[str, object],
    *,
    overlay_binding: Mapping[str, object] | None = None,
    inv_entry: str | None = None,
) -> str:
    """Same axis as Jobs / Hub: label -> ACP entry -> executor. Never transport ``acp``."""
    name = display_agent_name(_display_binding(profile, overlay_binding))
    if name and name != _TRANSPORT_ACP:
        return name
    if inv_entry and inv_entry.strip():
        return inv_entry.strip()
    pid = _nonempty_str(profile.get("id"))
    return pid or ""


def _environment_kind(
    lock: Mapping[str, object],
    result: Mapping[str, object],
) -> str | None:
    for raw in (lock.get("environment"), result.get("kind")):
        val = _nonempty_str(raw)
        if val is not None:
            return val
    overlay = lock.get("job_overlay")
    if isinstance(overlay, Mapping):
        return _nonempty_str(overlay.get("environment"))
    return None


def _scan_trajectory(
    traj_path: Path,
) -> tuple[
    dict[str, int] | None,
    dict[str, float],
    dict[str, int],
    dict[str, dict[str, object]],
    dict[str, dict[str, object]],
    dict[str, str],
    dict[str, str],
    dict[str, str],
    dict[str, str],
    dict[str, dict[str, object]],
    dict[str, dict[str, object]],
    dict[str, object] | None,
    dict[str, object] | None,
]:
    """Single streaming pass over ``trajectory.jsonl`` for step counts + terminal stats."""
    latency: dict[str, float] = {}
    count: dict[str, int] = {}
    last_usage: dict[str, dict[str, object]] = {}
    last_extra: dict[str, dict[str, object]] = {}
    term_model: dict[str, str] = {}
    term_executor: dict[str, str] = {}
    term_entry: dict[str, str] = {}
    term_effort: dict[str, str] = {}
    session_usage: dict[str, dict[str, object]] = {}
    session_extra: dict[str, dict[str, object]] = {}
    last_any_usage: dict[str, object] | None = None
    last_any_extra: dict[str, object] | None = None

    if not traj_path.is_file():
        return (
            None,
            latency,
            count,
            last_usage,
            last_extra,
            term_model,
            term_executor,
            term_entry,
            term_effort,
            session_usage,
            session_extra,
            last_any_usage,
            last_any_extra,
        )

    total = 0
    turns = 0
    tool_calls = 0
    observations = 0
    terminals = 0
    permission_decisions = 0

    try:
        with traj_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                total += 1
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_type = obj.get("type")
                if step_type == "turn" or (not step_type and obj.get("role")):
                    turns += 1
                    continue
                if step_type == "tool_call":
                    tool_calls += 1
                    continue
                if step_type == "observation":
                    observations += 1
                    continue
                if step_type == "permission_decision":
                    permission_decisions += 1
                    continue
                if step_type != "terminal":
                    continue

                terminals += 1
                usage_raw = obj.get("usage")
                usage_dict = dict(usage_raw) if isinstance(usage_raw, dict) and usage_raw else None
                extra_raw = terminal_extra(obj)
                extra_dict = dict(extra_raw) if extra_raw else None
                if usage_dict is not None:
                    last_any_usage = usage_dict
                if extra_dict is not None:
                    last_any_extra = extra_dict

                sid = _nonempty_str(obj.get("session_id"))
                if sid is not None:
                    if usage_dict is not None:
                        session_usage[sid] = usage_dict
                    if extra_dict is not None:
                        session_extra[sid] = extra_dict

                meta_raw = obj.get("metadata")
                meta: Mapping[str, object] = meta_raw if isinstance(meta_raw, Mapping) else {}
                pid = _nonempty_str(obj.get("profile_id")) or _nonempty_str(meta.get("profile_id"))
                if pid is None:
                    continue

                if usage_dict is not None:
                    last_usage[pid] = usage_dict
                if extra_dict is not None:
                    last_extra[pid] = extra_dict

                elapsed = _as_float(obj.get("elapsed_ms"))
                if elapsed is None:
                    elapsed = _as_float(meta.get("latency_ms"))
                if elapsed is not None:
                    latency[pid] = latency.get(pid, 0.0) + elapsed
                    count[pid] = count.get(pid, 0) + 1

                mid = (
                    _nonempty_str(obj.get("model"))
                    or _nonempty_str(meta.get("model"))
                    or _nonempty_str(meta.get("locked_model"))
                )
                if mid is not None:
                    term_model[pid] = mid
                ek = _nonempty_str(meta.get("executor_kind"))
                if ek is not None:
                    term_executor[pid] = ek
                acp_entry = _nonempty_str(meta.get("acp_entry_id"))
                if acp_entry is not None:
                    term_entry[pid] = acp_entry
                for key in ("actual_reasoning_effort", "locked_reasoning_effort"):
                    eff = _nonempty_str(meta.get(key))
                    if eff is not None:
                        term_effort[pid] = eff
                        break
    except OSError:
        return (
            None,
            latency,
            count,
            last_usage,
            last_extra,
            term_model,
            term_executor,
            term_entry,
            term_effort,
            session_usage,
            session_extra,
            last_any_usage,
            last_any_extra,
        )

    counts: dict[str, int] = {
        "total": total,
        "turns": turns,
        "tool_calls": tool_calls,
        "observations": observations,
        "terminals": terminals,
        "permission_decisions": permission_decisions,
    }
    return (
        counts,
        latency,
        count,
        last_usage,
        last_extra,
        term_model,
        term_executor,
        term_entry,
        term_effort,
        session_usage,
        session_extra,
        last_any_usage,
        last_any_extra,
    )


def _check_counts_from_file(path: Path) -> dict[str, int] | None:
    """Count normalized rows in ``evaluation/checks.json``. Observational only."""
    doc = _read_json_mapping(path)
    raw = doc.get("checks")
    if not isinstance(raw, list):
        return None
    total = 0
    passed = 0
    failed = 0
    error = 0
    other = 0
    for item in raw:
        row = normalize_check_row(item)
        if row is None:
            continue
        total += 1
        status = str(row.get("status") or "").strip().upper()
        if status == "PASS":
            passed += 1
        elif status == "FAIL":
            failed += 1
        elif status == "ERROR":
            error += 1
        else:
            other += 1
    if total == 0:
        return None
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "error": error,
        "other": other,
    }


def token_timing_from_actors(
    actors: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Aggregate last-invoke token fields across actors for the Harbor-like token bar."""
    cached = 0.0
    uncached = 0.0
    output = 0.0
    any_tok = False
    for actor in actors:
        if not isinstance(actor, Mapping):
            continue
        usage = actor.get("usage")
        if not isinstance(usage, Mapping):
            continue
        inp = _as_float(usage.get("display_input_tokens"))
        if inp is None:
            inp = _as_float(usage.get("input_tokens"))
        out = _as_float(usage.get("output_tokens"))
        cached_read = _as_float(usage.get("cached_read_tokens"))
        if out is not None:
            output += out
            any_tok = True
        if inp is not None:
            any_tok = True
            cr = cached_read if cached_read is not None else 0.0
            cached += cr
            uncached += max(0.0, inp - cr)
        elif cached_read is not None:
            cached += cached_read
            any_tok = True
    if not any_tok:
        return None
    segments: list[dict[str, object]] = [
        {"id": "cached_input", "label": "Cached Input", "tokens": int(round(cached))},
        {"id": "uncached_input", "label": "Uncached Input", "tokens": int(round(uncached))},
        {"id": "output", "label": "Output", "tokens": int(round(output))},
    ]
    total = sum(int(seg["tokens"]) for seg in segments if isinstance(seg["tokens"], int))
    return {"schema": TOKEN_TIMING_SCHEMA, "segments": segments, "total_tokens": total}


def _provenance_fields(lock: Mapping[str, object]) -> tuple[str | None, str | None, str | None]:
    prov = lock.get("provenance")
    if not isinstance(prov, Mapping):
        return None, None, None
    upstream = prov.get("upstream")
    if not isinstance(upstream, Mapping):
        return None, None, None
    return (
        _nonempty_str(upstream.get("url")),
        _nonempty_str(upstream.get("name")),
        _nonempty_str(upstream.get("ref")),
    )


def build_trial_projection(
    evidence_root: Path,
    *,
    result: Mapping[str, object] | None = None,
    phase_timing: Mapping[str, object] | None = None,
    lock: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Build the canonical ``ageval.trial.projection/1`` payload for an Attempt."""
    lock_map: Mapping[str, object] = (
        lock if isinstance(lock, Mapping) else _read_json_mapping(evidence_root / "lock.json")
    )
    result_map: Mapping[str, object] = result if isinstance(result, Mapping) else {}
    timing_map: Mapping[str, object] = phase_timing if isinstance(phase_timing, Mapping) else {}

    raw_profiles = lock_map.get("profiles")
    by_id: dict[str, dict[str, object]] = {}
    if isinstance(raw_profiles, list):
        for item in raw_profiles:
            if isinstance(item, Mapping):
                pid = _nonempty_str(item.get("id"))
                if pid is not None:
                    by_id[pid] = dict(item)

    (
        trajectory_counts,
        jsonl_latency,
        jsonl_count,
        jsonl_usage,
        jsonl_extra,
        term_model,
        term_executor,
        term_entry,
        term_effort,
        session_usage,
        session_extra,
        last_any_usage,
        last_any_extra,
    ) = _scan_trajectory(evidence_root / TRAJECTORY_FILENAME)

    ordered_ids: list[str] = []
    inv_model: dict[str, str] = {}
    inv_executor: dict[str, str] = {}
    inv_entry: dict[str, str] = {}
    inv_effort: dict[str, str] = {}
    latency_sum: dict[str, float] = {}
    invoke_count: dict[str, int] = {}
    last_usage: dict[str, dict[str, object]] = {}
    last_extra: dict[str, dict[str, object]] = {}

    inv_root = evidence_root / "agent" / "invocations"
    if inv_root.is_dir():
        try:
            inv_dirs = sorted(p for p in inv_root.iterdir() if p.is_dir())
        except OSError:
            inv_dirs = []
        for inv in inv_dirs:
            meta = _read_json_mapping(inv / "metadata.json")
            pid = _nonempty_str(meta.get("profile_id"))
            if pid is None:
                continue
            if pid not in ordered_ids:
                ordered_ids.append(pid)
            mid = _nonempty_str(meta.get("model")) or _nonempty_str(meta.get("locked_model"))
            if mid is not None:
                inv_model[pid] = mid
            ek = _nonempty_str(meta.get("executor_kind"))
            if ek is not None:
                inv_executor[pid] = ek
            acp_entry = _nonempty_str(meta.get("acp_entry_id"))
            if acp_entry is not None:
                inv_entry[pid] = acp_entry
            for key in ("actual_reasoning_effort", "locked_reasoning_effort"):
                eff = _nonempty_str(meta.get(key))
                if eff is not None:
                    inv_effort[pid] = eff
                    break
            invoke_count[pid] = invoke_count.get(pid, 0) + 1
            lat = _as_float(meta.get("latency_ms"))
            if lat is not None:
                latency_sum[pid] = latency_sum.get(pid, 0.0) + lat
            sid = _nonempty_str(meta.get("session_id"))
            if sid is not None:
                if sid in session_usage:
                    last_usage[pid] = session_usage[sid]
                if sid in session_extra:
                    last_extra[pid] = session_extra[sid]
            else:
                if last_any_usage is not None:
                    last_usage[pid] = last_any_usage
                if last_any_extra is not None:
                    last_extra[pid] = last_any_extra

    for pid in list(jsonl_usage) + list(jsonl_count) + list(term_model) + list(term_executor):
        if pid not in ordered_ids:
            ordered_ids.append(pid)
    for pid, u in jsonl_usage.items():
        last_usage[pid] = u
    for pid, ex in jsonl_extra.items():
        last_extra[pid] = ex

    if not ordered_ids:
        ordered_ids = list(by_id)

    overlay_by_id = _overlay_bindings(lock_map)
    actors: list[dict[str, object]] = []
    executors: list[str] = []

    for pid in ordered_ids:
        profile = by_id.get(pid, {"id": pid})
        overlay = effective_profile(overlay_by_id, pid)
        ex = (
            _nonempty_str(profile.get("executor"))
            or inv_executor.get(pid)
            or term_executor.get(pid)
            or _nonempty_str((overlay or {}).get("executor"))
        )
        if ex is not None and ex not in executors:
            executors.append(ex)
        model = (
            inv_model.get(pid)
            or term_model.get(pid)
            or _nonempty_str(profile.get("model"))
            or _nonempty_str((overlay or {}).get("model"))
        )
        effort = (
            inv_effort.get(pid)
            or term_effort.get(pid)
            or reasoning_effort_from_profile(overlay)
            or reasoning_effort_from_profile(profile)
            or None
        )
        agent_col = (
            _actor_agent_name(
                profile,
                overlay_binding=overlay,
                inv_entry=inv_entry.get(pid) or term_entry.get(pid),
            )
            or pid
        )
        n_inv = jsonl_count.get(pid) or invoke_count.get(pid, 0)
        lat_total = jsonl_latency.get(pid)
        if lat_total is None:
            lat_total = latency_sum.get(pid)
        usage_summary = summarize_actor_usage(last_usage.get(pid), last_extra.get(pid))
        usage_label = (
            usage_summary.get("label")
            if isinstance(usage_summary, Mapping) and isinstance(usage_summary.get("label"), str)
            else None
        )
        actors.append(
            {
                "role": pid,
                "agent": agent_col,
                "model": model,
                "reasoning_effort": effort,
                "profile_id": pid,
                "executor_kind": ex,
                "invokes": n_inv,
                "latency_ms_sum": lat_total,
                "time_label": format_latency_ms(lat_total, n_inv),
                "usage": usage_summary,
                "usage_label": usage_label,
            }
        )

    framework = executors[0] if executors else None
    did = _nonempty_str(lock_map.get("dataset_id"))
    ver = _nonempty_str(lock_map.get("dataset_version"))
    ref = dataset_ref(did, ver) if did and ver else None
    upstream_url, upstream_name, upstream_ref = _provenance_fields(lock_map)
    total_ms = _as_float(timing_map.get("total_ms"))
    duration = format_duration_ms(total_ms)
    started = _nonempty_str(timing_map.get("started_at"))

    return {
        "schema": PROJECTION_SCHEMA_VERSION,
        "actors": actors,
        "framework": framework,
        "executor_kind": framework,
        "environment": _environment_kind(lock_map, result_map),
        "agent_label": actors[0]["role"] if len(actors) == 1 else None,
        "model_label": actors[0]["model"] if len(actors) == 1 else None,
        "duration": duration,
        "started": started,
        "usage": aggregate_actor_usage(actors),
        "token_timing": token_timing_from_actors(actors),
        "check_counts": _check_counts_from_file(evidence_root / CHECKS_REL),
        "trajectory_counts": trajectory_counts,
        "dataset_id": did,
        "dataset_version": ver,
        "dataset_ref": ref,
        "upstream_url": upstream_url,
        "upstream_name": upstream_name,
        "upstream_ref": upstream_ref,
    }
