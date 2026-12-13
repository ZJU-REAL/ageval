"""Sealed evidence documents match the writers, and the generated TS matches the schema."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from ageval.application.phase_timing import TIMING_SCHEMA, timing_from_facts
from ageval.attempt.ctx import AttemptCtx, PhaseFact
from ageval.evaluation.bind import STATUS_ERROR, STATUS_FAIL, STATUS_PASS, AttemptResult
from ageval.evidence.documents import json_schema
from ageval.evidence.schema import SUMMARY_SCHEMA_VERSION
from ageval.evidence.store import AttemptEvidenceStore
from ageval.evidence.trajectory import turn_rows

ROOT = Path(__file__).resolve().parents[2]


def _defs() -> dict[str, Any]:
    return json_schema()["$defs"]


def _check(node: dict[str, Any], value: Any, defs: dict[str, Any]) -> None:
    if "anyOf" in node:
        errors: list[str] = []
        for part in node["anyOf"]:
            try:
                _check(part, value, defs)
            except AssertionError as exc:
                errors.append(str(exc))
            else:
                return
        raise AssertionError(errors)
    if "oneOf" in node:
        matched = 0
        for part in node["oneOf"]:
            try:
                _check(part, value, defs)
            except AssertionError:
                continue
            matched += 1
        assert matched == 1, matched
        return
    if "$ref" in node:
        _check(defs[node["$ref"].rsplit("/", 1)[-1]], value, defs)
        return
    if "const" in node:
        assert value == node["const"]
        return
    if "enum" in node:
        assert value in node["enum"]
        return
    kind = node.get("type")
    if kind == "null":
        assert value is None
        return
    if kind == "string":
        assert isinstance(value, str) and not isinstance(value, bool)
        return
    if kind == "integer":
        assert isinstance(value, int) and not isinstance(value, bool)
        return
    if kind == "number":
        assert isinstance(value, int | float) and not isinstance(value, bool)
        return
    if kind == "boolean":
        assert isinstance(value, bool)
        return
    if kind == "array":
        assert isinstance(value, list)
        for item in value:
            _check(node["items"], item, defs)
        return
    if kind == "object":
        assert isinstance(value, dict)
        props: dict[str, Any] = node.get("properties", {})
        if node.get("additionalProperties") is False:
            assert set(value) <= set(props)
        for key in node.get("required", ()):
            assert key in value
        for key, item in value.items():
            if key in props:
                _check(props[key], item, defs)
        if "minProperties" in node:
            assert len(value) >= node["minProperties"]
        return
    raise AssertionError(node)


def _result() -> AttemptResult:
    return AttemptResult(
        status=STATUS_ERROR,
        score=None,
        metrics={"checks": 0},
        error={"phase": "evaluate", "title": "evaluator_invalid_status", "message": "no verdict"},
        cleanup_warning=None,
        evidence_path=".ageval/runs/att-1",
        kind="local",
        capabilities_used=("filesystem",),
        agent_invocations=1,
        logs=None,
        limit=None,
    )


def test_result_json_keeps_nulls_and_omits_facts() -> None:
    defs = _defs()
    doc = _result().as_dict()
    props = set(defs["AttemptResultDocument"]["properties"])
    required = set(defs["AttemptResultDocument"]["required"])
    assert required <= set(doc) <= props
    assert "fork" not in doc
    assert "facts" not in doc
    assert doc["score"] is None
    assert doc["cleanup_warning"] is None
    assert doc["limit"] is None
    assert doc["logs"] == doc["evidence_path"]
    _check(defs["AttemptResultDocument"], doc, defs)
    assert {STATUS_PASS, STATUS_FAIL, STATUS_ERROR} == set(
        defs["AttemptResultDocument"]["properties"]["status"]["enum"]
    )


def test_summary_and_terminal_follow_omit_none(tmp_path: Path) -> None:
    defs = _defs()

    class _Facts:
        phase_facts: list[PhaseFact]

    holder = _Facts()
    holder.phase_facts = [
        PhaseFact(
            phase="run",
            name="phase_finished",
            detail={
                "phase": "run",
                "duration_ms": 12,
                "started_at": "2026-01-01T00:00:00Z",
                "finished_at": "2026-01-01T00:00:01Z",
            },
        ),
        PhaseFact(phase="run", name="note", detail={}),
    ]
    facts = AttemptCtx.facts_as_list(holder)  # type: ignore[arg-type]
    assert "detail" not in facts[1]
    timing = timing_from_facts(facts)
    assert timing["schema"] == TIMING_SCHEMA
    assert defs["PhaseTimingDocument"]["properties"]["schema"]["const"] == TIMING_SCHEMA
    bare = timing_from_facts(
        [{"name": "phase_finished", "detail": {"phase": "evaluate", "duration_ms": 1}}]
    )
    assert "started_at" not in bare
    assert "finished_at" not in bare

    dataset = tmp_path / "dataset"
    root = dataset / ".ageval" / "runs" / "att-1"
    store = AttemptEvidenceStore(
        root=root,
        attempt_id="att-1",
        run_id="run-1",
        dataset_root=dataset,
    )
    store.write_summary(
        {
            "result": _result().as_dict(),
            "facts": facts,
            "phase_timing": timing,
            "keep_vendor_raw": False,
        }
    )
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    assert summary["schema"] == SUMMARY_SCHEMA_VERSION
    assert "extra" not in summary
    _check({"$ref": "#/$defs/SummaryDocument"}, summary, defs)

    rows = turn_rows(
        prompt="p",
        events=(),
        final_text="done",
        structured=None,
        usage={"prompt_tokens": 3, "completion_tokens": 1},
        ok=True,
        error=None,
        metadata=None,
    )
    terminal = rows[-1]
    assert terminal["type"] == "terminal"
    assert "extra" not in terminal
    assert "elapsed_ms" not in terminal
    assert "profile_id" not in terminal
    assert terminal["usage"]["prompt_tokens"] == 3
    _check({"$ref": "#/$defs/TerminalRow"}, terminal, defs)

    with_clock = turn_rows(
        prompt="p",
        events=(),
        final_text="",
        structured=None,
        usage={"unavailable": "lost_on_timeout", "prompt_tokens": 2},
        ok=False,
        error="acp_idle_timeout",
        metadata={"elapsed_ms": 10, "profile_id": "solver", "stop_reason": "idle"},
    )[-1]
    assert with_clock["elapsed_ms"] == 10.0
    assert with_clock["profile_id"] == "solver"
    _check({"$ref": "#/$defs/TerminalRow"}, with_clock, defs)

    rejected = False
    try:
        _check(
            {"$ref": "#/$defs/TerminalUsage"},
            {"input_tokens": 1},
            defs,
        )
    except AssertionError:
        rejected = True
    assert rejected


def test_summary_seals_canonical_trial_projection(tmp_path: Path) -> None:
    """``write_summary`` seals actors, usage/cache heuristics, checks, and trajectory counts."""
    defs = _defs()
    dataset = tmp_path / "dataset"
    root = dataset / ".ageval" / "runs" / "att-proj"
    store = AttemptEvidenceStore(
        root=root,
        attempt_id="att-proj",
        run_id="run-proj",
        dataset_root=dataset,
    )
    store.write_lock_summary(
        {
            "task_id": "alpha",
            "dataset_id": "test/proj",
            "dataset_version": "0.2.0",
            "environment": "docker",
            "provenance": {
                "upstream": {
                    "name": "example",
                    "url": "https://example.invalid/repo",
                    "ref": "main",
                }
            },
            "profiles": [
                {
                    "id": "solver",
                    "executor": "acp",
                    "model": "claude-sonnet",
                    "extensions": [{"plugin": "acp", "options": {"entry": "pi"}}],
                },
                {
                    "id": "reviewer",
                    "executor": "openai-http",
                    "model": "gpt-4.1-mini",
                },
            ],
        }
    )
    traj_rows = [
        {"type": "turn", "role": "user", "content": "solve", "turn_index": 1},
        {"type": "tool_call", "tool_call_id": "c1", "function_name": "sh", "turn_index": 1},
        {"type": "observation", "tool_call_id": "c1", "content": "ok", "turn_index": 1},
        {"type": "permission_decision", "outcome": "approved", "turn_index": 1},
        {"type": "turn", "role": "assistant", "content": "done", "turn_index": 1},
        {
            "type": "terminal",
            "ok": True,
            "turn_index": 1,
            "elapsed_ms": 1500.0,
            "profile_id": "solver",
            # Disjoint (Anthropic-style): cached_tokens > prompt_tokens
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 40,
                "cached_tokens": 300,
                "cost_usd": 0.01,
            },
            "extra": {"cached_write_tokens": 100},
            "metadata": {
                "profile_id": "solver",
                "executor_kind": "acp",
                "acp_entry_id": "pi",
                "model": "claude-sonnet",
                "actual_reasoning_effort": "high",
            },
        },
        {"type": "turn", "role": "assistant", "content": "looks good", "turn_index": 2},
        {
            "type": "terminal",
            "ok": True,
            "turn_index": 2,
            "elapsed_ms": 500.0,
            "profile_id": "reviewer",
            # Inclusion (OpenAI-style): cached_tokens <= prompt_tokens
            "usage": {
                "prompt_tokens": 200,
                "completion_tokens": 20,
                "cached_tokens": 100,
                "cost_usd": 0.005,
            },
            "metadata": {
                "profile_id": "reviewer",
                "executor_kind": "openai-http",
                "model": "gpt-4.1-mini",
            },
        },
    ]
    (root / "trajectory.jsonl").write_text(
        "\n".join(json.dumps(r) for r in traj_rows) + "\n", encoding="utf-8"
    )
    store.write_evaluation(
        "checks",
        {
            "schema": "ageval.evaluation.checks/1",
            "checks": [
                {"id": "c1", "status": "PASS"},
                {"id": "c2", "status": "FAIL"},
                {"id": "c3", "status": "ERROR"},
                {"id": "c4", "status": "SKIP"},
            ],
        },
    )
    timing = {
        "schema": TIMING_SCHEMA,
        "phases": [{"id": "run", "label": "Agent Execution", "duration_ms": 2000.0}],
        "total_ms": 2000.0,
        "started_at": "2026-08-20T10:00:00Z",
        "finished_at": "2026-08-20T10:00:02Z",
    }
    store.write_summary(
        {
            "result": _result().as_dict(),
            "facts": [],
            "phase_timing": timing,
            "keep_vendor_raw": False,
        }
    )

    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    _check({"$ref": "#/$defs/SummaryDocument"}, summary, defs)

    proj = summary["projection"]
    assert proj["schema"] == "ageval.trial.projection/1"
    assert proj["environment"] == "docker"
    assert proj["framework"] == "acp"
    assert proj["dataset_ref"] == "test/proj@0.2.0"
    assert proj["upstream_url"] == "https://example.invalid/repo"
    assert proj["duration"] == "2.0s"
    assert proj["started"] == "2026-08-20T10:00:00Z"

    assert proj["check_counts"] == {"total": 4, "passed": 1, "failed": 1, "error": 1, "other": 1}
    assert proj["trajectory_counts"] == {
        "total": 8,
        "turns": 3,
        "tool_calls": 1,
        "observations": 1,
        "terminals": 2,
        "permission_decisions": 1,
    }

    by_pid = {a["profile_id"]: a for a in proj["actors"]}
    assert by_pid["solver"]["agent"] == "pi"
    assert by_pid["solver"]["reasoning_effort"] == "high"
    assert by_pid["solver"]["usage"]["cache_relation"] == "disjoint"
    assert by_pid["solver"]["usage"]["display_input_tokens"] == 500
    assert by_pid["solver"]["usage"]["cache_hit_rate"] == 300 / 500
    assert by_pid["reviewer"]["usage"]["cache_relation"] == "inclusion"
    assert by_pid["reviewer"]["usage"]["cache_hit_rate"] == 100 / 200

    agg = proj["usage"]
    assert agg["input_tokens"] == 300
    assert agg["display_input_tokens"] == 700
    assert agg["output_tokens"] == 60
    assert agg["cached_read_tokens"] == 400
    assert agg["cache_relation"] is None  # mixed inclusion + disjoint across actors
    assert agg["cache_hit_rate"] == 400 / 700
    assert abs(agg["cost_amount"] - 0.015) < 1e-9
    assert agg["cost_currency"] == "USD"

    token_timing = proj["token_timing"]
    assert token_timing["schema"] == "ageval.token_timing/1"
    segs = {s["id"]: s["tokens"] for s in token_timing["segments"]}
    assert segs == {"cached_input": 400, "uncached_input": 300, "output": 60}
    assert token_timing["total_tokens"] == 760


def test_generated_typescript_matches_schema() -> None:
    proc = subprocess.run(
        [sys.executable, "scripts/gen_evidence_ts.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    text = (ROOT / "apps/shared/lib/evidence.gen.ts").read_text(encoding="utf-8")
    assert "export type TerminalUsage" in text
    assert "Do not edit." in text


def test_extended_mcp_replay_provenance_validates_against_schema() -> None:
    doc = {
        "agent_invocations": 0,
        "capabilities_used": ["exec"],
        "cleanup_warning": None,
        "error": {"phase": "replay", "title": "not_evaluated", "message": "not evaluated"},
        "evidence_path": "runs/att_child",
        "gold_materialized_at": "evaluate",
        "kind": "local",
        "limit": None,
        "logs": "runs/att_child",
        "metrics": {},
        "score": None,
        "status": "ERROR",
        "replay": {
            "format": "ageval.replay/1",
            "parent_attempt_id": "att_src",
            "source_locked_config_digest": "sha256:src",
            "child_locked_config_digest": "sha256:child",
            "tool_semantics": "mcp",
            "tool_semantics_version": "mcp.tools_call/1",
            "status": "diverged",
            "comparator": "mcp_semantic_json",
            "comparator_options": {"ignore_fields": ["trace_id"]},
            "actions_executed": 2,
            "actions_planned": 5,
            "evaluated": False,
            "reproduced_failure": False,
            "source_mcp_servers": {"retail": "1.0.0"},
            "target_mcp_servers": {"retail": "2.0.0"},
            "applied_overrides": {"mcp_overrides": {"retail": {"version": "2.0.0"}}},
            "state_diff_summary": "expected 'delivered', got 'cancelled'",
            "first_divergence": {
                "ordinal": 2,
                "tool_call_id": "mcp_2",
                "field": "semantic_output",
                "recorded_exit_code": None,
                "observed_exit_code": None,
                "server": "retail",
                "tool_name": "request_exchange",
                "path": "$.exchange.to_item_ids[0]",
                "diff_summary": "expected 'item_headphones_black', got 'item_WRONG'",
            },
        },
    }
    defs = _defs()
    _check(defs["AttemptResultDocument"], doc, defs)
