# ageval_sdk public surface (shipped)

Package: `ageval_sdk` (see `src/ageval_sdk/`, same distribution as `ageval`).

## Types

| Symbol | Role |
| --- | --- |
| `RunContext` | `params`, `scope`, `workspace_root`, `artifact_dir`, `dataset_root`, `task_root`, `agent`, `publish_json` / `publish_file` / `publish_tree`, `mcp()` |
| `RunScope` | attempt/trial/run identity (parent-owned) |
| `Agent` | factory for sessions bound to attempt |
| `AgentSession` | `open` / `invoke` / `close` via parent socket |
| `McpClient` | async client (`ctx.mcp()`) bound to the Attempt's parent MCP recording proxy (`list_tools`, `openai_tools`, `anthropic_tools`, `call_tool`) |
| `McpToolResult` | frozen result of one MCP `tools/call` (`server`, `tool_name`, `tool_call_id`, `content`, `is_error`, `structured_content`, `raw_output`, `.to_openai_message()`, `.to_anthropic_block()`) |
| `mcp_tools_for_openai` / `mcp_tools_for_anthropic` | convert MCP `tools/list` dicts into OpenAI function tool definitions (`tools=` for `openai-http` / `anthropic-http`) or Anthropic Messages tool definitions |
| `format_openai_tool_message` / `format_anthropic_tool_result` | format an `McpToolResult` as an OpenAI `role: "tool"` message or an Anthropic `tool_result` content block |
| `Tool` / `ToolSet` | local tools |
| `AllowList` / `CallLimit` | soft local guards |
| `RunTerminal` | completed / failed |
| `ScriptError` | `ScriptError(title, message)` from `run.py` or `evaluator.py` when the script cannot continue. `title` is a stable label; `message` is this occurrence. An Agent that fell short is `RunTerminal.failed` or evaluator FAIL |
| `bounded_gather` / `collect_results` / `first_success` | workflow helpers. `bounded_gather(aws, *, limit, timeout=None)` keeps input order; a child exception stays in that slot; `timeout` leaves `TimeoutError` in unfinished slots. `first_success(aws, *, limit=None, accept=None)` returns the first result with no exception that passes `accept`. No `accept` means the first returned value. Race an invoke with `accept=lambda reply: reply.get("ok") is True`. These limits cannot raise `limits.agent_concurrency`. |
| `evaluation_check` | optional `checks` row for the evaluator return. `evaluation_check(id, *, title, status, score, script, environment, exit_code, stdout, stderr, exec_result)` — `id` required; `exec_result` fills exit/stdout/stderr when those kwargs are omitted |

## AgentSession.invoke return keys (parent path)

Includes `ok`, `error`, `text`, `structured`, `provider_session_handle`, `invocation_id`, `evidence_relative`, and `tool_calls` (list of `{id, name, arguments}`; empty when the turn is text-only).

Optional invoke kwargs: `tools` (OpenAI-style catalog) and `messages` (chat history). Omit both for prompt-only invoke. Profile / workspace / executor overrides stay rejected. ACP ignores the catalog.

## Environment-scoped MCP (`ctx.mcp()`)

Tasks declaring `mcp_servers` in `task.yaml` use `ctx.mcp()` to drive recorded MCP tool calls over the parent Agent Service socket (zero `ageval` imports):

```python
mcp = ctx.mcp()
tools = await mcp.openai_tools()  # or mcp.anthropic_tools() / mcp.list_tools(server=...)
reply = await session.invoke(prompt, tools=tools, messages=messages)
for call in reply.get("tool_calls") or []:
    res = await mcp.call_tool(
        call["name"],
        call["arguments"],
        session=session,
        tool_call_id=call["id"],
        invocation_id=reply.get("invocation_id"),
    )
    messages.append(res.to_openai_message())  # or format_openai_tool_message(res)
```

- `call_tool(..., server=None)` resolves the owning server from cached `list_tools()` metadata (auto-fetching once if needed; raises `KeyError` if unknown).
- Passing `session` and `invocation_id` links the recorded MCP call to that turn in `trajectory.jsonl` and enables deterministic `ageval replay`.
- On ACP harnesses, declared MCP servers are attached directly to `session/new` via the Attempt's proxy, so `reply["tool_calls"]` is empty once the agent finishes its turn.

## Offline

When `AGEVAL_OFFLINE_AGENT=1`, invoke fails immediately (`offline_forced`) — never stub PASS on public paths.

## Evaluator (optional)

`evaluator.py` may construct `Agent(attempt_id=…)` or use injected `inputs["agent"]` when `AGEVAL_AGENT_SERVICE_SOCK` is set. Same `Agent.session(profile_id).invoke` as `run.py`. Evaluate-phase turns fold to `evaluation/observation.jsonl` (omit `user`). Optional `checks` on the return persist as `evaluation/checks.json`. Bind still reads only `{status, score, metrics}`.

```python
from ageval_sdk import evaluation_check

return {
    "status": "PASS",
    "score": 1.0,
    "metrics": {},
    "checks": [
        evaluation_check(
            "audit",
            title="schema audit",
            status="PASS" if audit.exit_code == 0 else "FAIL",
            script="evaluation/audit.py",
            environment="audit",
            exec_result=audit,
        ),
    ],
}
```

Omit `checks` → no `evaluation/checks.json`. A FAIL row with a PASS return is legal. `script` is a dataset locator (member-relative or `tasks/<id>/…`); parent does not copy the script into the archive.

