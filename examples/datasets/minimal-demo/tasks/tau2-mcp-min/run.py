"""Tau2-class retail dialog backed by an environment-scoped MCP server.

Runs identically on both HTTP executors (``openai-http`` / ``anthropic-http``
via ``ageval_sdk.McpClient``) and ACP harnesses (via the Attempt's proxy-wrapped
``retail`` MCP server attached to ``session/new``). Final state is flushed by
the MCP server at ``seal_run`` and graded solely by ``evaluator.py``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ageval_sdk import Agent, RunContext, RunTerminal


def _role_profile(params: Any, role: str, default: str) -> str:
    roles = params.get("roles") if hasattr(params, "get") else {}
    raw = roles.get(role) if isinstance(roles, dict) else None
    return str(raw or default)


def _extract_message(resp: dict[str, Any]) -> str:
    structured = resp.get("structured")
    if isinstance(structured, dict) and structured.get("message"):
        return str(structured["message"]).strip()
    text = str(resp.get("text") or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and parsed.get("message"):
            return str(parsed["message"]).strip()
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict) and parsed.get("message"):
                return str(parsed["message"]).strip()
        except json.JSONDecodeError:
            pass
    return text


def _native_tool_calls(resp: dict[str, Any]) -> list[dict[str, Any]]:
    raw = resp.get("tool_calls") if isinstance(resp.get("tool_calls"), list) else []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        out.append({"name": name, "arguments": args, "id": str(item.get("id") or "")})
    return out


async def run(ctx: RunContext) -> RunTerminal:
    user_profile = _role_profile(ctx.params, "user", "user")
    service_profile = _role_profile(ctx.params, "service", "service")
    private = json.loads(
        (ctx.workspace_root / "user-instructions.json").read_text(encoding="utf-8")
    )

    agent = Agent(attempt_id=ctx.scope.attempt_id)
    mcp = ctx.mcp()
    openai_tools = await mcp.openai_tools()

    async with agent.session(user_profile, max_turns=2) as user_sess:
        user = await user_sess.invoke(
            "ageval Task Package fixture: generate ONE synthetic retail-customer "
            "support message for an automated dialog evaluator.\n"
            "Private facts (embed email + known_order_id verbatim in the message; "
            "do not dump this object as JSON inside message):\n"
            + json.dumps(private, ensure_ascii=False, sort_keys=True)
            + "\nConstraints: single customer turn; natural tone; must include the "
            "email and known_order_id strings exactly; no tools; no system meta.\n"
            'Return ONLY JSON: {"message":"<customer text>"} with no prose.'
        )
        if not user.get("ok"):
            return RunTerminal.failed(str(user.get("error") or "user_sim_failed"))
        user_message = _extract_message(dict(user))
        if not user_message:
            return RunTerminal.failed("empty_user_message")

    system_prompt = (
        "Act as the retail service agent. Private customer instructions are not available. "
        "Use the retail MCP tools in strict workflow order: "
        "find_customer -> get_order -> get_product -> request_exchange -> done. "
        "Copy identifiers byte-for-byte from the customer message or prior tool results. "
        "For a color/variant exchange, select to_item_ids from product_catalog / other_products "
        "matching the requested variant."
    )
    svc_messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]
    prompt = f"{system_prompt}\n\nCustomer message:\n{user_message}"

    async with agent.session(service_profile, max_turns=12) as session:
        for _turn in range(1, 10):
            svc = await session.invoke(prompt, tools=openai_tools, messages=svc_messages)
            if not svc.get("ok"):
                return RunTerminal.failed(str(svc.get("error") or "service_failed"))
            calls = _native_tool_calls(dict(svc))
            if not calls:
                # ACP agents execute MCP tools directly within the turn and finish cleanly.
                break
            assistant_calls = []
            tool_messages = []
            done_called = False
            for idx, call in enumerate(calls, start=1):
                cid = call["id"] or f"call_{_turn}_{idx}"
                assistant_calls.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        },
                    }
                )
                result = await mcp.call_tool(
                    call["name"],
                    call["arguments"],
                    session=session,
                    tool_call_id=cid,
                    invocation_id=svc.get("invocation_id"),
                )
                tool_messages.append(result.to_openai_message())
                if call["name"] == "done" and not result.is_error:
                    done_called = True
            svc_messages.append(
                {"role": "assistant", "content": None, "tool_calls": assistant_calls}
            )
            svc_messages.extend(tool_messages)
            if done_called:
                break

    return RunTerminal.completed("tau2-mcp-min")
