"""Replay input manifest for a retained Attempt.

The manifest is the executable reading of ``activity.jsonl``. It records task
and image identity, tool semantics, and each terminal action's arguments. A
redacted or missing command stays non-replayable. This module does not start
an environment and does not substitute recorded stdout for a new execution.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ageval.evidence.activity_log import ActivityLog
from ageval.evidence.store import ACTIVITY_LOG_REL, REPLAY_INPUT_REL

REPLAY_INPUT_FORMAT = "ageval.replay.input/1"
REPLAY_PROVENANCE_FORMAT = "ageval.replay/1"
REPLAY_REPORT_FORMAT = "ageval.replay.report/1"
COMPARATOR_ID = "exit_and_normalized_output"
REDACTED_MARK = "[REDACTED"
TOOL_SEMANTICS_BASH = "bash"
TOOL_SEMANTICS_VERSION = "miniswe.bash/1"
TOOL_SEMANTICS_MCP = "mcp"
TOOL_SEMANTICS_MCP_VERSION = "mcp.tools_call/1"

_HARD_IDENTITY = ("task_id", "dataset_id")
_PROFILE_IDENTITY = ("environment",)
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_DURATION = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:ms|msec|milliseconds|s|sec|secs|seconds|m|min|mins|minutes)\b",
    re.IGNORECASE,
)
_PID = re.compile(r"\b(?:pid|PID)[:\s=#]+\d+\b")

Classify = Callable[[Sequence[Mapping[str, object]]], Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class ReplayDiagnosis:
    """Preflight result. ``error`` is set only when the source cannot be read."""

    replayable: bool
    missing: tuple[str, ...]
    mismatches: tuple[str, ...]
    warnings: tuple[str, ...]
    manifest: Mapping[str, object]
    error: str | None = None
    message: str | None = None

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "format": REPLAY_INPUT_FORMAT,
            "replayable": self.replayable,
            "missing": list(self.missing),
            "mismatches": list(self.mismatches),
            "warnings": list(self.warnings),
            "manifest": dict(self.manifest),
        }
        if self.error:
            payload["error"] = self.error
        if self.message:
            payload["message"] = self.message
        return payload


def identities_from_lock(lock: Mapping[str, object]) -> dict[str, str]:
    """Task, package, and image identity a replay must reconstruct."""
    overlay = lock.get("job_overlay")
    options: Mapping[str, object] = {}
    if isinstance(overlay, Mapping):
        raw = overlay.get("environment_options")
        if isinstance(raw, Mapping):
            options = raw
    image = _text(options.get("image")) or _text(options.get("docker_image"))
    refs = lock.get("resolved_references")
    if not image and isinstance(refs, Mapping):
        image = _text(refs.get("docker_image")) or _text(refs.get("agent_image"))
    return {
        "task_id": _text(lock.get("task_id")),
        "dataset_id": _text(lock.get("dataset_id")),
        "dataset_version": _text(lock.get("dataset_version")),
        "environment": _text(lock.get("environment")),
        "locked_config_digest": _text(lock.get("digest")),
        "eval_digest": _text(lock.get("eval_digest")),
        "image": image,
    }


def pair_tool_calls(
    records: Sequence[object],
) -> tuple[list[dict[str, object]], tuple[str, ...]]:
    """Pair each tool start with its completion, in log order.

    Two starts open at once are ``concurrent_actions``. A start with no
    completion is left incomplete rather than dropped.
    """
    missing: list[str] = []
    open_ids: list[str] = []
    started: dict[str, Mapping[str, object]] = {}
    started_request_ids: dict[str, str] = {}
    finished: dict[str, Mapping[str, object]] = {}
    order: list[str] = []
    for record in records:
        kind = getattr(record, "kind", None)
        status = getattr(record, "status", None)
        payload = getattr(record, "payload", None)
        if kind != "tool_call" or not isinstance(payload, Mapping):
            continue
        call_id = _text(payload.get("tool_call_id"))
        if not call_id:
            missing.append("tool_call_id_missing")
            continue
        if status == "in_flight":
            if open_ids and "concurrent_actions" not in missing:
                missing.append("concurrent_actions")
            if call_id not in started:
                order.append(call_id)
            started[call_id] = payload
            started_request_ids[call_id] = _text(getattr(record, "request_id", None))
            if call_id not in open_ids:
                open_ids.append(call_id)
        elif status == "completed" and call_id in started:
            finished[call_id] = payload
            if call_id in open_ids:
                open_ids.remove(call_id)
        elif status == "aborted" and call_id in open_ids:
            open_ids.remove(call_id)
    pairs: list[dict[str, object]] = []
    for call_id in order:
        start = started[call_id]
        done = finished.get(call_id)
        raw_arguments = start.get("arguments")
        arguments_present = isinstance(raw_arguments, Mapping)
        timeout = start.get("timeout_sec")
        exit_code = done.get("exit_code") if isinstance(done, Mapping) else None
        raw_is_error = done.get("is_error") if isinstance(done, Mapping) else None
        if isinstance(raw_is_error, bool):
            recorded_is_error: bool | None = raw_is_error
        elif isinstance(done, Mapping) and isinstance(done.get("outcome"), str):
            recorded_is_error = done.get("outcome") == "error"
        else:
            recorded_is_error = None
        server_version = (
            _text(done.get("server_version")) if isinstance(done, Mapping) else ""
        ) or _text(start.get("server_version"))
        call_index = start.get("call_index")
        pairs.append(
            {
                "request_id": started_request_ids.get(call_id, ""),
                "tool_call_id": call_id,
                "tool_name": _text(start.get("tool_name")),
                "tool_kind": _text(start.get("tool_kind")),
                "server": _text(start.get("server")),
                "server_version": server_version,
                "call_index": call_index
                if isinstance(call_index, int) and not isinstance(call_index, bool)
                else None,
                "arguments_present": arguments_present,
                "arguments": dict(raw_arguments) if arguments_present else {},
                "timeout_sec": float(timeout)
                if isinstance(timeout, int | float) and not isinstance(timeout, bool)
                else None,
                "completed": done is not None,
                "recorded_exit_code": exit_code
                if isinstance(exit_code, int) and not isinstance(exit_code, bool)
                else None,
                "recorded_is_error": recorded_is_error,
                "recorded_output": done.get("content")
                if isinstance(done, Mapping) and isinstance(done.get("content"), str)
                else "",
                "recorded_structured_content": done.get("structured_content")
                if isinstance(done, Mapping)
                else None,
                "recorded_raw_output": done.get("raw_output")
                if isinstance(done, Mapping)
                else None,
            }
        )
    return pairs, tuple(dict.fromkeys(missing))


def has_redacted_value(value: object) -> bool:
    """True when *value* contains ``[REDACTED`` anywhere in nested JSON structures."""
    if isinstance(value, str):
        return REDACTED_MARK in value
    if isinstance(value, Mapping):
        return any(has_redacted_value(k) or has_redacted_value(v) for k, v in value.items())
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return any(has_redacted_value(item) for item in value)
    return False


def mcp_server_fingerprints(
    mcp_servers: Sequence[Mapping[str, object]] | None,
) -> dict[str, dict[str, object]]:
    """Secret-free server identity table keyed by server name."""
    if not mcp_servers:
        return {}
    out: dict[str, dict[str, object]] = {}
    for raw in mcp_servers:
        if not isinstance(raw, Mapping):
            continue
        name = _text(raw.get("name"))
        if not name:
            continue
        entry: dict[str, object] = {
            "name": name,
            "transport": _text(raw.get("transport")).lower(),
            "resettable": raw.get("resettable") is not False,
        }
        cmd = _text(raw.get("command"))
        if cmd:
            entry["command"] = cmd
        raw_args = raw.get("args")
        if isinstance(raw_args, Sequence) and not isinstance(raw_args, str | bytes):
            entry["args"] = [str(item) for item in raw_args]
        url = _text(raw.get("url"))
        if url:
            entry["url"] = url
        version = _text(raw.get("version"))
        if version:
            entry["version"] = version
        digest = _text(raw.get("digest"))
        if digest:
            entry["digest"] = digest
        image = _text(raw.get("image"))
        if image:
            entry["image"] = image
        raw_env = raw.get("env")
        if isinstance(raw_env, Mapping) and raw_env:
            entry["env"] = {str(k): str(v) for k, v in sorted(raw_env.items())}
        out[name] = entry
    return out


def classify_mcp_actions(
    pairs: Sequence[Mapping[str, object]],
    *,
    mcp_servers: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Classify recorded ``tool_kind: "mcp"`` call pairs with strict preflight."""
    server_map = mcp_server_fingerprints(mcp_servers)
    actions: list[dict[str, object]] = []
    missing: list[str] = []
    for index, pair in enumerate(pairs, start=1):
        kind = _text(pair.get("tool_kind"))
        req_id = _text(pair.get("request_id"))
        server = _text(pair.get("server"))
        tool_name = _text(pair.get("tool_name"))
        raw_args = pair.get("arguments")
        args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        row_missing: list[str] = []
        if kind == "domain" or req_id.startswith("obs_"):
            row_missing.append("record_observation_only")
        elif kind != "mcp":
            row_missing.append("unsupported_action")
        else:
            if not server:
                row_missing.append("server_missing")
            if not tool_name:
                row_missing.append("tool_name_missing")
            if pair.get("arguments_present") is False:
                row_missing.append("arguments_missing")
            elif has_redacted_value(args):
                row_missing.append("arguments_redacted")
            if pair.get("completed") is not True:
                row_missing.append("action_incomplete")
            if server and server_map:
                spec = server_map.get(server)
                if spec is None:
                    row_missing.append("unknown_mcp_server")
                elif spec.get("resettable") is False:
                    row_missing.append("mcp_server_not_resettable")
        action_row: dict[str, object] = {
            "ordinal": index,
            "tool_call_id": _text(pair.get("tool_call_id")),
            "tool_kind": kind,
            "server": server,
            "server_version": _text(pair.get("server_version")),
            "tool_name": tool_name,
            "arguments": args,
            "timeout_sec": pair.get("timeout_sec"),
            "recorded_is_error": pair.get("recorded_is_error"),
            "recorded_output": str(pair.get("recorded_output") or ""),
            "executable": not row_missing,
            "missing": row_missing,
        }
        if pair.get("recorded_structured_content") is not None:
            action_row["recorded_structured_content"] = pair.get("recorded_structured_content")
        if pair.get("recorded_raw_output") is not None:
            action_row["recorded_raw_output"] = pair.get("recorded_raw_output")
        actions.append(action_row)
        missing.extend(row_missing)
    return {
        "tool_semantics": TOOL_SEMANTICS_MCP,
        "tool_semantics_version": TOOL_SEMANTICS_MCP_VERSION,
        "actions": actions,
        "missing": list(dict.fromkeys(missing)),
    }


def _is_record_observation_only(
    pairs: Sequence[Mapping[str, object]],
    classified: Mapping[str, object],
) -> bool:
    if not pairs:
        return False
    all_obs_prefix = all(_text(pair.get("request_id")).startswith("obs_") for pair in pairs)
    if all_obs_prefix:
        return True
    all_domain = all(_text(pair.get("tool_kind")) == "domain" for pair in pairs)
    if not all_domain:
        return False
    extra = classified.get("missing")
    return isinstance(extra, Sequence) and "terminal_replay_unsupported" in extra


def unsupported_classification(
    pairs: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Executor that has no terminal-action adapter."""
    del pairs
    return {
        "tool_semantics": "",
        "tool_semantics_version": "",
        "actions": [],
        "missing": ["terminal_replay_unsupported"],
    }


def build_replay_input(
    records: Sequence[object],
    identities: Mapping[str, str],
    classifier: Classify,
    *,
    mcp_servers: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Build ``ageval.replay.input/1`` without reading or writing a box."""
    pairs, pair_missing = pair_tool_calls(records)
    has_mcp = any(_text(pair.get("tool_kind")) == "mcp" for pair in pairs)
    if has_mcp:
        classified: Mapping[str, object] = classify_mcp_actions(pairs, mcp_servers=mcp_servers)
    else:
        classified = classifier(pairs)
        if _is_record_observation_only(pairs, classified):
            classified = {
                "tool_semantics": "",
                "tool_semantics_version": "",
                "actions": [],
                "missing": ["record_observation_only"],
            }
    actions = classified.get("actions")
    action_rows: list[dict[str, object]] = (
        [dict(item) for item in actions if isinstance(item, Mapping)]
        if isinstance(actions, Sequence) and not isinstance(actions, str | bytes)
        else []
    )
    missing = list(pair_missing)
    extra = classified.get("missing")
    if isinstance(extra, Sequence) and not isinstance(extra, str):
        missing.extend(str(item) for item in extra if str(item))
    for row in action_rows:
        row_missing = row.get("missing")
        if isinstance(row_missing, Sequence) and not isinstance(row_missing, str):
            missing.extend(str(item) for item in row_missing if str(item))
        if row.get("executable") is not True:
            token = "action_not_executable"
            if token not in missing:
                missing.append(token)
    if (
        not action_rows
        and "terminal_replay_unsupported" not in missing
        and "record_observation_only" not in missing
    ):
        missing.append("no_terminal_actions")
    warnings: list[str] = []
    if not identities.get("eval_digest"):
        warnings.append("eval_digest_unrecorded")
    deduped = tuple(dict.fromkeys(missing))
    doc: dict[str, object] = {
        "format": REPLAY_INPUT_FORMAT,
        "replayable": not deduped and bool(action_rows),
        "missing": list(deduped),
        "warnings": warnings,
        "identities": dict(identities),
        "tool_semantics": _text(classified.get("tool_semantics")),
        "tool_semantics_version": _text(classified.get("tool_semantics_version")),
        "actions": action_rows,
    }
    fingerprints = mcp_server_fingerprints(mcp_servers)
    if fingerprints:
        doc["mcp_servers"] = list(fingerprints.values())
    return doc


def write_replay_input(attempt_dir: Path, document: Mapping[str, object]) -> Path:
    path = attempt_dir / REPLAY_INPUT_REL
    path.write_text(
        json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def read_replay_input(attempt_dir: Path) -> dict[str, object] | None:
    path = attempt_dir / REPLAY_INPUT_REL
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("format") != REPLAY_INPUT_FORMAT:
        return None
    return raw


def compare_identities(
    source: Mapping[str, str],
    current: Mapping[str, str],
    *,
    source_semantics: str = "",
    current_semantics: str = "",
    allow_profile_diff: bool = False,
    allow_mcp_diff: bool = False,
    source_mcp_servers: Sequence[Mapping[str, object]] | None = None,
    current_mcp_servers: Sequence[Mapping[str, object]] | None = None,
    used_servers: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """Fields that must match before a fresh environment starts."""
    mismatches: list[str] = []
    for key in _HARD_IDENTITY:
        if source.get(key) != current.get(key):
            mismatches.append(key)
    if not allow_profile_diff:
        for key in _PROFILE_IDENTITY:
            if source.get(key) != current.get(key):
                mismatches.append(key)
        source_image = source.get("image") or ""
        current_image = current.get("image") or ""
        if source_image != current_image and (source_image or current_image):
            mismatches.append("image")
    source_digest = source.get("eval_digest") or ""
    current_digest = current.get("eval_digest") or ""
    if source_digest and current_digest and source_digest != current_digest:
        mismatches.append("eval_digest")
    if source_semantics and current_semantics and source_semantics != current_semantics:
        mismatches.append("tool_semantics_version")
    if (
        source_semantics == TOOL_SEMANTICS_MCP_VERSION
        and not allow_mcp_diff
        and source_mcp_servers is not None
        and current_mcp_servers is not None
    ):
        src_map = mcp_server_fingerprints(source_mcp_servers)
        cur_map = mcp_server_fingerprints(current_mcp_servers)
        names = list(used_servers) if used_servers else sorted(set(src_map) | set(cur_map))
        for name in names:
            if src_map.get(name) != cur_map.get(name):
                mismatches.append("mcp_servers")
                break
    return tuple(mismatches)


def _activity_has_mcp_calls(records: Sequence[object]) -> bool:
    for record in records:
        if getattr(record, "kind", None) != "tool_call":
            continue
        payload = getattr(record, "payload", None)
        if isinstance(payload, Mapping) and _text(payload.get("tool_kind")) == "mcp":
            return True
    return False


def _mcp_server_rows(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def diagnose_replay(
    attempt_dir: Path,
    current: Mapping[str, str],
    classifier: Classify,
    *,
    current_mcp_servers: Sequence[Mapping[str, object]] | None = None,
    allow_profile_diff: bool = False,
    allow_mcp_diff: bool = False,
    override_server_names: Sequence[str] = (),
) -> ReplayDiagnosis:
    """Read retained activity and refuse before any replay effect."""
    activity_path = attempt_dir / ACTIVITY_LOG_REL
    persisted = read_replay_input(attempt_dir)
    if persisted is None and not activity_path.is_file():
        return ReplayDiagnosis(
            replayable=False,
            missing=("recovery_state_missing",),
            mismatches=(),
            warnings=(),
            manifest={},
            error="recovery_state_missing",
            message="activity.jsonl and replay-input.json were not retained",
        )
    log = ActivityLog.open(activity_path) if activity_path.is_file() else None
    if log is not None and log.corrupt:
        return ReplayDiagnosis(
            replayable=False,
            missing=("activity_log_corrupt",),
            mismatches=(),
            warnings=(),
            manifest=persisted or {},
            error="activity_log_corrupt",
            message=log.corrupt,
        )
    source_lock = _lock_or_empty(attempt_dir)
    source_mcp_rows = _mcp_server_rows(source_lock.get("mcp_servers"))
    if persisted is None or (
        log is not None
        and not _text(persisted.get("tool_semantics"))
        and _activity_has_mcp_calls(log.records)
    ):
        assert log is not None
        source_ids = identities_from_lock(source_lock)
        persisted = build_replay_input(
            log.records,
            source_ids,
            classifier,
            mcp_servers=source_mcp_rows or None,
        )

    source_ids = persisted.get("identities")
    identities = source_ids if isinstance(source_ids, Mapping) else {}
    typed = {str(key): _text(value) for key, value in identities.items()}
    semantics = _text(persisted.get("tool_semantics"))
    semantics_version = _text(persisted.get("tool_semantics_version"))

    manifest_mcp_rows = _mcp_server_rows(persisted.get("mcp_servers")) or source_mcp_rows
    target_mcp_rows = (
        list(current_mcp_servers) if current_mcp_servers is not None else manifest_mcp_rows
    )
    target_mcp_map = mcp_server_fingerprints(target_mcp_rows)

    missing = _string_list(persisted.get("missing"))
    warnings = _string_list(persisted.get("warnings"))

    for override_name in override_server_names:
        if override_name not in target_mcp_map and "unknown_mcp_override_target" not in missing:
            missing.append("unknown_mcp_override_target")

    used_servers: list[str] = []
    if semantics == TOOL_SEMANTICS_MCP:
        raw_actions = persisted.get("actions")
        action_rows = (
            [item for item in raw_actions if isinstance(item, Mapping)]
            if isinstance(raw_actions, Sequence)
            else []
        )
        for row in action_rows:
            server = _text(row.get("server"))
            if not server:
                continue
            if server not in used_servers:
                used_servers.append(server)
            spec = target_mcp_map.get(server)
            if spec is None:
                if "unknown_mcp_server" not in missing:
                    missing.append("unknown_mcp_server")
            elif spec.get("resettable") is False and "mcp_server_not_resettable" not in missing:
                missing.append("mcp_server_not_resettable")

    current_semantics = (
        TOOL_SEMANTICS_MCP_VERSION
        if semantics == TOOL_SEMANTICS_MCP
        else _classifier_version(classifier)
    )
    mismatches = compare_identities(
        typed,
        current,
        source_semantics=semantics_version,
        current_semantics=current_semantics,
        allow_profile_diff=allow_profile_diff,
        allow_mcp_diff=allow_mcp_diff,
        source_mcp_servers=manifest_mcp_rows or None,
        current_mcp_servers=target_mcp_rows if current_mcp_servers is not None else None,
        used_servers=used_servers or None,
    )
    replayable = persisted.get("replayable") is True and not missing and not mismatches
    message = None
    error = None
    if not replayable:
        error = (
            mismatches[0] if mismatches else (missing[0] if missing else "replay_not_replayable")
        )
        message = _diagnosis_message(error, missing, mismatches)
    return ReplayDiagnosis(
        replayable=replayable,
        missing=tuple(missing),
        mismatches=mismatches,
        warnings=tuple(warnings),
        manifest=persisted,
        error=error,
        message=message,
    )


def normalize_output(text: str) -> str:
    """Drop timestamp, duration, and pid tokens. Other text stays."""
    out = _TIME.sub("<time>", text)
    out = _DURATION.sub("<duration>", out)
    return _PID.sub("<pid>", out)


def action_divergence(
    planned: Mapping[str, object],
    observed_exit: int,
    observed_output: str,
) -> dict[str, object] | None:
    """First meaningful difference for one executed action, or None."""
    recorded_exit = planned.get("recorded_exit_code")
    if (
        isinstance(recorded_exit, int)
        and not isinstance(recorded_exit, bool)
        and recorded_exit != observed_exit
    ):
        return {
            "ordinal": planned.get("ordinal"),
            "tool_call_id": planned.get("tool_call_id"),
            "field": "exit_code",
            "recorded_exit_code": recorded_exit,
            "observed_exit_code": observed_exit,
        }
    recorded_output = planned.get("recorded_output")
    if isinstance(recorded_output, str) and normalize_output(recorded_output) != normalize_output(
        observed_output
    ):
        return {
            "ordinal": planned.get("ordinal"),
            "tool_call_id": planned.get("tool_call_id"),
            "field": "output",
            "recorded_exit_code": recorded_exit
            if isinstance(recorded_exit, int) and not isinstance(recorded_exit, bool)
            else None,
            "observed_exit_code": observed_exit,
        }
    return None


def _classifier_version(classifier: Classify) -> str:
    sample = classifier(())
    return _text(sample.get("tool_semantics_version"))


def _diagnosis_message(
    error: str,
    missing: Sequence[str],
    mismatches: Sequence[str],
) -> str:
    if mismatches:
        return "initial inputs differ: " + ", ".join(mismatches)
    if missing:
        return "replay input is incomplete: " + ", ".join(missing)
    return error


def _lock_or_empty(attempt_dir: Path) -> dict[str, object]:
    path = attempt_dir / "lock.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [str(item) for item in value if str(item)]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def command_redacted(command: str) -> bool:
    return REDACTED_MARK in command


def replay_marker(result: object, summary: object) -> dict[str, object] | None:
    """Projection for list and detail views. Uses the child document only."""
    raw = _replay_doc(result) or _replay_doc(summary)
    if raw is None and isinstance(summary, Mapping):
        raw = _replay_doc(summary.get("result"))
    if raw is None:
        return None
    parent = raw.get("parent_attempt_id")
    if not isinstance(parent, str) or not parent.strip():
        return None
    divergence = raw.get("first_divergence")
    point = divergence if isinstance(divergence, Mapping) else {}
    ordinal = point.get("ordinal")
    out: dict[str, object] = {
        "parent_attempt_id": parent,
        "status": _text(raw.get("status")),
        "field": _text(point.get("field")),
        "ordinal": ordinal if isinstance(ordinal, int) and not isinstance(ordinal, bool) else None,
        "artifact_id": _text(point.get("artifact_id")),
    }
    for str_key in (
        "format",
        "source_locked_config_digest",
        "child_locked_config_digest",
        "tool_semantics",
        "tool_semantics_version",
        "comparator",
        "state_diff_summary",
    ):
        val = _text(raw.get(str_key))
        if val:
            out[str_key] = val
    for int_key in ("actions_executed", "actions_planned"):
        val_i = raw.get(int_key)
        if isinstance(val_i, int) and not isinstance(val_i, bool):
            out[int_key] = val_i
    for bool_key in ("evaluated", "reproduced_failure"):
        val_b = raw.get(bool_key)
        if isinstance(val_b, bool):
            out[bool_key] = val_b
    for map_key in (
        "comparator_options",
        "source_mcp_servers",
        "target_mcp_servers",
        "applied_overrides",
    ):
        val_m = raw.get(map_key)
        if isinstance(val_m, Mapping) and val_m:
            out[map_key] = dict(val_m)
    if point:
        div_out: dict[str, object] = {
            "ordinal": ordinal
            if isinstance(ordinal, int) and not isinstance(ordinal, bool)
            else None,
            "tool_call_id": _text(point.get("tool_call_id")),
            "field": _text(point.get("field")),
        }
        for exit_key in ("recorded_exit_code", "observed_exit_code"):
            ev = point.get(exit_key)
            if isinstance(ev, int) and not isinstance(ev, bool):
                div_out[exit_key] = ev
        for opt_key in ("artifact_id", "server", "tool_name", "path", "diff_summary"):
            ov = _text(point.get(opt_key))
            if ov:
                div_out[opt_key] = ov
        out["first_divergence"] = div_out
    return out


def _replay_doc(value: object) -> Mapping[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    replay = value.get("replay")
    if isinstance(replay, Mapping) and replay.get("parent_attempt_id"):
        return replay
    return None
