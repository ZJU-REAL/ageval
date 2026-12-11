# ageval

Agent evaluation framework (`ageval`, PyPI `ageval-cli`).
Reader-facing docs live **only** in `website/` — do not maintain parallel spec docs, and do not edit `website/` unless the task changes user-facing behavior or explicitly asks for docs.

## Repo map (orientation)

For module boundaries, Attempt phases, and data flow, see `ARCHITECTURE.md` (~60 lines, static map).

| Path | Owns |
| --- | --- |
| `src/ageval/` | Core pipeline: `config/`, `attempt/phases/`, `environments/`, `plugins/`, `runtime/`, `evidence/`, `application/`, `cli/` |
| `src/ageval_sdk/` | Task-author SDK (`run.py` / `evaluator.py`); must never import `ageval` |
| `plugins/` | External runtime/harness plugins (`miniswe`, `nooa`, `dsh`, `terminus-2`, `openhands`, `acp-oneshot`, `home-files`, `agent-skills`) |
| `services/registry/` | Self-hosted Registry HTTP service & hosted worker (layout pinned by `tests/architecture/test_registry_layout.py`) |
| `apps/viewer` · `apps/hub` · `apps/shared` | Local Jobs SPA, Hub SPA, and shared UI primitives/tokens (UI taste: `apps/shared/AGENTS.md`) |
| `website/` | Bilingual Fumadocs site (sole reader-facing docs; style: `website/AGENTS.md`) |
| `skills/` | User-installable coding-agent skills (`npx skills add ZJU-REAL/ageval`), not repo-dev rules |

## Engineering rules (what CI cannot catch)

1. **Delete, don't wrap:** Remove obsolete paths, legacy formats, and old fields in the same change instead of adding backward-compatibility shims or aliases. Only `ageval.*/1` formats are valid.
2. **No fake acceptance evidence:** Never use mock executors or stubbed environments to claim real-environment completion. Explicitly skip live checks when credentials or Docker/ACP entries are absent (`AGEVAL_SKIP_*`).
3. **Evaluation & secret boundaries:** `PASS` / `FAIL` comes solely from `evaluator.py` (never `RunTerminal.completed` or trajectory prose). Reference secrets via `${ENV_NAME}` locators; never write plaintext secrets into locks, YAML, or evidence.
4. **Mechanism-named plugins:** Name adapters/plugins by mechanism (`acp`, `docker`, `e2b`, `ssh`, `openai-http`), never by benchmark name.
5. **Shell wrappers:** Test shipped `sh` wrappers under `dash` (macOS `sh` is bash; Ubuntu CI `sh` is dash).
6. **Testing discipline:** Keep `tests/` lean and fast — never add a new test file per refactored or helper module (fold unique assertions into an existing file). Test bug-prone seams (architecture, security/redaction, state machines, wire protocols, persistence/auth), not dataclasses, re-exports, formatting, or help-text. Prefer fast in-process unit checks over slow duplicate subprocess, HTTP server, or git spins, and delete obsolete or overlapping tests in the same change.

## Verification (run only what matches your diff)

- **Python / plugins / registry (fast gate):**
  `uv run ruff format --check src tests plugins services scripts && uv run ruff check src tests plugins services scripts && uv run pyright && uv run pytest tests/architecture -q`
- **Python full gate (before finishing Python/CI changes):** `bash scripts/check.sh`
- **Web (`pnpm` only — do not run `scripts/check.sh` for UI-only changes):**
  - Viewer: `pnpm --dir apps/viewer lint && pnpm --dir apps/viewer build && python3 scripts/check_design_tokens.py`
  - Hub: `pnpm --dir apps/hub lint && pnpm --dir apps/hub build && python3 scripts/check_design_tokens.py`
  - Website: `python3 scripts/check_public_terms.py && pnpm --dir website build`
