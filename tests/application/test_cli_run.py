"""Pure-Python unit tests for ``ageval.application.cli_run``."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from ageval.application.cli_run import (
    RunDeps,
    RunHooks,
    RunRequest,
    build_fork_request,
    execute_run,
    prepare_run_plan,
    resolve_agent_binding,
    resolve_keep_recovery_state,
    suite_final_status,
)
from ageval.application.fork import ForkRequest
from ageval.application.suite.planner import SuitePlan, validate_task_budget
from ageval.config.errors import ConfigError
from ageval.control.store import ControlStore


@dataclass
class _FakeAttemptResult:
    payload: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return dict(self.payload)


class _FakeSuiteRunner:
    def __init__(
        self,
        *,
        dataset_root: Path,
        plan_task_ids: list[str] | None = None,
        suite_summary: dict[str, object] | None = None,
        probe_task: str = "alpha",
    ) -> None:
        self.dataset_root = dataset_root
        self.plan_task_ids = plan_task_ids
        self.suite_summary = suite_summary or {
            "schema": "ageval.suite.summary/1",
            "exit_code": 0,
            "summary_path": str(dataset_root / "summary.json"),
        }
        self.probe_task = probe_task
        self.plan_calls: list[dict[str, object]] = []
        self.execute_calls: list[dict[str, object]] = []
        self.probe_task_calls: list[tuple[str, str, list[str]]] = []

    def validate_task_budget(self, max_tasks: int | None, *, replace_slot: bool = False) -> None:
        validate_task_budget(max_tasks, replace_slot=replace_slot)

    def task_for_probe(self, package: str, layout: str, task_ids: list[str]) -> str:
        self.probe_task_calls.append((package, layout, list(task_ids)))
        return task_ids[0] if task_ids else self.probe_task

    def plan_suite_run(
        self,
        dataset_ref: str | Path,
        *,
        task_id: str | None = None,
        task_ids: list[str] | None = None,
        max_concurrent_tasks: int | None = None,
        max_tasks: int | None = None,
        n_attempts: int = 1,
        suite_run_id: str | None = None,
        layout: str = "ageval",
    ) -> SuitePlan:
        self.plan_calls.append(
            {
                "dataset_ref": dataset_ref,
                "task_id": task_id,
                "task_ids": list(task_ids or []),
                "max_concurrent_tasks": max_concurrent_tasks,
                "max_tasks": max_tasks,
                "n_attempts": n_attempts,
                "suite_run_id": suite_run_id,
                "layout": layout,
            }
        )
        resolved_tasks = (
            list(self.plan_task_ids)
            if self.plan_task_ids is not None
            else (list(task_ids) if task_ids else ["alpha", "beta"])
        )
        return SuitePlan(
            dataset_id="org/demo",
            dataset_version="1.0.0",
            dataset_root=self.dataset_root,
            task_ids=resolved_tasks,
            max_concurrent_tasks=max_concurrent_tasks or 1,
            n_attempts=n_attempts,
            suite_run_id=suite_run_id or "deadbeef",
            layout=layout,
            max_tasks=max_tasks,
        )

    async def execute_suite_run(
        self,
        plan: SuitePlan,
        *,
        overrides: Mapping[str, object] | None = None,
        profiles_path: Path | None = None,
        resume: bool = False,
        replace_slots: set[tuple[str, int]] | None = None,
        retry_errors: bool = False,
        on_progress: Callable[..., None] | None = None,
        keep_workspace: bool = False,
        keep_recovery_state: bool = False,
        keep_vendor_raw: bool = False,
        allow_prepare: bool = False,
    ) -> Mapping[str, object]:
        self.execute_calls.append(
            {
                "plan": plan,
                "overrides": dict(overrides) if overrides else None,
                "profiles_path": profiles_path,
                "resume": resume,
                "replace_slots": replace_slots,
                "retry_errors": retry_errors,
                "has_on_progress": on_progress is not None,
                "keep_workspace": keep_workspace,
                "keep_recovery_state": keep_recovery_state,
                "keep_vendor_raw": keep_vendor_raw,
                "allow_prepare": allow_prepare,
            }
        )
        if on_progress is not None:
            on_progress({"event": "started"})
        return dict(self.suite_summary)


def _make_deps(
    tmp_path: Path,
    *,
    suite_runner: _FakeSuiteRunner | None = None,
    attempt_code: int = 0,
    attempt_payload: dict[str, object] | None = None,
    probe_answer: dict[str, object] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[RunDeps, dict[str, list[dict[str, object]]]]:
    calls: dict[str, list[dict[str, object]]] = {
        "attempt": [],
        "probe": [],
        "checkout": [],
        "agent": [],
    }
    runner = suite_runner or _FakeSuiteRunner(dataset_root=tmp_path / "dataset")

    async def fake_run_attempt(package: str, task_id: str, **kwargs: Any) -> tuple[int, Any]:
        calls["attempt"].append({"package": package, "task_id": task_id, **kwargs})
        if kwargs.get("on_phase") is not None:
            kwargs["on_phase"]("run")
        return attempt_code, _FakeAttemptResult(
            attempt_payload or {"status": "PASS", "task_id": task_id}
        )

    async def fake_probe_attempt(package: str, task_id: str, **kwargs: Any) -> Mapping[str, object]:
        calls["probe"].append({"package": package, "task_id": task_id, **kwargs})
        return dict(probe_answer if probe_answer is not None else {"ready": True, "started": False})

    def fake_checkout(ref: str, *, dest: Path) -> Path:
        calls["checkout"].append({"ref": ref, "dest": dest})
        return dest / "checked-out"

    def fake_resolve_agent(specs: list[str], *, model: str | None = None) -> Path:
        calls["agent"].append({"specs": specs, "model": model})
        return tmp_path / "projected-profiles.yaml"

    deps = RunDeps(
        run_attempt=fake_run_attempt,
        probe_attempt=fake_probe_attempt,
        dataset_checkout=fake_checkout,
        resolve_agent_specs=fake_resolve_agent,
        suite_runner=runner,
        control_db_path=tmp_path / "control.db",
        env=env if env is not None else {},
    )
    return deps, calls


def test_build_fork_request_validation() -> None:
    assert build_fork_request(RunRequest(package="pkg")) is None

    with pytest.raises(ConfigError) as missing_model:
        build_fork_request(RunRequest(package="pkg", fork_attempt="a1", checkpoint=3))
    assert missing_model.value.error_code == "invalid_override"

    with pytest.raises(ConfigError) as with_resume:
        build_fork_request(
            RunRequest(
                package="pkg",
                fork_attempt="a1",
                checkpoint=3,
                model="gpt-5",
                resume_attempt="a2",
            )
        )
    assert with_resume.value.error_code == "fork_resume_exclusive"

    with pytest.raises(ConfigError) as with_agent:
        build_fork_request(
            RunRequest(
                package="pkg",
                fork_attempt="a1",
                checkpoint=3,
                model="gpt-5",
                agent=("pi",),
            )
        )
    assert with_agent.value.error_code == "fork_harness_fixed"

    req = build_fork_request(
        RunRequest(package="pkg", fork_attempt="  a1 ", checkpoint=5, model=" claude ")
    )
    assert req == ForkRequest(source_attempt_id="a1", checkpoint_seq=5, model="claude")


def test_resolve_agent_binding_rules(tmp_path: Path) -> None:
    projected = tmp_path / "p.yaml"
    seen: list[tuple[list[str], str | None]] = []

    def resolver(specs: list[str], *, model: str | None = None) -> Path:
        seen.append((specs, model))
        return projected

    assert resolve_agent_binding((), projected, None, resolve_agent_specs=resolver) == projected

    with pytest.raises(ConfigError, match="non-empty"):
        resolve_agent_binding(("pi",), None, "   ", resolve_agent_specs=resolver)

    with pytest.raises(ConfigError, match="requires --agent"):
        resolve_agent_binding((), None, "gpt-5", resolve_agent_specs=resolver)

    with pytest.raises(ConfigError, match="mutually exclusive"):
        resolve_agent_binding(("pi",), projected, None, resolve_agent_specs=resolver)

    out = resolve_agent_binding(("pi",), None, " gpt-5 ", resolve_agent_specs=resolver)
    assert out == projected
    assert seen == [(["pi"], "gpt-5")]


def test_resolve_keep_recovery_state_precedence() -> None:
    assert resolve_keep_recovery_state(True, env={"AGEVAL_KEEP_RECOVERY_STATE": "0"}) is True
    assert resolve_keep_recovery_state(False, env={"AGEVAL_KEEP_RECOVERY_STATE": "1"}) is False
    assert resolve_keep_recovery_state(None, env={}) is False
    assert resolve_keep_recovery_state(None, env={"AGEVAL_KEEP_RECOVERY_STATE": "yes"}) is True
    with pytest.raises(ConfigError) as exc:
        resolve_keep_recovery_state(None, env={"AGEVAL_KEEP_RECOVERY_STATE": "invalid"})
    assert exc.value.location == "AGEVAL_KEEP_RECOVERY_STATE"


def test_prepare_run_plan_harbor_oracle_and_resume_guards(tmp_path: Path) -> None:
    deps, _ = _make_deps(tmp_path)

    with pytest.raises(ConfigError, match="--oracle is only valid"):
        prepare_run_plan(
            RunRequest(package="pkg", tasks=("alpha",), oracle=True, layout="ageval"),
            deps,
            package="pkg",
            task_values=("alpha",),
            profiles=None,
            fork_request=None,
        )

    harbor_plan = prepare_run_plan(
        RunRequest(
            package="pkg",
            tasks=("alpha",),
            oracle=True,
            layout="harbor",
            set_overrides=("/parameters/seed=7",),
        ),
        deps,
        package="pkg",
        task_values=("alpha",),
        profiles=None,
        fork_request=None,
    )
    assert harbor_plan.overrides == {"/parameters/seed": 7, "/parameters/harbor_oracle": True}
    assert harbor_plan.is_single_attempt is True

    with pytest.raises(ConfigError, match="cannot be combined"):
        prepare_run_plan(
            RunRequest(package="pkg", tasks=("alpha",), resume_attempt="r1", resume_suite="s1"),
            deps,
            package="pkg",
            task_values=("alpha",),
            profiles=None,
            fork_request=None,
        )

    with pytest.raises(ConfigError) as replace_no_resume:
        prepare_run_plan(
            RunRequest(package="pkg", tasks=("alpha",), replace_slot=True),
            deps,
            package="pkg",
            task_values=("alpha",),
            profiles=None,
            fork_request=None,
        )
    assert replace_no_resume.value.error_code == "suite_replace_requires_resume"

    with pytest.raises(ConfigError) as retry_no_resume:
        prepare_run_plan(
            RunRequest(package="pkg", tasks=("alpha",), retry_errors=True),
            deps,
            package="pkg",
            task_values=("alpha",),
            profiles=None,
            fork_request=None,
        )
    assert retry_no_resume.value.error_code == "suite_retry_errors_requires_resume"

    with pytest.raises(ConfigError, match="--attempt-index is only valid"):
        prepare_run_plan(
            RunRequest(package="pkg", tasks=("alpha",), attempt_index=0),
            deps,
            package="pkg",
            task_values=("alpha",),
            profiles=None,
            fork_request=None,
        )


def test_suite_final_status_mapping() -> None:
    assert suite_final_status({"exit_code": 0}) == ("completed", 0)
    assert suite_final_status({"exit_code": 1}) == ("failed", 1)
    assert suite_final_status({"exit_code": 130, "cancelled": True}) == ("cancelled", 130)
    assert suite_final_status({}) == ("failed", 2)


def test_execute_run_probe_and_checkout(tmp_path: Path) -> None:
    deps, calls = _make_deps(tmp_path, probe_answer={"ready": True, "started": False})
    outcome = asyncio.run(
        execute_run(
            RunRequest(
                package="org/demo@1.0.0",
                tasks=("alpha",),
                probe=True,
                install_dir=tmp_path / "out",
                set_overrides=("/parameters/seed=3",),
            ),
            deps,
        )
    )
    assert outcome.kind == "probe"
    assert outcome.exit_code == 0
    assert calls["checkout"] == [{"ref": "org/demo@1.0.0", "dest": tmp_path / "out"}]
    assert len(calls["probe"]) == 1
    assert calls["probe"][0]["overrides"] == {"/parameters/seed": 3}
    assert calls["attempt"] == []

    unready_deps, _ = _make_deps(tmp_path, probe_answer={"ready": False, "started": False})
    unready = asyncio.run(
        execute_run(RunRequest(package="pkg", tasks=("alpha",), probe=True), unready_deps)
    )
    assert unready.exit_code == 2

    with pytest.raises(ConfigError) as fork_probe:
        asyncio.run(
            execute_run(
                RunRequest(
                    package="pkg",
                    tasks=("alpha",),
                    fork_attempt="a1",
                    checkpoint=2,
                    model="gpt-5",
                    probe=True,
                ),
                deps,
            )
        )
    assert fork_probe.value.error_code == "fork_requires_one_task"


def test_execute_run_single_attempt_and_hooks(tmp_path: Path) -> None:
    deps, calls = _make_deps(tmp_path, attempt_code=1, attempt_payload={"status": "FAIL"})
    phases: list[str] = []

    @contextmanager
    def open_attempt(
        task_id: str,
    ) -> Iterator[tuple[Callable[..., None] | None, Callable[..., None] | None]]:
        phases.append(f"open:{task_id}")
        yield phases.append, None

    outcome = asyncio.run(
        execute_run(
            RunRequest(
                package="pkg",
                tasks=("alpha",),
                agent=("pi",),
                model="gpt-5",
                keep_workspace=True,
            ),
            deps,
            hooks=RunHooks(open_attempt_progress=open_attempt),
        )
    )
    assert outcome.kind == "attempt"
    assert outcome.exit_code == 1
    assert outcome.task_id == "alpha"
    assert outcome.summary == {"status": "FAIL"}
    assert phases == ["open:alpha", "run"]
    assert len(calls["attempt"]) == 1
    assert calls["attempt"][0]["profiles_path"] == tmp_path / "projected-profiles.yaml"
    assert calls["attempt"][0]["keep_workspace"] is True


def test_execute_run_suite_registers_control_store(tmp_path: Path) -> None:
    runner = _FakeSuiteRunner(
        dataset_root=tmp_path / "ds",
        plan_task_ids=["alpha", "beta"],
        suite_summary={
            "schema": "ageval.suite.summary/1",
            "exit_code": 1,
            "summary_path": str(tmp_path / "ds" / "summary.json"),
            "cancelled": False,
        },
    )
    deps, _ = _make_deps(tmp_path, suite_runner=runner)
    events: list[object] = []

    @contextmanager
    def open_suite(plan: SuitePlan) -> Iterator[Callable[..., None] | None]:
        events.append(f"suite:{plan.suite_run_id}")
        yield events.append

    outcome = asyncio.run(
        execute_run(
            RunRequest(
                package="pkg",
                resume_suite="abc12345",
                tasks=("alpha",),
                replace_slot=True,
                attempt_index=1,
            ),
            deps,
            hooks=RunHooks(open_suite_progress=open_suite),
        )
    )
    assert outcome.kind == "suite"
    assert outcome.exit_code == 1
    assert events == ["suite:abc12345", {"event": "started"}]
    assert runner.execute_calls[0]["replace_slots"] == {("alpha", 1)}
    assert runner.execute_calls[0]["resume"] is True

    record = ControlStore(tmp_path / "control.db").get("abc12345")
    assert record is not None
    assert record["status"] == "failed"
    assert record["version"] == 2
    assert record["payload"]["exit_code"] == 1
