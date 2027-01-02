# Field catalog

Formats: `ageval.dataset/1`, `ageval.task/1`, `ageval.profiles/1`. Unknown format → `invalid_format` at `/format`.

## Dataset root (`ageval.dataset/1`)

Top-level keys: `format`, `dataset_id`, `version`, `tasks` (`{root: tasks}`), `description`, `defaults`, `provenance`, `assets`, `prepare`. No `database_id`; no task-only keys (`task_id`, `parameters`, `agent_profiles`, `environment`, `requires`, `limits`, `artifacts`, `evaluation`).

- `defaults`: allowlist is `max_concurrent_tasks` (integer ≥ 1; default suite concurrency).
- `assets`: list of `{path, url, sha256}` — relative `path` under dataset root (no `..`), `url` (`https://`, `http://`, or `file://`), 64 lowercase hex `sha256`. Fetched by `ageval prepare` (or before `lock` / `run`).
- `prepare`: relative path to a dataset-local script (no `..`). Runs only when `--allow-prepare` is explicitly passed.

## Task (`ageval.task/1`)

Top-level keys: `format`, `task_id`, `description`, `parameters`, `agent_profiles` (role ids only), `requires`, `limits`, `artifacts`, `evaluation`, `provenance`, `mcp_servers`. Files present (`run.py`, `evaluator.py`, `environment/Dockerfile`, `environment/evaluate.Dockerfile`, `environment/compose.yaml`, `environment/setup.sh`, `data/`, `evaluation/`) are recognized automatically. No `harness:` block, no `provider.kind`, no `assurance`.

- `parameters`: JSON-compatible mapping. Docker reads `cpus`, `memory_mb`, `gpus`, `gpu_types`, and `verifier_gpus` when the job environment is `docker` (they are not `environment_options`; see the docker plugin README).
- `limits`: `wall_time_seconds` (run only, default 300), `environment_seconds` (default 600), `evaluate_seconds` (default 600), `agent_invocations` (run-phase invokes only, default 1), `agent_concurrency` (simultaneous run-phase executor invokes, default 1). `agent_concurrency` must be a positive integer. An unknown key is rejected. `limits.*` is not overridable with `--set`. A task's `bounded_gather(limit=)` cannot raise `agent_concurrency`.
- `artifacts.publishable`: list of `{id, path, kind, exclude}` (`kind`: `file` or `tree`, default `file`; `exclude` only with `kind: tree`).
- `evaluation`: allowed keys are `entrypoint` (`module:function`, default `evaluator:evaluate`), `inputs` (`[{artifact, package_path, target}]`), `docker_image`, `environments`, and `collect`.
  - `evaluation.environments`: named scoring environments (`<name>: {dockerfile, docker_image, context}`); `dockerfile` must not live under `evaluation/` (e.g., `environment/evaluate/<name>/Dockerfile`).
  - `evaluation.collect`: list of `{path, service, command, timeout_sec, exclude}` (requires absolute POSIX `path` and/or `command`; `exclude` requires `path`). Captures extra scoring artifacts into `verifier-collect/` before container teardown.
- `mcp_servers`: list of environment-scoped MCP server specs (`name`, `transport`: `stdio | http | sse`, `command` / `args` for `stdio`, `url` / `headers` / `direct` for `http | sse`, optional `env`, `version`, `digest`, `image`, `resettable`). Secret-bearing `env` and `headers` values must use `${ENV_NAME}` locators (plaintext secrets are rejected; `${ENV_NAME}` interpolation is forbidden in `command`, `args`, `url`, and `image`). `resettable` defaults to `true` for `stdio` and loopback / compose-internal URLs.

## Profiles (`ageval.profiles/1`)

Top-level keys: `format`, `environment`, `environment_options`, `evaluate_host`, `agent_profiles`. Role rows (or wildcard `"*"`) may set `executor`, `model` (nested object: `id`, `api`, `timeout`, `watchdog`, `reasoning.effort`), `api_key` (`${ENV}` locator), `base_url` (locator or `http(s)` URL), `options` (`entry` for ACP, `upstream_stall_seconds`, etc.), `extensions`.

- `environment_options.egress` / `egress_allow`: `egress: llm` restricts container egress through the allowlist proxy to LLM endpoints; `egress_allow` adds extra lowercase hostnames (no scheme, path, or port) and requires `egress: llm`.
- `evaluate_host`: opt-in second isolated scoring host (`isolated: true|false`, `environment_options: {network, egress, egress_allow, platform, user, python_version}`). Omitted = evaluate runs on the same host. The scoring image recipe stays `environment/evaluate.Dockerfile` or `evaluation.docker_image` (not `evaluate_host.environment_options.image`).

Plugin knobs (`environment_options.*`, `extensions[].options`, role `model` / `api_key` / `base_url`) live in **that plugin's README** Parameters table (name, default, purpose). Capabilities (export / inject) are the other required table. Do not copy keys from a sibling plugin.

`api_key: ${ENV}` is a locator name. Value never enters lock.

`--set` allowlist lives in Config Core, not here.

## Harbor layout (`--layout harbor`)

Pass `--layout harbor` explicitly to `ageval tasks`, `ageval lock`, or `ageval run` (no auto-detection; mixed `ageval.yaml`/`task.yaml` trees and `registry.json` indexes are rejected).

- **Single task directory:** contains `task.toml`, `instruction.md`, `tests/test.sh`, and optional `environment/`, `solution/solve.sh`, `profiles.yaml`. CLI rejects `--task` on a single task directory.
- **Task-set directory:** contains one subdirectory per Harbor task (each with `task.toml`); `--task <id>` selects a member.
- Synthesizes one fixed role slot `solver` (bind via `solver` or `*` in `profiles.yaml`, `--profiles`, or `--agent`). `--oracle` (or `--set /parameters/harbor_oracle=true`) runs `solution/solve.sh` instead of calling the agent; `tests/test.sh` writes `/logs/verifier/reward.json` or `/logs/verifier/reward.txt`.
