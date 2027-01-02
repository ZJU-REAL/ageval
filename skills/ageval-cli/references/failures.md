# CLI failure diagnosis

| Symptom | Check |
| --- | --- |
| exit 2, empty stdout on lock | Config error on stderr (`unknown_profile`, schema, `invalid_format` at `/format`) |
| lock `unsupported_capability` / `unsupported executor` | Kind not in `ageval executors` `.supported` — coding agents need `executor: acp` |
| lock `options.entry required` | ACP profile missing `- plugin: acp` / `options.entry` |
| Agent ERROR offline | Expected under `AGEVAL_OFFLINE_AGENT=1` |
| executor unbound on docker | Plugin did not bind to the environment (`attach_stdio` / in-environment worker). Do not silently fall back to the host |
| `image_contribute_unsatisfied` / missing bake | Bound external executor but `config.image_layers` / `Dockerfile.bake` empty — `$ageval-plugin` |
| `nooa_package_missing` / `No module named 'nooa'` | Host needs `uv sync --extra nooa`; docker writes the package into the image |
| ACP entry not ready | `ageval executors -v` → that `entry_id` `host_ready` / install pin; no invoke-time `npm i` |
| `credential_missing` | Declared credential env names unset and no `api_key` locator. Required ACP entries fail at `--probe` / session-open; keyless (OAuth) warn only. HTTP executors (`openai-http` / `anthropic-http` / `dsh` / `nooa` / `miniswe` / `terminus-2`) skip this when locked `base_url` host is `127.0.0.1` / `localhost` / `::1` |
| e2b / ssh probe not ready | Missing `E2B_API_KEY` or SSH locator — the check fails and the run does not start; `started: false`. Skip is not a pass |
| PASS without real model | Forbidden — do not use fixtures as public proof |
| Trajectory empty | Non-empty `agent_profiles` + `run.py` `Agent.session`/`invoke` |
| Resume skipped an ERROR | Default `--resume-suite` skips finished PASS / FAIL / ERROR. `--retry-errors` re-runs those ERROR slots. `--replace-slot --task T` still replaces one named slot (any finished status) |
| `--resume` exit 2, no new `result.json` | Check normal config validation, missing activity or task mismatch (`activity_log_missing`), and `attempt_still_busy`. Explicit resume accepts all lock differences; automatic suite continuation still requires a matching digest. Busy is checked before adding a resume record or archiving prior sealed evidence. Corrupt activity remains `ERROR` (`activity_log_corrupt`). Missing/unreadable/invalid original `lock.json` does not block continuation: both resume records carry `lock_diff: null` and `lock_diff_error` (`lock_summary_missing` / `lock_summary_unreadable` / `lock_summary_invalid`), never an empty diff |
| Suite resume started a new Attempt | The unfinished slot had no matching `activity.jsonl` header, or the lock digest differed. A matching unsealed directory continues in place |
| Export fails `unsealed_invocation` | Attempt still running or metadata not terminal |
| Export fails `secret_residual` | Fix source evidence; do not strip secrets by hand in export dir |
| Docker ERROR | Docker daemon, image build, network/creds projection; read result / agent meta under `.ageval/runs/` |
| Run-phase limit (`wall_time_seconds`, `agent_invocations`) | Evaluator PASS/FAIL (exit 0 or 1). `result.json` `limit` is that key. Evaluate still runs |
| Environment clock | ERROR, phase `environment`, token `environment_timeout`. Run does not start |
| Evaluate clock | ERROR, phase `evaluate`, token `evaluate_timeout` |
| Evaluator status other than PASS / FAIL | ERROR, phase `evaluate`, token `evaluator_invalid_status` |
| `environment_image_unresolved` / bake failure before the agent starts | Dead local HTTP_PROXY; APT mirror / fake-ip; task Dockerfile. See `$eval-ops-pitfalls` |
| `acp_timeout` while wall time remains | Effective invocation timeout and the task's invocation pattern. See `$eval-ops-pitfalls` |
| API 400 / no healthy deployments | Model id, required provider prefix, gateway routing, and deployment health. See `$eval-ops-pitfalls` |
| Nearly all FAIL with empty patches / widespread image resolution failures | Inspect representative evidence for a shared setup failure, fix and verify it, then start a fresh suite. See `$eval-ops-pitfalls` |
| `unknown_mcp_override_target` on `ageval replay` | `--mcp-overrides` names a server not declared in the task's `mcp_servers` list. Check the server `name` in `task.yaml` |
| `--fork` rejected | Requires both `--checkpoint <seq>` and `--model <id>`, and cannot combine with `--resume`, `--agent`, or `--profiles`. Inspect forkable cuts with `ageval checkpoints <dataset> --run <attempt_id>` |
| PEP668 / `externally-managed-environment` during scoring setup | Check the failing install's execution location, interpreter, and virtual environment. See `$eval-ops-pitfalls` |

