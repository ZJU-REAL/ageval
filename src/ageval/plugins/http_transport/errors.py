"""Shared HTTP / SSE error redaction, classification, and failure-dump helpers."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NoReturn

from ageval.evidence.redaction import redact_text
from ageval.model.errors import (
    ModelConfigError,
    ProtocolError,
    TransportStall,
    http_body_is_transient_unavailable,
    http_status_is_config_error,
)

_URL_PATTERN = re.compile(r"(?i)\bhttps?://[^\s\"'<>]+")
_SSE_DUMP_MAX_BYTES = 64 * 1024
_SSE_DUMP_MAX_FILES = 50


class StreamProtocolError(ValueError):
    """A stream cannot be interpreted as one complete model turn."""

    def __init__(self, kind: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.details: dict[str, object] | None = dict(details) if details else None


def _coerce_status_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    return int(raw.strip()) if isinstance(raw, str) and raw.strip().isdigit() else None


def redact_provider_text(
    value: Any, *, limit: int = 2000, sentinels: Iterable[str] = ()
) -> str | None:
    """Credential and URL redaction for provider-reported error detail."""
    if not isinstance(value, str) or not value:
        return None
    extra = [s for s in sentinels if isinstance(s, str) and len(s) >= 8]
    text = redact_text(value, extra_sentinels=extra) if extra else redact_text(value)
    return _URL_PATTERN.sub("[REDACTED:url]", text)[:limit]


def sanitize_code(value: Any) -> str:
    """Provider error code without arbitrary message text."""
    if not isinstance(value, str):
        return "unknown"
    return "".join(c for c in value if c.isalnum() or c in "._-")[:64] or "unknown"


def provider_error_details(
    payload: Mapping[str, Any],
    *,
    terminal: str | None = None,
    sentinels: Iterable[str] = (),
    message_limit: int = 2000,
    include_origin: bool = True,
    sanitize_codes: bool = True,
    include_request_id: bool = True,
) -> dict[str, object]:
    """Bounded allowlist of redacted fields from a provider error object."""
    nested = payload.get("error")
    sources: list[Mapping[str, Any]] = (
        [nested, payload] if isinstance(nested, Mapping) else [payload]
    )
    details: dict[str, object] = {}
    if include_origin:
        details["origin"] = "upstream"
    if terminal is not None:
        details["terminal"] = terminal
    fields = [
        ("type", 128),
        ("code", 128),
        ("status_code", 64),
        *(("request_id", 256),) * include_request_id,
        ("message", message_limit),
    ]
    for key, limit in fields:
        for source in sources:
            raw = source.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            if key == "status_code":
                if (parsed := _coerce_status_int(raw)) is not None:
                    details[key] = parsed
                    break
            elif key in {"type", "code"} and isinstance(raw, int):
                details[key] = sanitize_code(str(raw)) if sanitize_codes else raw
                break
            elif key == "request_id" and isinstance(raw, int):
                details[key] = str(raw)
                break
            elif (val := redact_provider_text(raw, limit=limit, sentinels=sentinels)) is not None:
                details[key] = (
                    sanitize_code(val) if (sanitize_codes and key in {"type", "code"}) else val
                )
                break
    if (
        not details
        and isinstance(nested, str)
        and nested
        and (redacted := redact_provider_text(nested, limit=message_limit, sentinels=sentinels))
    ):
        details["message"] = redacted
    return details


def provider_error_from_body(
    body: Any,
    *,
    status_code: int,
    terminal: str = "http_rejection",
    sentinels: Iterable[str] = (),
) -> dict[str, object]:
    """HTTP rejection body mapped onto the bounded provider error allowlist."""
    payload: Mapping[str, Any] = {}
    if isinstance(body, Mapping):
        payload = body
    elif isinstance(body, str) and body.strip():
        try:
            loaded = json.loads(body)
        except json.JSONDecodeError:
            loaded = None
        if isinstance(loaded, Mapping):
            payload = loaded
    details = provider_error_details(payload, terminal=terminal, sentinels=sentinels)
    details["origin"] = "http"
    details.setdefault("status_code", status_code)
    return details


def is_stream_error_chunk(obj: Mapping[str, Any], event: str | None = None) -> bool:
    return bool(obj.get("error")) or event == "error" or obj.get("type") == "error"


def _raise_classified(
    message: str,
    status: int | None,
    *,
    probe: str,
    stall_kind: str,
    cause: BaseException | None = None,
) -> NoReturn:
    if (
        status is not None
        and http_status_is_config_error(status)
        and not http_body_is_transient_unavailable(probe)
    ):
        raise ModelConfigError(message) from cause
    raise TransportStall(message, kind=stall_kind) from cause


def raise_for_http_status(
    prefix: str, status: int | None, body: str, *, cause: BaseException | None = None
) -> NoReturn:
    """Raise ``ModelConfigError`` for non-retryable 4xx, else ``TransportStall``."""
    code = status if status is not None else "?"
    _raise_classified(f"{prefix}_{code}:{body}", status, probe=body, stall_kind="http", cause=cause)


def raise_stream_error(
    prefix: str, obj: Mapping[str, Any], *, sentinels: Iterable[str] = ()
) -> NoReturn:
    """Classify an upstream error frame like an HTTP rejection."""
    details = provider_error_details(
        obj,
        sentinels=sentinels,
        message_limit=500,
        include_origin=False,
        sanitize_codes=False,
        include_request_id=False,
    )
    message = f"{prefix}:{json.dumps(details, ensure_ascii=False, sort_keys=True)}"
    status = _coerce_status_int(details.get("status_code")) or _coerce_status_int(
        details.get("code")
    )
    _raise_classified(message, status, probe=message, stall_kind="upstream_stream_error")


def raise_protocol_error(message: str, exc: BaseException | None = None) -> NoReturn:
    error = ProtocolError(message, kind="bad_json")
    if exc is None:
        raise error
    raise error from exc


def dump_failed_stream(
    dump_dir: str | None,
    reason: str,
    lines: Iterable[str],
    *,
    sentinels: Iterable[str] = (),
    subdir: str = "miniswe-sse-failures",
) -> None:
    """Write the redacted tail of a failed SSE body under ``dump_dir``. Best effort."""
    if not dump_dir:
        return
    try:
        root = Path(dump_dir) / subdir
        root.mkdir(parents=True, exist_ok=True)
        if sum(1 for _ in root.glob("*.sse.txt")) >= _SSE_DUMP_MAX_FILES:
            return
        raw = "\n".join(str(line) for line in lines)
        text = redact_provider_text(raw, limit=1 << 30, sentinels=sentinels) or ""
        encoded = text.encode("utf-8", "replace")[-_SSE_DUMP_MAX_BYTES:]
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in reason)[:64]
        stamp = f"{time.time():.6f}".replace(".", "_")
        (root / f"{stamp}-{safe}.sse.txt").write_bytes(encoded + b"\n")
    except (OSError, ValueError, TypeError):
        return
