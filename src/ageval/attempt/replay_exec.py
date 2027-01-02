"""Execute a diagnosed terminal or MCP replay program inside a fresh box.

Core stores the new observations and the first divergence. Terminal actions
dispatch through the bound executor; MCP actions dispatch through the fresh
box's ``McpRecordingProxy`` without invoking any solver model or reading
recorded stdout back as the result.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ageval.evidence.locators import default_runs_root
from ageval.evidence.redaction import redact_value
from ageval.evidence.replay_compare import (
    SemanticComparatorConfig,
    mcp_action_divergence,
    semantic_artifact_divergence,
)
from ageval.evidence.replay_input import (
    COMPARATOR_ID,
    REPLAY_PROVENANCE_FORMAT,
    TOOL_SEMANTICS_MCP,
    action_divergence,
)
from ageval.evidence.store import REPLAY_OBSERVATIONS_REL, TASK_ARTIFACTS_REL
from ageval.evidence.trajectory import TRAJECTORY_FILENAME
from ageval.runtime.mcp_proxy import extract_mcp_text_content

_SESSION = "replay"
_INVOKE = "replay"


async def execute_recorded_actions(ctx: Any) -> dict[str, object]:
    """Run the manifest in order. Stop at the first meaningful divergence."""
    manifest = ctx.replay_plan if isinstance(ctx.replay_plan, Mapping) else {}
    actions = manifest.get("actions")
    planned = (
        [item for item in actions if isinstance(item, Mapping)]
        if isinstance(actions, Sequence) and not isinstance(actions, str | bytes)
        else []
    )
    executable = [item for item in planned if item.get("executable") is True]
    if str(manifest.get("tool_semantics") or "") == TOOL_SEMANTICS_MCP:
        return await _execute_mcp_actions(ctx, manifest, executable)
    return await _execute_bash_actions(ctx, executable)


async def _execute_bash_actions(
    ctx: Any, executable: list[Mapping[str, object]]
) -> dict[str, object]:
    observations: list[dict[str, object]] = []
    divergence: dict[str, object] | None = None
    reproduced = False
    executed = 0
    try:
        placement = ctx.host.placement()
        dispatch = _dispatch(ctx)
        for action in executable:
            observed = await dispatch(ctx.host, action, placement)
            executed += 1
            exit_code = int(observed.get("exit_code") or 0)
            output = str(observed.get("output") or "")
            _record_observation(ctx, action, exit_code, output)
            row = {
                "ordinal": action.get("ordinal"),
                "tool_call_id": action.get("tool_call_id"),
                "exit_code": exit_code,
                "output": output,
                "raw_output": str(observed.get("raw_output") or output),
            }
            observations.append(row)
            found = action_divergence(action, exit_code, output)
            if found is not None:
                divergence = found
                break
            recorded_exit = action.get("recorded_exit_code")
            if (
                isinstance(recorded_exit, int)
                and not isinstance(recorded_exit, bool)
                and recorded_exit != 0
            ):
                reproduced = True
    except Exception as exc:  # noqa: BLE001 — the phase records the dispatch failure
        _store(ctx, observations, divergence, executed, len(executable), reproduced, error=True)
        return {
            "ok": False,
            "error": "terminal_replay_failed",
            "message": f"{type(exc).__name__}: {exc}",
        }
    _store(ctx, observations, divergence, executed, len(executable), reproduced, error=False)
    return {"ok": True, "replay_status": "diverged" if divergence else "matched"}


async def _execute_mcp_actions(
    ctx: Any,
    manifest: Mapping[str, object],
    executable: list[Mapping[str, object]],
) -> dict[str, object]:
    """Execute recorded MCP ``tools/call`` actions against fresh box MCP servers."""
    comparator = _mcp_comparator(ctx)
    source_versions = _source_mcp_versions(manifest)
    observations: list[dict[str, object]] = []
    divergence: dict[str, object] | None = None
    reproduced = False
    executed = 0
    try:
        proxy = _mcp_proxy(ctx)
        for action in executable:
            server = str(action.get("server") or "").strip()
            tool_name = str(action.get("tool_name") or "").strip()
            call_id = str(action.get("tool_call_id") or f"mcp_{action.get('ordinal')}")
            raw_args = action.get("arguments")
            arguments = dict(raw_args) if isinstance(raw_args, Mapping) else {}
            raw_timeout = action.get("timeout_sec")
            timeout = (
                float(raw_timeout)
                if isinstance(raw_timeout, int | float) and not isinstance(raw_timeout, bool)
                else 60.0
            )
            # McpRecordingProxy.call_tool records in_flight + completed onto ctx.activity.
            raw_result = await asyncio.to_thread(
                proxy.call_tool,
                server,
                tool_name,
                arguments,
                session_id=_SESSION,
                invoke_request_id=_INVOKE,
                tool_call_id=call_id,
                timeout=timeout,
            )
            executed += 1
            result_map = raw_result if isinstance(raw_result, Mapping) else {}
            is_error = bool(result_map.get("isError"))
            structured = result_map.get("structuredContent")
            text = extract_mcp_text_content(result_map)
            row: dict[str, object] = {
                "ordinal": action.get("ordinal"),
                "tool_call_id": call_id,
                "server": server,
                "tool_name": tool_name,
                "is_error": is_error,
                "output": text,
                "raw_output": dict(result_map),
            }
            if structured is not None:
                row["structured_content"] = structured
            observations.append(row)
            found = mcp_action_divergence(
                action,
                observed_is_error=is_error,
                observed_structured=structured,
                observed_text=text,
                observed_raw_output=result_map,
                config=comparator,
            )
            if found is not None:
                divergence = found
                break
            if action.get("recorded_is_error") is True:
                reproduced = True
    except Exception as exc:  # noqa: BLE001 — the phase records the MCP replay failure
        target_versions = _target_mcp_versions(ctx)
        _store(
            ctx,
            observations,
            divergence,
            executed,
            len(executable),
            reproduced,
            error=True,
            comparator_id=comparator.comparator_id,
            comparator_options=comparator.as_options(),
            source_mcp_servers=source_versions,
            target_mcp_servers=target_versions,
        )
        return {
            "ok": False,
            "error": "mcp_replay_failed",
            "message": f"{type(exc).__name__}: {exc}",
        }
    target_versions = _target_mcp_versions(ctx)
    _store(
        ctx,
        observations,
        divergence,
        executed,
        len(executable),
        reproduced,
        error=False,
        comparator_id=comparator.comparator_id,
        comparator_options=comparator.as_options(),
        source_mcp_servers=source_versions,
        target_mcp_servers=target_versions,
    )
    return {"ok": True, "replay_status": "diverged" if divergence else "matched"}


def note_artifact_divergence(ctx: Any) -> None:
    """Compare harvested declared artifacts after the action program stops."""
    provenance = ctx.replay_provenance if isinstance(ctx.replay_provenance, dict) else None
    if provenance is None or provenance.get("status") != "matched":
        return
    source = getattr(ctx, "replay_source_dir", None)
    if not isinstance(source, Path):
        return
    found = _artifact_divergence(ctx, source)
    if found is None:
        return
    provenance["status"] = "diverged"
    provenance["first_divergence"] = found
    provenance["reproduced_failure"] = False
    summary = found.get("diff_summary")
    if isinstance(summary, str) and summary:
        provenance["state_diff_summary"] = summary


def _mcp_proxy(ctx: Any) -> Any:
    mgr = getattr(ctx, "mcp_runtime", None)
    proxy = getattr(mgr, "proxy", None) if mgr is not None else None
    if proxy is not None and callable(getattr(proxy, "call_tool", None)):
        return proxy
    services = getattr(ctx, "services", None)
    getter = getattr(services, "get", None)
    if callable(getter):
        svc = getter("mcp_proxy")
        if svc is not None and callable(getattr(svc, "call_tool", None)):
            return svc
    raise RuntimeError("mcp_replay_proxy_unavailable")


def _mcp_comparator(ctx: Any) -> SemanticComparatorConfig:
    raw = getattr(ctx, "replay_comparator", None)
    if isinstance(raw, SemanticComparatorConfig):
        return raw
    return SemanticComparatorConfig()


def _source_mcp_versions(manifest: Mapping[str, object]) -> dict[str, str]:
    versions: dict[str, str] = {}
    raw_servers = manifest.get("mcp_servers")
    if isinstance(raw_servers, Sequence) and not isinstance(raw_servers, str | bytes):
        for item in raw_servers:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            ver = str(item.get("version") or item.get("digest") or "").strip()
            if name and ver:
                versions[name] = ver
    raw_actions = manifest.get("actions")
    if isinstance(raw_actions, Sequence) and not isinstance(raw_actions, str | bytes):
        for item in raw_actions:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("server") or "").strip()
            ver = str(item.get("server_version") or "").strip()
            if name and ver:
                versions[name] = ver
    return versions


def _target_mcp_versions(ctx: Any) -> dict[str, str]:
    versions: dict[str, str] = {}
    mgr = getattr(ctx, "mcp_runtime", None)
    servers = getattr(mgr, "servers", None) if mgr is not None else None
    if isinstance(servers, Mapping):
        for name, handle in servers.items():
            ver = str(
                getattr(handle, "server_version", None)
                or getattr(handle, "version", None)
                or getattr(handle, "digest", None)
                or ""
            ).strip()
            if ver:
                versions[str(name)] = ver
    return versions


def _dispatch(ctx: Any):
    from ageval.plugins.slots import EXECUTOR

    winner = ctx.bindings.winners.get(EXECUTOR)
    impl = getattr(winner, "impl", None)
    method = getattr(impl, "dispatch_terminal_action", None)
    if method is None:
        raise RuntimeError("terminal_replay_unsupported")
    return method


def _record_observation(
    ctx: Any, action: Mapping[str, object], exit_code: int, output: str
) -> None:
    log = ctx.activity
    if log is None:
        return
    call_id = str(action.get("tool_call_id") or f"bash_{action.get('ordinal')}")
    arguments = action.get("arguments")
    timeout = action.get("timeout_sec")
    log.append(
        request_id=f"tool_{_SESSION}_{call_id}",
        kind="tool_call",
        status="in_flight",
        payload={
            "session_id": _SESSION,
            "invoke_request_id": _INVOKE,
            "tool_call_id": call_id,
            "tool_name": "bash",
            "tool_kind": "execute",
            "arguments": dict(arguments) if isinstance(arguments, Mapping) else {},
            "replay_safe": False,
            "system_effect": False,
            "timeout_sec": float(timeout)
            if isinstance(timeout, int | float) and not isinstance(timeout, bool)
            else None,
            "deadline_utc": None,
        },
    )
    log.append(
        request_id=f"tool_{_SESSION}_{call_id}",
        kind="tool_call",
        status="completed",
        payload={
            "session_id": _SESSION,
            "invoke_request_id": _INVOKE,
            "tool_call_id": call_id,
            "outcome": "ok" if exit_code == 0 else "error",
            "exit_code": exit_code,
            "content": output,
            "stderr": None,
            "raw_output": None,
            "checkpoint_seq": None,
        },
    )


def _extra_sentinels(ctx: Any) -> tuple[str, ...]:
    collected: list[str] = []
    for source in (
        getattr(getattr(ctx, "evidence", None), "sentinels", None),
        getattr(getattr(ctx, "activity", None), "sentinels", None),
        getattr(getattr(ctx, "mcp_runtime", None), "sentinels", None),
    ):
        if isinstance(source, list | tuple | set | frozenset):
            for item in source:
                if isinstance(item, str) and item and item not in collected:
                    collected.append(item)
    return tuple(collected)


def _store(
    ctx: Any,
    observations: list[dict[str, object]],
    divergence: dict[str, object] | None,
    executed: int,
    planned: int,
    reproduced: bool,
    *,
    error: bool,
    comparator_id: str = COMPARATOR_ID,
    comparator_options: Mapping[str, object] | None = None,
    source_mcp_servers: Mapping[str, str] | None = None,
    target_mcp_servers: Mapping[str, str] | None = None,
) -> None:
    root = ctx.evidence.root
    path = root / REPLAY_OBSERVATIONS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    sentinels = _extra_sentinels(ctx)
    lines = []
    for row in observations:
        cleaned = redact_value(row, extra_sentinels=sentinels)
        lines.append(json.dumps(cleaned, ensure_ascii=False, sort_keys=True))
    path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
    manifest = ctx.replay_plan if isinstance(ctx.replay_plan, Mapping) else {}
    identities = manifest.get("identities")
    source_ids = identities if isinstance(identities, Mapping) else {}
    status = "error" if error else "diverged" if divergence else "matched"
    payload: dict[str, object] = {
        "format": REPLAY_PROVENANCE_FORMAT,
        "parent_attempt_id": str(getattr(ctx, "replay_source_id", "") or ""),
        "source_locked_config_digest": str(source_ids.get("locked_config_digest") or ""),
        "child_locked_config_digest": str(getattr(ctx.lock, "digest", "") or ""),
        "tool_semantics": str(manifest.get("tool_semantics") or ""),
        "tool_semantics_version": str(manifest.get("tool_semantics_version") or ""),
        "status": status,
        "comparator": comparator_id,
        "actions_executed": executed,
        "actions_planned": planned,
        "evaluated": False,
        "reproduced_failure": reproduced and divergence is None and not error,
    }
    if comparator_options:
        payload["comparator_options"] = dict(comparator_options)
    if source_mcp_servers:
        payload["source_mcp_servers"] = dict(source_mcp_servers)
    if target_mcp_servers:
        payload["target_mcp_servers"] = dict(target_mcp_servers)
    applied_overrides = getattr(ctx, "replay_overrides", None)
    if isinstance(applied_overrides, Mapping) and applied_overrides:
        payload["applied_overrides"] = dict(applied_overrides)
    if divergence is not None:
        payload["first_divergence"] = divergence
    ctx.replay_provenance = payload


def replay_display_rows(ctx: Any) -> list[dict[str, object]]:
    """Sealed trajectory rows for a replay that did not invoke a model.

    The page reads ``trajectory.jsonl``. Replay has no invocation archive, so
    the fold would otherwise seal an empty file. These rows are the task text
    from the source trajectory plus each action actually executed here, with
    the new observation. Model usage is not copied. The terminal records
    ``unavailable: not_reported`` so the seal accepts the file.
    """
    plan = ctx.replay_plan if isinstance(getattr(ctx, "replay_plan", None), Mapping) else None
    if plan is None:
        return []
    actions = plan.get("actions")
    planned = (
        [item for item in actions if isinstance(item, Mapping)]
        if isinstance(actions, Sequence) and not isinstance(actions, str | bytes)
        else []
    )
    observations = _read_observations(getattr(getattr(ctx, "evidence", None), "root", None))
    by_id = {str(item.get("tool_call_id") or ""): item for item in observations}
    prompt, profile_id = _source_prompt(ctx)
    session_id = _SESSION
    rows: list[dict[str, object]] = []
    if prompt:
        rows.append(
            {
                "type": "turn",
                "role": "user",
                "content": prompt,
                "turn_index": 1,
                "session_id": session_id,
                "source": "ageval",
                "profile_id": profile_id,
            }
        )
    is_mcp = str(plan.get("tool_semantics") or "") == TOOL_SEMANTICS_MCP
    for action in planned:
        if action.get("executable") is not True:
            continue
        call_id = str(action.get("tool_call_id") or "")
        if call_id not in by_id:
            continue
        observed = by_id[call_id]
        raw_args = action.get("arguments")
        arguments = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        if is_mcp:
            server = str(action.get("server") or observed.get("server") or "")
            tool_name = str(action.get("tool_name") or observed.get("tool_name") or "")
            is_error = bool(observed.get("is_error"))
            status = "failed" if is_error else "completed"
            output = observed.get("output")
            content = output if isinstance(output, str) else ""
            raw_out = observed.get("structured_content") or observed.get("raw_output") or content
            fn_name = f"{server}.{tool_name}" if server and tool_name else (tool_name or "mcp")
            rows.append(
                {
                    "type": "tool_call",
                    "tool_call_id": call_id,
                    "function_name": fn_name,
                    "title": f"{server} / {tool_name}" if server else tool_name,
                    "args": arguments,
                    "status": status,
                    "turn_index": 1,
                    "session_id": session_id,
                    "source": "mcp",
                    "profile_id": profile_id,
                }
            )
            rows.append(
                {
                    "type": "observation",
                    "tool_call_id": call_id,
                    "status": status,
                    "content": content,
                    "raw_output": raw_out,
                    "turn_index": 1,
                    "session_id": session_id,
                    "source": "mcp",
                    "profile_id": profile_id,
                }
            )
            continue
        command = str(arguments.get("command") or "")
        exit_code = observed.get("exit_code")
        status = "completed" if exit_code == 0 else "failed"
        raw = observed.get("raw_output")
        output = observed.get("output")
        content = raw if isinstance(raw, str) and raw else output if isinstance(output, str) else ""
        rows.append(
            {
                "type": "tool_call",
                "tool_call_id": call_id,
                "function_name": "bash",
                "title": "bash",
                "args": {"command": command},
                "status": status,
                "turn_index": 1,
                "session_id": session_id,
                "source": "miniswe",
                "profile_id": profile_id,
            }
        )
        rows.append(
            {
                "type": "observation",
                "tool_call_id": call_id,
                "status": status,
                "content": content,
                "raw_output": content,
                "turn_index": 1,
                "session_id": session_id,
                "source": "miniswe",
                "profile_id": profile_id,
            }
        )
    provenance = (
        ctx.replay_provenance
        if isinstance(getattr(ctx, "replay_provenance", None), Mapping)
        else {}
    )
    rows.append(
        {
            "type": "terminal",
            "ok": provenance.get("status") != "error",
            "error": None,
            "turn_index": 1,
            "session_id": session_id,
            "source": "ageval",
            "profile_id": profile_id,
            "usage": {"unavailable": "not_reported"},
            "metadata": {
                "executor_kind": "mcp" if is_mcp else "miniswe",
                "profile_id": profile_id,
                "replay": True,
                "parent_attempt_id": str(
                    provenance.get("parent_attempt_id")
                    or getattr(ctx, "replay_source_id", "")
                    or ""
                ),
                "replay_status": str(provenance.get("status") or ""),
            },
        }
    )
    return rows


def _read_observations(root: Path | None) -> list[dict[str, object]]:
    if root is None:
        return []
    path = root / REPLAY_OBSERVATIONS_REL
    if not path.is_file():
        return []
    rows: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _source_prompt(ctx: Any) -> tuple[str, str]:
    parent = str(getattr(ctx, "replay_source_id", "") or "")
    dataset = getattr(ctx, "dataset_root", None)
    if not parent or not isinstance(dataset, Path) or parent in {".", ".."} or "/" in parent:
        return "", "solver"
    path = default_runs_root(dataset) / parent / TRAJECTORY_FILENAME
    if not path.is_file():
        return "", "solver"
    prompt = ""
    profile_id = "solver"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "turn" and row.get("role") == "user" and not prompt:
            prompt = str(row.get("content") or "")
        raw_profile = row.get("profile_id")
        if isinstance(raw_profile, str) and raw_profile.strip():
            profile_id = raw_profile.strip()
            if prompt:
                break
    return prompt, profile_id


def _artifact_divergence(ctx: Any, source: Path) -> dict[str, object] | None:
    refs = getattr(ctx.lock, "resolved_references", None) or {}
    declared = refs.get("artifacts") if isinstance(refs, Mapping) else None
    if not isinstance(declared, Sequence) or isinstance(declared, str | bytes):
        return None
    manifest = getattr(ctx, "replay_plan", None)
    use_semantic = (
        isinstance(manifest, Mapping)
        and str(manifest.get("tool_semantics") or "") == TOOL_SEMANTICS_MCP
    ) or isinstance(getattr(ctx, "replay_comparator", None), SemanticComparatorConfig)
    comparator = _mcp_comparator(ctx) if use_semantic else None
    source_root = source / TASK_ARTIFACTS_REL
    child_root = ctx.evidence.path(TASK_ARTIFACTS_REL)
    for item in declared:
        if not isinstance(item, Mapping):
            continue
        aid = str(item.get("id") or "").strip()
        rel = str(item.get("path") or "").strip()
        if not aid or not rel:
            continue
        suffix = Path(rel).suffix or ".json"
        name = aid if str(item.get("kind") or "file") == "tree" else f"{aid}{suffix}"
        source_file = source_root / name
        child_file = child_root / name
        if not source_file.is_file():
            continue
        if use_semantic:
            child_bytes = child_file.read_bytes() if child_file.is_file() else None
            diff = semantic_artifact_divergence(
                aid,
                source_file.read_bytes(),
                child_bytes,
                config=comparator,
            )
            if diff is not None:
                return diff
            continue
        if not child_file.is_file() or source_file.read_bytes() != child_file.read_bytes():
            return {
                "ordinal": None,
                "tool_call_id": "",
                "field": "artifact",
                "artifact_id": aid,
                "recorded_exit_code": None,
                "observed_exit_code": None,
            }
    return None
