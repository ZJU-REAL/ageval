---
name: ageval-cli
description: >
  Operate ageval CLI (lock/run/prepare/replay/checkpoints/plugin/view/publish/release/executors/campaign/evidence/status/cancel/preempt/jobs/results/registry/agent/cache):
  flags, --set pointers, exit codes, --probe, offline agent path (AGEVAL_OFFLINE_AGENT),
  ACP entry readiness, plugin install, suite compose/upload, MCP replay, checkpoint fork.
  Use when running ageval lock/run/replay, PASS/FAIL/ERROR, trajectory export, Hub upload.
  Do not invent flags.
---

# ageval CLI

```bash
uv sync --frozen --all-packages
uv run ageval --help
```

Public commands: `ageval lock` `ageval run` `ageval prepare` `ageval replay` `ageval checkpoints` `ageval campaign` `ageval tasks` `ageval jobs` `ageval view` `ageval plugin` `ageval evidence` `ageval status` `ageval cancel` `ageval preempt` `ageval executors` `ageval publish` `ageval release` `ageval login` `ageval agent` `ageval registry` `ageval cache` `ageval results`. No `submit` command. Path arguments are **dataset** roots (or registry refs / pinned Git refs `github:org/repo@<tag|sha>` where supported). `ageval view` also accepts a directory of dataset roots.

```bash
uv run ageval lock examples/datasets/minimal-demo --task terminal-jsonl-agg
uv run ageval lock examples/datasets/minimal-demo --task tau2-mcp-min
uv run ageval run  examples/datasets/minimal-demo --task terminal-jsonl-agg
uv run ageval run  examples/datasets/minimal-demo --task terminal-jsonl-agg --profiles examples/datasets/minimal-demo/profiles.yaml
uv run ageval run  examples/datasets/harbor-hello --layout harbor --oracle
uv run ageval run  official/demo@0.1.0 --dir tmp
uv run ageval view official/demo@0.1.0
uv run ageval run  examples/datasets/minimal-demo --task terminal-jsonl-agg --probe   # lock + preflight, no Agent
uv run ageval executors -v
uv run ageval plugin install plugins/nooa
```

`--profiles` replaces the dataset's default `profiles.yaml`. `--agent` and `--profiles` are mutually exclusive. `--agent pi` (and other shipped short ids) needs no `agent install`. On `lock`, `campaign`, and normal `run`, `--model` requires `--agent` and overrides this run's `model.id` (not `ageval results upload-suite --model`). With `ageval run --fork <attempt_id> --checkpoint <seq> --model <id>`, `--model` is required and cannot be combined with `--agent` or `--profiles`. `ageval results analyze` is separate: default analyzer `stats`; `hack` and `review` take `--agent` plus `--model` for an `openai-http` or `anthropic-http` package. Analysis does not change PASS or `evaluation/checks.json`. `--set` allowlist: `/parameters/seed`, `/parameters/active_profile`, `/parameters/harbor_oracle`, `/agent_profiles/<role>/{model,model/id,model/api,model/timeout,model/watchdog,model/reasoning/effort,executor,api_key,base_url,options/<key>}`. `model` is a nested object. Not `limits.*`.

TTY prints a short recap (no digest / sha256). A pipe keeps JSON. `ageval run --json` forces the run document; `--result-file <path>` also writes the JSON result to a file.

Exit: 0 PASS / probe ready; 1 FAIL / probe not ready; 2 ERROR.

Single Attempt evidence: `<dataset>/.ageval/runs/<id>/` (`lock.json`, `result.json`, `trajectory.jsonl`; optional `evaluation/observation.jsonl` for evaluate-phase SDK invoke; optional `evaluation/checks.json` for evaluator `checks`).

`--probe` missing `E2B_API_KEY` or ssh locator → ready false, started false.

Offline: `AGEVAL_OFFLINE_AGENT=1` must not PASS agent tasks.

Hub Leaderboard needs suite upload (`ageval results upload-suite`), not a lone `results upload`. `ageval jobs compose-suite <dataset>` composes a local suite-run from existing sealed Attempts without re-running agents.

`ageval prepare <package> [--allow-prepare]` fetches declarative dataset `assets` and (only with `--allow-prepare`) runs the dataset's declared `prepare` script.

`ageval replay <dataset> --run <attempt_id> [--evaluate] [--profiles <path>] [--mcp-overrides <path|json>] [--comparator mcp_semantic_json|exact_json] [--ignore-field <path>]` re-executes retained terminal or MCP actions in a new environment. It does not call the solver model. Exit 0 when the new observations match, 1 on the first meaningful divergence, 2 when the command refuses or the replay fails. `--evaluate` is the only way that Attempt gets PASS or FAIL. Detail: [references/commands.md](references/commands.md).

`ageval run <dataset> --task <id> --resume <attempt_id>` continues any retained sealed (`PASS` / `FAIL` / `ERROR`) or unsealed Attempt in place (requires single `--task`, `k=1`). Lock differences are allowed after normal validation and recorded as a cumulative redacted `lock_diff` in `result.json.resume` and a `kind: "resume"` activity record; prior sealed `result.json` / `trajectory.jsonl` are archived to `result.sealed-<n>.json` / `trajectory.sealed-<n>.jsonl`. Exit 2 with no new `result.json` when the activity log is missing or task-mismatched (`activity_log_missing`), or when the environment is still busy (`attempt_still_busy`). `--resume-suite` stays digest-matched: it skips settled PASS / FAIL / ERROR and continues a matching unsealed slot (or `agent_invoke_failed` ERROR with its recovery bundle) in place; a slot with no matching activity header starts a new Attempt. `ageval results regrade <dataset> --run <attempt_id>` scores a finished Attempt again from `task-artifacts/` and `verifier-collect/` (new Attempt, no agent run, collect commands are not re-run). Default `--resume-suite` skips ERROR; `--retry-errors` continues fatal invoke errors in place and re-runs other ERROR slots. `--replace-slot` still replaces one named slot.

Flags: `uv run ageval <cmd> --help`. Source: `src/ageval/cli/main.py`.

`ageval run <dataset> --max-tasks N` runs at most N distinct eligible tasks in plan order (integer ≥ 1), including every remaining Always-k slot of each. `--resume-suite <id> --max-tasks N` skips settled slots first and preserves earlier rows. `--retry-errors` makes ERROR slots eligible. The cap is CLI/job only, excluded from Dataset defaults and config fingerprint, and incompatible with `--replace-slot`. Unscheduled tasks get no result/cancel placeholders. The slice finishes normally; Hub still checks full bound-version coverage.

Detail: [references/commands.md](references/commands.md), [references/failures.md](references/failures.md).
