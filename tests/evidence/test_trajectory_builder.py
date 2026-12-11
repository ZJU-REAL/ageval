"""Unit tests for the shared trajectory event builder & all plugin mappers."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from ageval.evidence.schema import EVENT_SCHEMA_VERSION
from ageval.evidence.trajectory import turn_rows
from ageval.evidence.trajectory_events import (
    EventTiming,
    TrajectoryEventBuilder,
    clip_payload,
    clip_text,
    coerce_elapsed_ms,
    coerce_iso,
    delta_epoch_ms,
    epoch_to_iso,
    extract_timing,
    infer_tool_kind,
    iso_delta_ms,
    normalize_usage,
    parse_tool_args,
    sum_usage,
)
from ageval.evidence.trajectory_events import __file__ as TRAJ_EVENTS_FILE

ROOT = Path(__file__).resolve().parents[2]
for _rel in (
    "plugins/acp-oneshot/src",
    "plugins/dsh/src",
    "plugins/miniswe/src",
    "plugins/nooa/src",
    "plugins/openhands/src",
    "plugins/terminus-2/src",
):
    _path = str(ROOT / _rel)
    if _path not in sys.path:
        sys.path.insert(0, _path)


def test_timing_and_normalization_primitives() -> None:
    assert coerce_iso("2026-08-14T12:00:00.500000+00:00") == "2026-08-14T12:00:00.5Z"
    assert coerce_iso("not-a-date") is None
    assert epoch_to_iso(1_700_000_000) == "2023-11-14T22:13:20Z"
    assert epoch_to_iso(1_700_000_000_250) == "2023-11-14T22:13:20.25Z"
    assert epoch_to_iso(True) is None
    assert coerce_elapsed_ms(12.5) == 12.5
    assert coerce_elapsed_ms(True) is None
    assert coerce_elapsed_ms(-1) is None
    assert coerce_elapsed_ms(float("nan")) is None
    assert iso_delta_ms("2026-08-14T12:00:00Z", "2026-08-14T12:00:01.25Z") == 1250.0
    assert iso_delta_ms("2026-08-14T12:00:02Z", "2026-08-14T12:00:01Z") == 0.0
    assert delta_epoch_ms(1000.0, 1450.5) == 450.5
    assert delta_epoch_ms(1000.0, 900.0) is None

    timing = extract_timing(
        {"durationMs": 420, "startedAt": "2026-08-14T12:00:00Z"},
        {"at": "2026-08-14T12:00:00.42Z"},
    )
    assert timing == EventTiming(
        at="2026-08-14T12:00:00.42Z",
        started_at="2026-08-14T12:00:00Z",
        ended_at=None,
        elapsed_ms=420.0,
    )


def test_usage_args_tool_kind_and_clipping() -> None:
    assert normalize_usage({"inputTokens": 10, "outputTokens": 5, "cacheReadTokens": 3}) == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "cache_read_tokens": 3,
    }
    assert sum_usage(
        [
            {"input_tokens": 10, "output_tokens": 2, "reasoning_tokens": 4},
            {"prompt_tokens": 5, "completion_tokens": 3, "cached_tokens": 1},
        ]
    ) == {
        "input_tokens": 15,
        "output_tokens": 5,
        "cache_read_tokens": 1,
        "reasoning_tokens": 4,
        "total_tokens": 20,
    }
    assert sum_usage([{}]) is None
    assert parse_tool_args('{"command": "ls"}') == {"command": "ls"}
    assert parse_tool_args("raw text", fallback_key="raw") == {"raw": "raw text"}
    assert parse_tool_args("raw text") == {}
    assert infer_tool_kind("execute_python") == "execute"
    assert infer_tool_kind("read_file") == "read"
    assert infer_tool_kind("str_replace_edit") == "edit"
    assert infer_tool_kind("custom_lookup") == "other"
    assert clip_text("abcdef", limit=4) == "abcd"
    assert clip_text("abcdef", limit=4, tail=True) == "cdef"
    clipped = clip_payload({"big": "x" * 200}, limit=50)
    assert clipped["clipped"] is True
    assert len(str(clipped["preview"])) == 50


def test_builder_tracks_seq_and_tool_spans() -> None:
    builder = TrajectoryEventBuilder(source="demo", session_id="s1", track_spans=True)
    builder.thought("plan")
    start = builder.tool_call(
        "c1",
        function_name="bash",
        title="bash",
        tool_kind="execute",
        args={"command": "echo hi"},
        timing=EventTiming(at="2026-08-14T12:00:00Z"),
    )
    obs = builder.observation(
        "c1",
        function_name="bash",
        title="bash",
        content="hi\n",
        status="completed",
        timing=EventTiming(at="2026-08-14T12:00:01.5Z"),
    )
    builder.assistant("done")
    assert [e["seq"] for e in builder.events] == [1, 2, 3, 4]
    assert all(e["schema"] == EVENT_SCHEMA_VERSION for e in builder.events)
    assert start["started_at"] == "2026-08-14T12:00:00Z"
    assert obs["started_at"] == "2026-08-14T12:00:00Z"
    assert obs["ended_at"] == "2026-08-14T12:00:01.5Z"
    assert obs["elapsed_ms"] == 1500.0

    rows = turn_rows(
        prompt="say hi",
        events=builder.events,
        final_text="done",
        structured=None,
        usage=None,
        ok=True,
        error=None,
    )
    tool_row = next(r for r in rows if r["type"] == "tool_call")
    assert tool_row["elapsed_ms"] == 1500.0


def test_dsh_mapper_events_usage_and_finish_reason() -> None:
    from dsh_plugin.trajectory import (
        extract_finish_reason,
        extract_usage,
        to_ageval_trajectory_events,
    )

    native = [
        {"type": "step/start", "time": 1_700_000_000_000},
        {
            "type": "assistant/message",
            "time": 1_700_000_001_200,
            "data": {
                "usage": {"inputTokens": 100, "outputTokens": 25, "reasoningTokens": 10},
                "message": {
                    "content": [
                        {"type": "reasoning", "text": "check dir"},
                        {"type": "text", "text": "Listing files."},
                    ]
                },
            },
        },
        {
            "type": "tool/call",
            "time": 1_700_000_001_300,
            "data": {"callId": "tc1", "name": "bash", "arguments": '{"command": "ls"}'},
        },
        {
            "type": "tool/result",
            "time": 1_700_000_001_800,
            "data": {
                "message": {
                    "source": {"callId": "tc1"},
                    "content": [
                        {"toolCallId": "tc1", "content": [{"type": "text", "text": "a.txt"}]}
                    ],
                }
            },
        },
        {"type": "turn/end", "data": {"reason": {"kind": "completed"}}},
    ]
    mapped = to_ageval_trajectory_events(native, session_id="dsh-1")
    assert [e["kind"] for e in mapped] == ["text", "text", "tool", "tool"]
    assert mapped[1]["elapsed_ms"] == 1200.0
    assert mapped[2]["args"] == {"command": "ls"}
    assert mapped[2]["tool_kind"] == "execute"
    assert mapped[3]["content"] == "a.txt"
    assert mapped[3]["elapsed_ms"] == 500.0
    assert extract_usage(native) == {
        "input_tokens": 100,
        "output_tokens": 25,
        "reasoning_tokens": 10,
        "total_tokens": 125,
    }
    assert extract_finish_reason(native) == "completed"


def test_nooa_mapper_events_and_span_derivation() -> None:
    from nooa_plugin.trajectory import to_ageval_trajectory_events

    native = [
        {"event_type": "LLMCallStart", "timestamp": "2026-08-14T12:00:00Z"},
        {"event_type": "LLMCallEnd", "timestamp": "2026-08-14T12:00:01Z"},
        {"event_type": "Reasoning", "content": "need python"},
        {
            "event_type": "ToolCallEvent",
            "id": "py1",
            "tool_call_id": "py1",
            "name": "execute_python",
            "arguments": {"code": "print(1)"},
            "timestamp": "2026-08-14T12:00:01Z",
        },
        {
            "event_type": "PythonOutput",
            "tool_call_id": "py1",
            "execution_status": "complete",
            "stdout": "1\n",
            "timestamp": "2026-08-14T12:00:01.75Z",
        },
        {"event_type": "Message", "content": "Answer is 1."},
    ]
    mapped = to_ageval_trajectory_events(native, session_id="nooa-1")
    assert [e["kind"] for e in mapped] == ["text", "tool", "tool", "text"]
    assert mapped[0]["channel"] == "thought"
    assert mapped[0]["elapsed_ms"] == 1000.0
    assert mapped[1]["phase"] == "start"
    assert mapped[2]["phase"] == "update"
    assert mapped[2]["elapsed_ms"] == 750.0
    assert mapped[3]["channel"] == "assistant"
    assert mapped[3]["text"] == "Answer is 1."


def test_acp_oneshot_mapper_emits_tool_phases_and_adopts_schema() -> None:
    from acp_oneshot_plugin.trajectory import to_ageval_trajectory_events

    mapped = to_ageval_trajectory_events(
        [
            {"schema": EVENT_SCHEMA_VERSION, "source": "acp", "kind": "text", "text": "kept"},
            {
                "session_id": "s1",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "c1",
                    "title": "bash",
                    "status": "pending",
                },
            },
            {
                "session_id": "s1",
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "c1",
                    "status": "completed",
                },
            },
        ]
    )
    assert [e["seq"] for e in mapped] == [1, 2, 3]
    assert all(e["source"] == "acp-oneshot" for e in mapped)
    assert mapped[1]["phase"] == "start"
    assert mapped[2]["phase"] == "update"


def test_bare_container_import_without_ageval_installed(tmp_path: Path) -> None:
    """Uploaded BOX_SRC layout lets dsh & nooa trajectory mappers run without ageval Core."""
    box_src = tmp_path / "box_src"
    shutil.copytree(ROOT / "plugins" / "dsh" / "src" / "dsh_plugin", box_src / "dsh_plugin")
    shutil.copytree(ROOT / "plugins" / "nooa" / "src" / "nooa_plugin", box_src / "nooa_plugin")
    target = box_src / "ageval" / "evidence" / "trajectory_events.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(TRAJ_EVENTS_FILE), target)

    script = "\n".join(
        [
            "import json, sys",
            f"sys.path.insert(0, {str(box_src)!r})",
            "try:",
            "    import ageval.config",
            "    raise AssertionError('ageval Core unexpectedly importable')",
            "except ModuleNotFoundError:",
            "    pass",
            "from dsh_plugin.trajectory import to_ageval_trajectory_events as dsh_map",
            "from nooa_plugin.trajectory import to_ageval_trajectory_events as nooa_map",
            "dsh_out = dsh_map([{'type': 'tool/call', 'data': {'callId': 'c1', 'name': 'bash'}}])",
            "nooa_out = nooa_map([{'event_type': 'Message', 'content': 'ok'}])",
            "print(json.dumps({'dsh': dsh_out, 'nooa': nooa_out}))",
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = json.loads(proc.stdout)
    assert data["dsh"][0]["schema"] == EVENT_SCHEMA_VERSION
    assert data["dsh"][0]["source"] == "dsh"
    assert data["nooa"][0]["schema"] == EVENT_SCHEMA_VERSION
    assert data["nooa"][0]["source"] == "nooa"
