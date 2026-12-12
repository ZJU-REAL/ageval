#!/usr/bin/env python3
"""Stateful retail MCP stdio server (stdlib-only, zero ageval imports).

Runs inside the Attempt workspace during ``environment`` and ``run`` with zero
access to ``evaluation/``. Persists ``artifacts/final-state.json`` on state
changes and cleanly flushes on stdin EOF or ``SIGTERM`` at ``seal_run``.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path

WORKFLOW_PREFIX = (
    "find_customer",
    "get_order",
    "get_product",
    "request_exchange",
)

TOOLS: list[dict[str, object]] = [
    {
        "name": "find_customer",
        "description": "Find a customer by email.",
        "inputSchema": {
            "type": "object",
            "properties": {"email": {"type": "string"}},
            "required": ["email"],
        },
    },
    {
        "name": "get_order",
        "description": "Get an order by id; includes line_items and product_catalog.",
        "inputSchema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "get_product",
        "description": "Get a product by item_id; includes other_products for variants.",
        "inputSchema": {
            "type": "object",
            "properties": {"item_id": {"type": "string"}},
            "required": ["item_id"],
        },
    },
    {
        "name": "request_exchange",
        "description": "Exchange items on a delivered order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "from_item_ids": {"type": "array", "items": {"type": "string"}},
                "to_item_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["order_id", "from_item_ids", "to_item_ids"],
        },
    },
    {
        "name": "done",
        "description": "End the service dialog after the exchange is requested.",
        "inputSchema": {
            "type": "object",
            "properties": {"note": {"type": "string"}},
        },
    },
]


class RetailState:
    def __init__(self, workdir: Path, state_out: Path) -> None:
        self._workdir = workdir
        self._state_out = state_out
        initial = workdir / "initial_state.json"
        self.state: dict[str, object] = json.loads(initial.read_text(encoding="utf-8"))
        self.tools_used: list[str] = []
        self.order_denied_count = 0
        self.tool_calls = 0

    def _workflow_allows(self, tool_name: str) -> bool:
        if tool_name == "done":
            return "request_exchange" in self.tools_used
        if tool_name not in WORKFLOW_PREFIX:
            return False
        idx = WORKFLOW_PREFIX.index(tool_name)
        return all(prev in self.tools_used for prev in WORKFLOW_PREFIX[:idx])

    def call(self, name: str, args: dict[str, object]) -> tuple[dict[str, object], bool]:
        self.tool_calls += 1
        if not self._workflow_allows(name):
            self.order_denied_count += 1
            return (
                {
                    "ok": False,
                    "error": "workflow_order_denied",
                    "required_prefix": list(WORKFLOW_PREFIX),
                    "tools_used": list(self.tools_used),
                },
                True,
            )
        result = self._dispatch(name, args)
        if result.get("ok") is True and name not in self.tools_used:
            self.tools_used.append(name)
        self.flush()
        return result, not bool(result.get("ok"))

    def _dispatch(self, name: str, args: dict[str, object]) -> dict[str, object]:
        if name == "find_customer":
            email = str(args.get("email") or "")
            customers = self.state.get("customers")
            if isinstance(customers, dict):
                for cid, cust in customers.items():
                    if isinstance(cust, dict) and cust.get("email") == email:
                        return {"ok": True, "customer_id": cid, "customer": cust}
            return {"ok": False, "error": "not_found"}

        if name == "get_order":
            oid = str(args.get("order_id") or "")
            orders = self.state.get("orders")
            order = orders.get(oid) if isinstance(orders, dict) else None
            if not isinstance(order, dict):
                return {"ok": False, "error": "not_found"}
            products = self.state.get("products")
            prod_map = products if isinstance(products, dict) else {}
            line_items = []
            for iid in order.get("item_ids") or []:
                meta = prod_map.get(str(iid))
                line_items.append({"item_id": str(iid), **(meta if isinstance(meta, dict) else {})})
            catalog = {str(k): v for k, v in prod_map.items() if isinstance(v, dict)}
            return {
                "ok": True,
                "order_id": oid,
                "order": order,
                "line_items": line_items,
                "product_catalog": catalog,
            }

        if name == "get_product":
            pid = str(args.get("item_id") or "")
            products = self.state.get("products")
            prod_map = products if isinstance(products, dict) else {}
            prod = prod_map.get(pid)
            if not isinstance(prod, dict):
                return {"ok": False, "error": "not_found"}
            siblings = {
                str(k): v for k, v in prod_map.items() if isinstance(v, dict) and str(k) != pid
            }
            return {"ok": True, "item_id": pid, "product": prod, "other_products": siblings}

        if name == "request_exchange":
            oid = str(args.get("order_id") or "")
            frm = args.get("from_item_ids") or []
            to = args.get("to_item_ids") or []
            if not isinstance(frm, list) or not isinstance(to, list) or not frm or not to:
                return {"ok": False, "error": "bad_args"}
            orders = self.state.get("orders")
            order = orders.get(oid) if isinstance(orders, dict) else None
            if not isinstance(order, dict):
                return {"ok": False, "error": "order_not_found"}
            if str(order.get("status") or "") != "delivered":
                return {"ok": False, "error": "order_not_delivered"}
            items = [str(x) for x in (order.get("item_ids") or [])]
            for x in frm:
                if str(x) not in items:
                    return {"ok": False, "error": f"item_not_in_order:{x}"}
            products = self.state.get("products")
            prod_map = products if isinstance(products, dict) else {}
            for t in to:
                if str(t) not in prod_map:
                    return {"ok": False, "error": f"unknown_target_product:{t}"}
            frm_set = {str(x) for x in frm}
            order["item_ids"] = [i for i in items if i not in frm_set] + [str(t) for t in to]
            order["status"] = "exchange_requested"
            rec = {
                "order_id": oid,
                "from_item_ids": [str(x) for x in frm],
                "to_item_ids": [str(t) for t in to],
            }
            exchanges = self.state.setdefault("exchanges", [])
            if isinstance(exchanges, list):
                exchanges.append(rec)
            return {"ok": True, "exchange": rec, "order": order}

        if name == "done":
            return {"ok": True, "done": True, "note": args.get("note")}

        return {"ok": False, "error": f"unknown_tool:{name}"}

    def flush(self) -> None:
        exchanges = self.state.get("exchanges")
        ex_list = exchanges if isinstance(exchanges, list) else []
        last_ex = ex_list[-1] if ex_list and isinstance(ex_list[-1], dict) else {}
        payload = {
            "order_id": last_ex.get("order_id"),
            "exchange_completed": bool(ex_list),
            "from_item_ids": last_ex.get("from_item_ids") or [],
            "to_item_ids": last_ex.get("to_item_ids") or [],
            "orders": self.state.get("orders"),
            "exchanges": ex_list,
            "tools_used": list(self.tools_used),
            "order_denied_count": self.order_denied_count,
            "tool_calls": self.tool_calls,
            "provider_session_handle": None,
        }
        self._state_out.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_out.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self._state_out)


def main() -> int:
    workdir = Path.cwd()
    rel_out = os.environ.get("RETAIL_STATE_PATH", "artifacts/final-state.json")
    state_out = Path(rel_out) if Path(rel_out).is_absolute() else workdir / rel_out
    retail = RetailState(workdir, state_out)

    def _on_term(_sig: int, _frame: object) -> None:
        retail.flush()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_term)
    try:
        while True:
            raw_line = sys.stdin.readline()
            if not raw_line:
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            msg_id = msg.get("id")
            method = str(msg.get("method") or "")
            if msg_id is None:
                continue
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "initialize":
                result: dict[str, object] = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "retail", "version": "1.0.0"},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                raw_args = params.get("arguments")
                tool_args = raw_args if isinstance(raw_args, dict) else {}
                data, is_err = retail.call(tool_name, tool_args)
                result = {
                    "isError": is_err,
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                }
            else:
                sys.stdout.write(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": msg_id,
                            "error": {"code": -32601, "message": f"unknown method: {method}"},
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
                continue
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=False)
                + "\n"
            )
            sys.stdout.flush()
    finally:
        retail.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
