# agent-skills

`ageval.plugin/1` that expands Dataset skill folders and instruction files
into the dests each bound ACP entry actually reads. Copy stays in
`home-files`. Chain `after_environment_ready` only. No bake.

Default landing zone is each actor's Attempt `$HOME`. Workspace is opt-in
for skills (`dest_roots`). Workspace-root `AGENTS.md` is always written
when an `instructions` row is present.

## Capabilities

| | Value |
| --- | --- |
| export | — |
| inject | — |
| chain | `after_environment_ready` (priority 120, after `home-files`) |
| bake | — |
| requires | `plugin_requires: home-files` |

## Install

```bash
ageval plugin install plugins/agent-skills
```

That also installs sibling `plugins/home-files` when the cache is empty.
Install writes `$AGEVAL_HOME/plugins` only. It never rewrites profiles and
never inserts `home-files` into `extensions[]`.

## Bind

```yaml
executor: acp
extensions:
  - plugin: acp
    options:
      entry: grok-build
  - plugin: agent-skills
    options:
      dest_roots: [home, workspace]
      skills:
        - src: overlays/skills/jsonl-agg
      instructions:
        - src: overlays/AGENTS.md
```

## Parameters

| Name | Default | Purpose |
| --- | --- | --- |
| `options.dest_roots` | `[home]` | `home` and/or `workspace`. Empty / non-list / unknown root are rejected. |
| `options.skills` | `[]` | One folder per row. Folder must contain `SKILL.md`. Folder name is the skill name. |
| `options.skills[].src` | *(required per row)* | Relative to the overlay root (Agent package when `agent_ref` is set, else Dataset root). No `..`, no absolute path, no host `~`. `dest` is not author-written. |
| `options.instructions` | `[]` | Source files copied as `AGENTS.md` / `CLAUDE.md` (see dest table). Other filenames are rejected. |
| `options.instructions[].src` | *(required per row)* | Same path rules as `skills[].src`. `dest` is not author-written. |

Skills copy `<src>` → `<root>/<prefix>/<skill-name>/`. Dests are deduped.

| entry | HOME prefix (default) | workspace prefix (opt-in) |
| --- | --- | --- |
| always | `.agents/skills/` | `.agents/skills/` |
| `codex` | `.codex/skills/` | `.codex/skills/` |
| `claude-code` | `.claude/skills/` | `.claude/skills/` |
| `opencode` | `.config/opencode/skills/` | `.opencode/skills/` |
| `pi` | `.pi/agent/skills/` | `.pi/skills/` |
| `grok-build` | generic `.agents` only | generic `.agents` only |

Instruction files (same bytes as each `instructions[]` src):

| file | when | HOME | workspace |
| --- | --- | --- | --- |
| `AGENTS.md` | any `instructions` row | `.codex/AGENTS.md` if lock has `codex` | always workspace root `AGENTS.md` |
| `CLAUDE.md` | lock has `claude-code` | `.claude/CLAUDE.md` | workspace root `CLAUDE.md` |

Do not drop `AGENTS.md` at `$HOME/AGENTS.md`. Engines do not look there.

To publish the same skill / instruction files on Hub Agent Performance, list
them on this role as `overlays:` (for example `overlays/skills/jsonl-agg` and
`overlays/AGENTS.md`). Core does not infer that list from `src`.

## Run

Save an `ageval.profiles/1` file using the `agent-skills` extension snippet above (for example, `profiles.agent-skills.yaml`), then lock and run against `minimal-demo` (which ships `overlays/skills/jsonl-agg` and `overlays/AGENTS.md`):

```bash
ageval plugin install plugins/agent-skills
ageval lock examples/datasets/minimal-demo --task terminal-jsonl-agg \
  --profiles profiles.agent-skills.yaml
ageval run examples/datasets/minimal-demo --task terminal-jsonl-agg \
  --profiles profiles.agent-skills.yaml
```
