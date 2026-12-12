# tau2-mcp-min

Stateful retail exchange task using an environment-scoped MCP server (`retail`) shared across both HTTP (`openai-http` / `anthropic-http`) and ACP executors.

- `data/retail_mcp_server.py` starts during the `environment` phase with zero access to `evaluation/`.
- Both HTTP (`ageval_sdk.McpClient`) and ACP (`session/new` `mcpServers` stdio proxy front-end) route `tools/list` and `tools/call` through the thin MCP recording proxy, emitting uniform redacted `tool_kind: "mcp"` records in `activity.jsonl`.
- At `seal_run`, the MCP server flushes `artifacts/final-state.json` before artifact harvest, and `evaluator.py` grades that artifact against `evaluation/expected.json`.
