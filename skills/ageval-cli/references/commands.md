# CLI command notes

Environment kind is `environment:` in `profiles.yaml`. `--probe` is `ageval run --probe` (lock + preflight). Dataset root. `submit` does not exist. Trust `uv run ageval --help`.

## `ageval registry`

- `list` / `show <id@version|@sha256:…>`: visible releases; `show` prints digest / size / visibility
- Org ops (`org-create` / `org-list` / `org-add-member` / `org-set-role` / `org-transfer` / `org-remove-member`): `org-list` lists orgs you belong to; membership/role changes require owner (or admin); the last owner cannot leave or be demoted
- `set-visibility <id@version> --visibility public|private`: owner or admin
- `set-description <org/name> --description '…'`: marketplace description override, no republish; empty string clears the override (falls back to the package manifest description). Server enforces org owner
- `delete <id@version> --yes`: owner or admin

## `ageval prepare`

- `ageval prepare <package> [--allow-prepare]`: fetches declarative `assets` declared in `ageval.yaml` (verifying `sha256`) and, only when `--allow-prepare` is passed, executes the dataset's declared `prepare` script.
- Accepts a local dataset root, a registry ref (`<id>@<version>` / `@sha256:…`), or a pinned Git source ref (`github:org/repo@<tag|sha>`). `ageval lock` and `ageval run` also accept `--allow-prepare`.

## `ageval executors`

Two product facts (+ ACP entry inventory):

1. **What ageval supports** — `agent_profiles[].executor` kinds on this install
2. **What the host can run** — binaries / ACP entries ready (no secrets)

Stdout JSON (high level):

| Key | Meaning |
| --- | --- |
| `supported` | Kind names valid for `agent_profiles[].executor` (e.g. `acp`, `openai-http`, `anthropic-http`) |
| `host_ready` | Subset of kinds that can be constructed on this host |
| `executors[]` | Per kind: `execution_mode` (from `describe()` when published), `host_ready` |
| `acp_entries[]` | Per ACP `entry_id`: `source` (`package` or `user`), `acp_command`, `engine_ready`, `acp_entry_ready`, `host_ready`, credential env *names*; `-v` adds `credential_missing` / `keyless_auth` / `install_command` |

- ACP registry: packaged `acp_entries.json` plus `$AGEVAL_HOME/acp-entries.json` when that file exists (default `~/.ageval/acp-entries.json`). A packaged id cannot be overridden. A bad home file exits non-zero and does not fall back to the packaged rows. The process started is the pinned package binary. The official Attempt image does not contain home-file entries.
- Plugin `host_ready` uses declared `host_requires` / reachable `describe()`
- Child env is allowlisted (`PATH` / `HOME` / `LANG` + entry credential names + binding locators + `fixed_env`). Undeclared host tokens do not reach the entry
- No package path; no secrets; exit 0

**Author packages with:** `executor: acp` and `options.entry`. Packaged ids ship in `acp_entries.json`. `$AGEVAL_HOME/acp-entries.json` can add an id and cannot override a packaged id.

## `ageval lock`

- Deterministic JSON on stdout (digest, `dataset_id`, task_id, resolution). No `database_id`.
- No secret values.
- Does not create Run/Attempt or start Agent.
- Rejects unknown format (`invalid_format` at `/format`), unknown `executor` kinds, and ACP profiles missing `- plugin: acp` / `options.entry`.
- `--probe` on **run** (not a second lock mode that starts an environment): lock plus observational readiness. Exit non-zero when the selected `environment` path is unsatisfied. Checks declared `host_requires`, Docker daemon when kind is docker, locator **names** (never values). ACP entries add `credential_missing` (if the entry requires a key, the check fails and the run does not start; warning-only when `keyless_auth`). HTTP executors report `credential_missing` only when the locked `base_url` is not loopback. `AGEVAL_OFFLINE_AGENT=1` is reported; probe still does not spawn.

## `ageval run`

- `--probe` (requires `--task`): same feasibility report; does not start an Attempt.
- TTY: short recap on stdout (per-task PASS/FAIL, `summary` / `logs`, `ageval view` next). Full document stays on disk. `--json` or a non-TTY stdout keeps one JSON object. `--result-file <path>` also writes the JSON result document to that path without changing stdout format.
- `--layout harbor` (with optional `--oracle`): run an unmodified Harbor task or task-set (`task.toml`, `instruction.md`, `tests/test.sh`). `--oracle` (or `--set /parameters/harbor_oracle=true`) runs `solution/solve.sh` instead of the agent. A single Harbor task directory rejects `--task`.
- `--fork <attempt_id> --checkpoint <seq> --model <id>`: start a new Attempt from a retained checkpoint cut listed by `ageval checkpoints`. Requires `--checkpoint` and `--model`; cannot be combined with `--resume`, `--agent`, or `--profiles`.
- One foreground Attempt via production composition root **when** `--task` is set, `-k` defaults to 1, and no `--resume-suite`.
- Evidence under dataset root `.ageval/runs/<id>/`. `logs` / `evidence_path` are portable relative to the dataset root.
- **Always-k** (`--n-attempts` / `-k`, integer ≥1): fixed k independent Attempts per task. CLI/job only — not `task.yaml`.
- **Suite**: omit `--task` → all members.
- **`--max-concurrent-tasks`**: speeds wall time only; does not change k or PASS.
- **`--resume <attempt_id>`**: continue any retained sealed (PASS / FAIL / ERROR) or unsealed Attempt in place. Requires a single matching `--task` and `k=1`. Accepts all lock differences after normal current-config validation, without model-name normalization or suffix/provider equivalence allowlists. Exit 2 with no new `result.json` on missing activity or task mismatch (`activity_log_missing`), or `attempt_still_busy`; check busy before recording or archiving. Corrupt activity remains `ERROR` (`activity_log_corrupt`). Prior sealed result/trajectory files are archived to `result.sealed-<n>.json` / `trajectory.sealed-<n>.jsonl` (next free index, never overwritten); re-sealing refreshes suite references. Completed steps are not run again; spent wall time and invocation count stay charged. Restore and pruning mechanics are unchanged; settled Attempts retain recovery state only with `--keep-recovery-state` or the `agent_invoke_failed` exception.
- **Resume provenance**: both sealed and unsealed explicit continuations write `result.json.resume` and a `kind: "resume"` activity record with the original header's `locked_config_digest`, current `resumed_under_digest`, `lock_changed` (digest inequality), and redacted `lock_diff`. Each diff entry has `op` (`add`, `remove`, `replace`), JSON Pointer `path`, `before` for remove/replace, and `after` for add/replace. Recurse into dictionaries; record changed arrays at their array path; exclude only top-level `digest`. Original `lock.json` and header digest stay unchanged: every diff is cumulative from the original lock, not the previous resume. A missing/unreadable/invalid original lock permits continuation with `lock_diff: null` and `lock_diff_error: lock_summary_missing` / `lock_summary_unreadable` / `lock_summary_invalid`. No sidecar diff JSON. Sealed resumes also record previous status, archived filenames, and timestamp; unsealed resumes have no archived filenames. Automatic `--resume-suite` stays digest-matched.
- **`--resume-suite` / `--replace-slot` / `--attempt-index` / `--retry-errors`**: suite resume. Default resume skips finished PASS / FAIL / ERROR and continues a matching unsealed slot in place (same `activity.jsonl` header: suite, task, attempt index, lock digest). A preempted slot is unsealed, so resume attaches that Attempt and does not mint a new one. A slot with no matching header, or a digest mismatch, starts a new Attempt. Missing Always-k indices are still appended. `--retry-errors` re-runs ERROR slots in the filter without `--replace-slot` (PASS / FAIL stay skipped; each retry is a new Attempt, old row in `previous[]`). `--replace-slot` still replaces one named finished slot. See `ageval run --help`.
- **`--keep-workspace`**: after cleanup, do not delete the environment work root (host residual may still be named `l1-work/` — historical directory name, not an isolation tier). Default off. Docker volumes are still removed. Upload packs never include `l1-work/**`. Does not retain `activity.jsonl` or `checkpoints/`.
- **`--keep-recovery-state` / `--no-keep-recovery-state`**: after `result.json` and `trajectory.jsonl` both exist, keep or delete `activity.jsonl`, `checkpoints/`, and `replay-input.json` together. Default: delete. Unsealed Attempts always keep that bundle, so `--resume` does not need the flag. Unset falls back to `AGEVAL_KEEP_RECOVERY_STATE` (`1/0`, `true/false`, `yes/no`, `on/off`). Explicit CLI wins. Independent of `--keep-workspace`.
- **`--keep-vendor-raw`**: after a successful trajectory seal, keep invocation `backend_raw/` and intermediate invocation files (`request.json`, `events.jsonl`, `final-response.json`, `metadata.json`) and `evaluation/evaluator_raw.json`. Default off: those files are dropped; Hub archives skip them even if residuals remain. `task-artifacts/` (the harvest snapshot), `verifier-collect/` (the `evaluation.collect` snapshot), `evaluation/observation.jsonl` (evaluate-phase SDK invoke), and `evaluation/checks.json` (evaluator `checks`) are **kept** either way. Cleanup of the live workspace does not remove `task-artifacts/`. Independent of `--keep-workspace`.
- `--profiles` replaces the dataset's default `profiles.yaml`. `--agent` and `--profiles` are mutually exclusive. `--agent pi` resolves the shipped catalog tree (no install). On normal runs (without `--fork`), `--model` requires `--agent` and writes this run’s overlay model; omit it to keep the package default. With `--fork --checkpoint`, `--model` is required and forbids `--agent` / `--profiles`. Not `ageval results upload-suite --model`. `ageval results analyze --model` is a different flag and still requires `--agent` (`openai-http` or `anthropic-http` only).
- `--dir <path>`: only with a registry ref. Looks at `<path>/<dataset_id>/` (example: `--dir tmp` + `official/demo@0.1.0` → `tmp/official/demo`). Reuse that child if it already matches; otherwise fetch into it and run. Relative paths are from cwd. Local path + `--dir` is `invalid_override`.
- Per invocation: Core writes `trajectory.jsonl` (`ageval.trajectory.event/1`) for **run-phase** Agent turns. Evaluate-phase SDK invoke (LLM-as-judge) writes `evaluation/observation.jsonl` instead. Neither file is PASS.
- Docker kind uses the docker environment plugin + `attach_stdio`; coding entries stay on the parent ACP client.

## `ageval replay`

- `ageval replay <dataset> --run <attempt_id> [--evaluate] [--profiles <path>] [--mcp-overrides <path|json>] [--comparator mcp_semantic_json|exact_json] [--ignore-field <path>] [--keep-recovery-state/--no-keep-recovery-state] [--json]` mints a new Attempt and re-executes retained terminal or MCP actions from task initial state. It does not call the solver model and does not restore a source checkpoint.
- Requires the recovery bundle (`--keep-recovery-state` on the source run). Exit 2 before any environment starts when the bundle, arguments, or initial task/image identity cannot be reconstructed.
- MCP replay options: `--profiles` swaps the environment/profile document; `--mcp-overrides` overrides declared `mcp_servers` fields via a YAML/JSON file path or inline JSON object (`server_name -> fields`); `--comparator` selects `mcp_semantic_json` (default semantic JSON diff) or `exact_json`; repeatable `--ignore-field` ignores volatile JSON fields or paths during semantic comparison.
- Exit 0 when the new observations match. Exit 1 on the first meaningful divergence (exit status, normalized output, MCP response diff, or a declared artifact). Timing, pid, and duration text alone do not count.
- `--evaluate` runs `evaluator.py` on the new artifacts. Without it, `result.status` is `ERROR` / `not_evaluated`; replay completion is not PASS. The `replay` field on `result.json` is the execution outcome. The child `trajectory.jsonl` records the source task text and each re-executed action with the new observation. It does not copy the source model's usage. The terminal records `usage.unavailable: not_reported`.
- Default pass@k skips the child. The source Attempt is not modified.

## `ageval checkpoints`

- `ageval checkpoints <dataset> --run <attempt_id>` lists retained `checkpoints/seq_N.json` cuts. It does not start an environment and does not fork.
- Exit 2 when the Attempt directory is missing, `activity.jsonl` or `checkpoints/` is gone, or the activity log is corrupt.
- A row is forkable only when it is a completed `run`-phase cut before `seal_run` and before evaluate starts, the prefix has one session, that session's executor is `miniswe`, `terminus-2`, `openai-http`, or `anthropic-http`, and the manifest blobs are present. Otherwise `reason` says why.
- Requires the recovery bundle. Settled Attempts keep it only with `--keep-recovery-state`.

## `ageval evidence`

- Read-only export of **sealed** invocations.
- Refuses unsealed (running) metadata.
- Does not change evaluation score.

## `ageval campaign`

- Foreground serial matrix; allowlisted `/parameters/*` axes.
- Not a parallel scheduler. Does not merge with `run.py` inner loops.

## Control surface

- `status` / `cancel` / `preempt` operate on a suite job. `status` and `cancel` also read ControlStore records.
- Suite jobs may take `--dataset` to read `progress.json`, write `cancel.requested`, or write `preempt.requested`.
- `ageval cancel` lets in-flight units finish, then SIGTERMs the stored controller pid when one is recorded.
- `ageval preempt` does not signal the controller. Targeted in-flight units stop after the current model turn, keep the workspace, and stay unsealed. `--resume-suite` continues those Attempts. Repeat `--task` to name tasks; omit it for the whole suite. Unstarted units get `suite_cancelled` placeholders. Settled PASS and FAIL rows stay.
- There is no `submit`.

## Always-k vs campaign

- **Always-k** (`ageval run -k`): repeat independent Attempts for pass@k samples.
- **Campaign** (`ageval campaign --matrix`): sweep allowlisted parameters / bindings on one task.

## `ageval results analyze`

Read-only observation over a sealed run. Does not change PASS, `result.json`, or `evaluation/checks.json`. Hub packs skip `analysis/**`.

```text
ageval results analyze <dataset> (--run <id> | --suite-run <id>) [--analyzer stats|hack|review]
```

- Default analyzer is `stats` (invoke counts, tool failures, phase timing, upstream stalls, repeated tool calls, error codes).
- `hack`: rule screen over the trajectory. Stage 2 (default) sends suspects to `--agent` `openai-http` or `anthropic-http`. `--no-llm` stops after the rules. Default scope is PASS; `--all` or repeatable `--status` changes it.
- `review`: uploads the attempt into a fresh local environment. The agent reads that copy and writes a report. `--agent` and `--model` (when the package has no model) are required.
- `--model` and `--base-url` require `--agent`. No API-key flag. A missing trajectory or a single run outside the status filter is an error and writes no report.
- Suite output is `analysis/<analyzer>/summary.json`. Skipped attempts are recorded. If any selected attempt errors, the summary is still written and the command exits 2.

## `ageval results regrade`

- `ageval results regrade <dataset> --run <attempt_id>` (`--run` repeatable).
- Mints a **new** Attempt. Does not rewrite the source directory or its `result.json`.
- Does not run the agent / `run.py`. Copies source `task-artifacts/` and `verifier-collect/` onto the scoring host and runs evaluate only. Does not re-run `evaluation.collect` commands. Gold and `evaluator.py` come from the current dataset.
- Missing or insufficient harvest (no `artifacts.publishable`, or a declared file/tree absent from `task-artifacts/`) → status ERROR (`regrade_harvest_missing`). Trajectory text is not a PASS/FAIL.
- No task or config field selects regrade. `--profiles` / `--agent` / `--model` / `--set` are the same job overrides as `ageval run` (judge settings), not an upload label.

## `ageval results upload` / `upload-suite`

- Single Attempt upload does **not** create a suite Leaderboard row.
- Prefer `upload-suite` after `ageval run <dataset>` **without** `--task`.
- Dataset arg is a path or registry ref (`id@version`); a unique verified cache hit does not contact Hub to find the local suite-runs.
- Hub Leaderboard **Public** lists complete, release-bound suites only.

### Hub path checklist

```text
ageval publish <dataset> --org <org> --draft
ageval release <org/dataset>
ageval run <dataset> [--profiles …]          # omit --task → suite
ageval results upload-suite <dataset> --suite-run <8-hex> --public [--with-attempts]
```

## `ageval results` (query, share, snapshots, admin)

- Query & export: `list [--dataset-id]`, `get <run_id> --out <dir>`, `list-suites [--dataset-id | --local <dataset>]`, `get-suite <suite_run_id> [--out <dir> | --local <dataset>]`, `export-profiles <suite_run_id> [--out <path>] [--local <dataset>]` (re-runnable `ageval.profiles/1`, locator names only).
- Private shares: `share <id> --kind attempt|suite (--share-org <org> | --share-user <user>)`, `unshare <id> --kind attempt|suite (...)`.
- Read-only snapshots: `share-snapshot <dataset> (--suite-run <id> | --run <id>) [--hub-url <origin>] [--live]` uploads a read-only Hub snapshot (`/s/{token}`); `--live` keeps updating that token as suite jobs finish. `sync-snapshot <dataset> --suite-run <id> [--heartbeat]` patches a live snapshot; `revoke-snapshot <token|url>` deletes it (local files stay).
- Visibility, delete, board & consent: `set-visibility <id> --visibility public|private [--kind attempt|suite]`, `delete <id> --yes [--kind attempt|suite] [--with-attempts]`, `attach-agent --suite-run <id> --agent <org/name@ver> [--role <role>]`, `request --kind leaderboard_list|agent_performance --suite-run <id> [--agent ...]`, `inbox`, `decide --id <req_id> --action approve|reject`.

## `ageval publish` / `ageval release`

- Draft slot overwrites for that `dataset_id`. Reserved version name `draft` is not a release.
- `ageval publish --repo github:org/repo@<tag|sha> [--org <org>] [--public]` registers a pinned Git source ref without uploading a tarball.
- `ageval release <dataset_id>` promotes the current draft.
- Plugin packages (`ageval plugin publish`) and agent packages (`ageval agent publish`) do **not** use the draft slot.

## `ageval cache` / `ageval plugin` / `ageval agent`

- `ageval cache`: `list`, `path <ref>`, `purge [ref|all] --yes`.
- `ageval plugin`: `install <path|org/id@ver>`, `publish <dir> --org <org> [--public] [--replace]`, `list`, `uninstall <plugin_id>`, `materialize-docs <plugin_id> --target <dir>`.
- `ageval agent`: `install <path|org/id@ver>`, `publish <dir> --org <org> [--public]`, `list`, `show <id|id@ver>`, `uninstall <id|id@ver>`.

## `ageval view` / `ageval jobs`

- Local UI (`ageval view`). A dataset root or registry ref (`id@version` / `@sha256:…`) opens that one package. A directory that is not a dataset root lists immediate children whose `ageval.yaml` is `ageval.dataset/1` and skips the rest. A unique verified cache hit does not contact Hub.
- Header: Datasets, Jobs, Agents, Plugins. More than one dataset lands on Datasets; one lands on Jobs. Jobs are only that package's `.ageval/suite-runs/` and `.ageval/runs/`.
- Agents and Plugins are read-only: builtin packages from this CLI, plus `$AGEVAL_HOME/agents` and `$AGEVAL_HOME/plugins` index rows. No install, uninstall, or yaml edit from the page.
- `ageval jobs list <dataset>`: lists local suite-runs and unclaimed single Attempts on disk under `<dataset>`.
- `ageval jobs compose-suite <dataset> [--run <id>...] [--task <id>...] [--status PASS|FAIL|ERROR] [--suite-run <id>] [-k N] [--profiles <path>] [--dry-run]`: composes a local suite-run from existing sealed Attempts without re-running any Agent.
- `ageval jobs delete --local <dataset> --job <id> --yes`: local Job delete (cascades Attempts for a suite), not Registry `results delete`.
