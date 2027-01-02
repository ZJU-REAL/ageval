---
name: ageval-sdk-harness
description: >
  Write dataset run.py with ageval_sdk (RunContext, Agent/AgentSession, McpClient,
  ToolSet, RunTerminal, publish). Use for task run.py, sessions, MCP tool loops,
  tool guards, optional evaluator.py LLM-as-judge. Triggers: AgentSession, McpClient,
  ctx.mcp, RunTerminal, ScriptError, ctx.publish_json, write run.py, evaluator.py.
  SDK never decides PASS or holds host credentials.
---

# SDK / run.py

```python
from ageval_sdk import RunContext, RunTerminal


async def run(ctx: RunContext) -> RunTerminal:
    async with ctx.agent.session("solver", max_turns=1) as session:
        reply = await session.invoke(ctx.params["instruction"])
    ctx.publish_json("reply", {"ok": bool(reply.get("ok")), "text": reply.get("text") or ""})
    if not reply.get("ok"):
        return RunTerminal.failed(str(reply.get("error") or "invoke_failed"))
    return RunTerminal.completed("ok")
```

For tasks that declare `mcp_servers` in `task.yaml`, call `mcp = ctx.mcp()` to obtain an `McpClient` bound to the Attempt's parent recording proxy: fetch tool schemas with `await mcp.openai_tools()` / `await mcp.anthropic_tools()` and execute model tool calls with `await mcp.call_tool(..., session=session, tool_call_id=..., invocation_id=...)`. On ACP harnesses, the proxy-wrapped MCP servers are attached automatically to `session/new` and executed inside the turn.

Default `evaluator.py` is a script: read artifacts + gold, return `{status, score, metrics}`. Optional extra key `checks` (use `evaluation_check(...)`) — parent writes `evaluation/checks.json`; bind ignores it. Optional LLM-as-judge: after gold is uploaded, `Agent.session(<role>).invoke` on a role declared in the same `profiles.yaml`. Parent injects `inputs["agent"]` when the socket is projected (`environment: local`). Still return `{status, score, metrics}`. `invoke` kwargs must not override `profile_id` / executor.

| May | Must not |
| --- | --- |
| Open sessions, call `ctx.mcp()`, tools, publish | Decide PASS |
| Use `ctx.params` | Re-read lock or secrets |
| Return completed/failed | Override Core `limits` |
| Raise `ScriptError` when the script cannot continue | Use `ScriptError` for an Agent that fell short |
| Evaluator `Agent.session` after gold | Bind PASS from judge prose / observation.jsonl |

The Agent fell short: return `RunTerminal.failed` from `run.py`, or `{"status": "FAIL", ...}` from `evaluator.py`. The script, the dataset, or scoring itself cannot continue:

```python
from ageval_sdk import ScriptError

raise ScriptError(title="Judge response empty", message="judge returned no text")
```

`title` is the same label on every occurrence. Variable detail goes in `message`. The same class is raised from either script. The phase is whichever worker caught it.

API: [references/api.md](references/api.md). Antipatterns: [references/antipatterns.md](references/antipatterns.md).
