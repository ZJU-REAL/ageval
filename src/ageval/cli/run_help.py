"""Help copy for ``ageval run`` CLI arguments and options."""

from __future__ import annotations

RUN_HELP: dict[str, str] = {
    "package": (
        "Dataset root path, registry ref "
        "(<dataset_id>@<version> | <dataset_id>@sha256:<digest>), "
        "or pinned Git source ref (github:org/repo@<tag|sha>)."
    ),
    "task": (
        "Member task id (optional, repeatable with --layout harbor). "
        "Omit to run the full suite. A single Harbor task directory rejects --task."
    ),
    "max_concurrent_tasks": (
        "Max concurrent suite work units (integer ≥1). Default 1 or Dataset "
        "defaults.max_concurrent_tasks. Speeds wall time only; does not change "
        "n_attempts or pass/fail. Forced to 1 when a single task runs once."
    ),
    "max_tasks": (
        "Run at most N distinct unfinished tasks in plan order (integer ≥1). "
        "Each task keeps its remaining Always-k slots. CLI/job only; "
        "omitting runs all eligible tasks. Cannot combine with --replace-slot."
    ),
    "n_attempts": (
        "Always-k: independent Attempts per task (integer ≥1, default 1). "
        "CLI/job only — not a task.yaml field, not part of config_fingerprint. "
        "Feeds pass@k / pass^k job metrics."
    ),
    "resume_attempt": (
        "Continue one retained Attempt in place (same attempt_id). Any "
        "sealed status (PASS / FAIL / ERROR) resumes while its activity "
        "header survives; the prior result.json / trajectory.jsonl are "
        "archived to result.sealed-<n>.json / trajectory.sealed-<n>.jsonl "
        "before a fresh seal. Requires a single --task. Lock changes are "
        "allowed and recorded in result.resume.lock_diff. Exit 2 when "
        "the activity log is missing or the environment stays busy."
    ),
    "fork_attempt": (
        "Start a new Attempt from a retained checkpoint of this source attempt. "
        "Requires --checkpoint and --model. Cannot be combined with --resume, "
        "--agent, or --profiles."
    ),
    "checkpoint": "Activity seq of the retained checkpoint to fork. Requires --fork.",
    "resume_suite": (
        "Resume an existing suite_run_id under .ageval/suite-runs/. "
        "Skips PASS, FAIL, and ordinary ERROR units. An unfinished slot, or "
        "an agent_invoke_failed ERROR with its recovery bundle, continues in "
        "place when its identity and lock digest match. Otherwise a new "
        "Attempt is appended. Recomputes pass@k / pass^k. Combine with "
        "--task to top up one task. With --retry-errors, continue fatal invoke "
        "errors and re-run other ERROR slots in this filter. "
        "With --replace-slot, re-run one named finished slot instead."
    ),
    "replace_slot": (
        "With --resume-suite and --task: re-run that finished slot "
        "(PASS / FAIL / ERROR). Writes a new run_id; old row stays on "
        "disk and in previous[]. Metrics use the new current only."
    ),
    "retry_errors": (
        "With --resume-suite: continue agent_invoke_failed in the same "
        "Attempt and re-run every other ERROR slot in this filter as a new "
        "Attempt. PASS and FAIL stay skipped. The old row for a new Attempt "
        "stays in previous[]. Does not require --replace-slot."
    ),
    "attempt_index": (
        "Always-k slot to replace (0-based). Default 0. Only valid with --replace-slot."
    ),
    "set_overrides": (
        "Repeatable override as <JSON Pointer>=<JSON value>, e.g. "
        '`/parameters/active_profile="solver"` or '
        '`/agent_profiles/solver/options/entry="pi"`. Allowlisted only.'
    ),
    "profiles": "Alternate profiles.yaml replacing Dataset-root job bindings.",
    "model": (
        "Override model.id for this run. Requires --agent on normal runs "
        "(omit to keep the package default); with --fork and --checkpoint, "
        "sets the continuation model without --agent. "
        "Not the observational --model on ageval results upload / upload-suite."
    ),
    "allow_prepare": "Allow running the dataset's declared prepare script before the run.",
    "layout": ("Package layout. ageval (default) or harbor (unmodified Harbor task or task-set)."),
    "oracle": "With --layout harbor, run solution/solve.sh instead of the agent. Default off.",
    "probe": (
        "Lock and preflight only: report whether this task could run "
        "here. No box is opened and no Agent is invoked."
    ),
    "keep_workspace": (
        "Keep the box work root after cleanup "
        "(default: delete; debug only — never required for Hub upload). "
        "Docker volumes and env containers are still removed. "
        "Does not retain activity.jsonl or checkpoints/."
    ),
    "keep_recovery_state": (
        "After result.json and trajectory.jsonl exist, keep activity.jsonl "
        "and checkpoints/ (default: delete). Interrupted Attempts always "
        "keep them, and agent_invoke_failed retains them for same-Attempt "
        "resume. Unset falls back to AGEVAL_KEEP_RECOVERY_STATE. "
        "Independent of --keep-workspace."
    ),
    "keep_vendor_raw": (
        "Keep raw invocation files after trajectory seal "
        "(backend_raw, request/events, evaluator_raw). Default: drop. "
        "Independent of --keep-workspace."
    ),
    "json_out": "Write the full result document on stdout. Default when stdout is not a TTY.",
    "result_file": (
        "Also write the result document as JSON to this path. Stdout stays human or --json."
    ),
    "install_dir": (
        "Parent directory for a registry ref. Looks at "
        "<dir>/<dataset_id>/; reuses it if that child already matches, "
        "otherwise fetches into it and runs. Relative paths are from cwd. "
        "Requires dataset_id@version or @sha256:… (not a local path)."
    ),
}
