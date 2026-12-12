#!/usr/bin/env python3
"""Stdlib-only MCP stdio front-end shim for ACP agents.

Spawned by ACP agents as an ``McpServerStdio`` process. Forwards standard MCP
NDJSON JSON-RPC lines over stdin/stdout to the parent's ``McpRecordingProxy``
via either a Unix domain socket (local host) or an atomic file mailbox inside
``ENV_STATE_DIR`` (isolated containers / Docker under ``egress: llm``).

Must remain 100% stdlib-only with zero ``ageval`` imports and no secrets on
disk or in process arguments.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import socket
import struct
import sys
import time
import uuid
from pathlib import Path

_MAX_FRAME_BYTES = 16_000_000


def _read_exact(conn: socket.socket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = conn.recv(size - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def _call_socket(sock_path: str, envelope: dict[str, object]) -> dict[str, object]:
    raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        conn.connect(sock_path)
        conn.sendall(struct.pack("!I", len(raw)) + raw)
        hdr = _read_exact(conn, 4)
        (length,) = struct.unpack("!I", hdr)
        if length > _MAX_FRAME_BYTES:
            raise ValueError
        body = _read_exact(conn, length)
        decoded = json.loads(body.decode("utf-8"))
        return decoded if isinstance(decoded, dict) else {}
    finally:
        conn.close()


def _call_rpc_dir(rpc_dir: Path, envelope: dict[str, object]) -> dict[str, object]:
    req_id = uuid.uuid4().hex
    tmp_path = rpc_dir / f".req_{req_id}.tmp"
    req_path = rpc_dir / f"req_{req_id}.json"
    resp_path = rpc_dir / f"resp_{req_id}.json"
    payload = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    tmp_path.write_text(payload, encoding="utf-8")
    with contextlib.suppress(OSError):
        tmp_path.chmod(0o666)
    tmp_path.replace(req_path)
    deadline = time.monotonic() + 300.0
    while time.monotonic() < deadline:
        if resp_path.is_file():
            try:
                text = resp_path.read_text(encoding="utf-8")
            except OSError:
                time.sleep(0.01)
                continue
            with contextlib.suppress(OSError):
                resp_path.unlink(missing_ok=True)
            decoded = json.loads(text)
            return decoded if isinstance(decoded, dict) else {}
        time.sleep(0.01)
    raise TimeoutError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ageval-mcp-shim")
    parser.add_argument("--server", required=True)
    parser.add_argument("--socket", default="")
    parser.add_argument("--rpc-dir", default="")
    args = parser.parse_args(argv)
    sock_path = str(args.socket or "").strip()
    rpc_dir_s = str(args.rpc_dir or "").strip()
    if not sock_path and not rpc_dir_s:
        sys.stderr.write("ageval-mcp-shim: --socket or --rpc-dir is required\n")
        return 2
    rpc_dir = Path(rpc_dir_s) if rpc_dir_s else None

    while True:
        raw_line = sys.stdin.buffer.readline()
        if not raw_line:
            break
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            frame = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(frame, dict):
            continue
        envelope: dict[str, object] = {"server": args.server, "frame": frame}
        try:
            if sock_path:
                reply = _call_socket(sock_path, envelope)
            else:
                assert rpc_dir is not None
                reply = _call_rpc_dir(rpc_dir, envelope)
        except Exception as exc:  # noqa: BLE001 — wire boundary
            msg_id = frame.get("id")
            if msg_id is not None:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32000, "message": str(exc)},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            continue
        response = reply.get("response")
        if isinstance(response, dict):
            sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
