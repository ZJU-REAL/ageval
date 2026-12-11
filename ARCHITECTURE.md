# ageval Architecture

Concise static map of module ownership, control flow, and enforced boundaries.
Structural invariants are checked automatically by `tests/architecture/` and `scripts/check.sh` (do not update this file on routine feature PRs — update only when top-level modules or seams move).

## End-to-end control flow

```text
CLI (src/ageval/cli/)
  → Composition Root (src/ageval/application/composition.py)
  → Application Use Cases (src/ageval/application/: lock, run, campaign, suite, local_jobs, registry_ops)
  → Attempt Pipeline (src/ageval/attempt/__init__.py)
       1. environment  — start host, apply plugin setup & home/skill overlays (no gold yet)
       2. run          — launch task run.py with ageval_sdk + parent Agent Service (ACP / HTTP / worker)
       3. evaluate     — upload evaluation/ (gold), run evaluator.py, bind_evaluation() -> PASS/FAIL
       4. record       — seal trajectory.jsonl invariants, write result.json, slim vendor raw
       5. cleanup      — always in finally (host.stop; failures become cleanup_warning, never swallowed)
```

## Module ownership

| Package | Owns | Key entry / contract |
| --- | --- | --- |
| `src/ageval/config/` | `ageval.yaml`, `task.yaml`, `profiles.yaml`, lock digest, `${ENV_NAME}` locators | `env_refs.py`, `dataset.py`, `lock.py` |
| `src/ageval/attempt/` | Fixed 5-phase Attempt orchestration, checkpoints, recovery | `attempt/__init__.py`, `attempt/phases/*.py` |
| `src/ageval/environments/` | `EnvironmentProvider` / `BaseEnvironment` protocol & capability names | `environments/protocol.py` |
| `src/ageval/plugins/` | Slot declarations (`slots.py`), dependency graph resolution, builtin contrib plugins | `plugins/binding.py`, `plugins/contrib/*` |
| `src/ageval/runtime/` | Parent Agent Service, task/eval workers, clock table, stall detection | `runtime/clocks.py`, `runtime/parent_agent.py` |
| `src/ageval/evidence/` | `.ageval/runs/` disk layout, trajectory sealing, redaction, replay | `evidence/invariants.py`, `evidence/store.py` |
| `src/ageval/evaluation/` | Isolated evaluator execution and `bind_evaluation` verdict binding | `evaluation/package_evaluator.py` |
| `src/ageval/application/` | Composition root and all CLI/Viewer use cases | `application/composition.py` |
| `src/ageval/cli/` | Thin Typer wrappers (delegates strictly via `composition.py`) | `cli/main.py` |
| `src/ageval/viewer/` | Local HTTP API serving `apps/viewer/dist/` | `viewer/server.py` |
| `src/ageval_sdk/` | Task-author public SDK (`RunContext`, `AgentSession`, `RunTerminal`, `ScriptError`) | Never imports `ageval` |
| `services/registry/` | Self-hosted Hub/Registry HTTP API + hosted worker (`http/<agg> -> <agg>/service -> store -> queries`) | `app.py`, `db/schema.py` |
| `apps/shared/` | Shared Hub/Viewer tokens (`css/tokens.css`) and shadcn UI primitives | Checked by `scripts/check_design_tokens.py` |

## Mechanically enforced seams (`tests/architecture/`)

| Seam / Rule | Enforced by |
| --- | --- |
| Attempt phase order, `cleanup` in `finally`, single `bind_evaluation` & exclusive binding | `test_attempt_seams.py` |
| CLI imports `application.composition` only; `.ageval/runs` owned by `evidence/` | `test_attempt_seams.py`, `test_composition_root.py` |
| `ageval_sdk` never imports `ageval` | `test_sdk_no_runtime_authority.py` |
| No `docker exec` or `kind ==` branching outside `plugins/contrib/` | `test_provider_boundaries.py`, `test_provider_l1_boundaries.py` |
| No vendor SDK imports in plugin parents; no ACP private scraping | `test_executor_environment_seam.py`, `test_no_acp_private_scrape.py` |
| Single clock table; `os.environ` / `dict[str, Any]` / coded-raise / ruff stock ceilings | `test_clock_table.py`, `test_ratchets.py`, `test_ruff_stock.py` |
| Registry aggregate layout, import isolation, no `__init__.py` re-exports, no inline SQL | `test_registry_layout.py` |
| No JS component/snapshot tests under `apps/` or `website/` | `test_web_boundaries.py` |
| User-facing `skills/` frontmatter, CLI parity, no `.agents/skills` symlink | `test_skills_layout.py` |
| Web UI tokens, no raw hex, no `<select>`, no Tailwind gray palettes | `scripts/check_design_tokens.py` |
| Public docs banned terms, no issue numbers, no `/docs/` abs links, no `/Users/` paths | `scripts/check_public_terms.py` |
