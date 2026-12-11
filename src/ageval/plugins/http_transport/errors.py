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
_SSE_DUMP_SUBDIR = "miniswe-sse-failures"


class StreamProtocolError(ValueError):
    """A stream cannot be interpreted as one complete model turn.

    ``details`` carries provider-reported error type/code/message when the
    failure is upstream rather than a local parse error.
    """

    def __init__(
        self,
        kind: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind = kind
        self.details: dict[str, object] | None = dict(details) if details else None


def redact_provider_text(
    value: Any,
    *,
    limit: int = 2000,
    sentinels: Iterable[str] = (),
) -> str | None:
    """Credential and URL redaction for provider-reported error detail."""
    if not isinstance(value, str) or not value:
        return None
    extra = [s for s in sentinels if isinstance(s, str) and len(s) >= 8]
    text = redact_text(value, extra_sentinels=extra) if extra else redact_text(value)
    redacted = _URL_PATTERN.sub("[REDACTED:url]", text)
    return redacted[:limit]


def sanitize_code(value: Any) -> str:
    """Provider error code without arbitrary message text."""
    if not isinstance(value, str):
        return "unknown"
    cleaned = "".join(char for char in value if char.isalnum() or char in "._-")
    return cleaned[:64] or "unknown"


def provider_error_details(
    payload: Mapping[str, Any],
    *,
    terminal: str | None = None,
    sentinels: Iterable[str] = (),
    message_limit: int = 2000,
    include_origin: bool = True,
    sanitize_codes: bool = True,
) -> dict[str, object]:
    """Bounded allowlist of redacted fields from a provider error object."""
    nested = payload.get("error")
    sources: list[Mapping[str, Any]] = [payload]
    if isinstance(nested, Mapping):
        sources.insert(0, nested)

    details: dict[str, object] = {}
    if include_origin:
        details["origin"] = "upstream"
    if terminal is not None:
        details["terminal"] = terminal

    fields: tuple[tuple[str, int], ...] = (
        ("type", 128),
        ("code", 128),
        ("status_code", 64),
        ("request_id", 256),
        ("message", message_limit),
    )
    for key, limit in fields:
        for source in sources:
            raw = source.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            if key == "status_code":
                if isinstance(raw, int):
                    details[key] = raw
                    break
                if isinstance(raw, str) and raw.strip().isdigit():
                    details[key] = int(raw.strip())
                    break
                continue
            if key in {"type", "code"} and isinstance(raw, int):
                details[key] = sanitize_code(str(raw)) if sanitize_codes else raw
                break
            if key == "request_id" and isinstance(raw, int):
                details[key] = str(raw)
                break
            value = redact_provider_text(raw, limit=limit, sentinels=sentinels)
            if value is not None:
                details[key] = (
                    sanitize_code(value) if (sanitize_codes and key in {"type", "code"}) else value
                )
                break

    if not details and isinstance(nested, str) and nested:
        redacted = redact_provider_text(nested, limit=message_limit, sentinels=sentinels)
        if redacted:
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
    if "status_code" not in details:
        details["status_code"] = status_code
    return details


def stream_error_details(
    obj: Mapping[str, Any], *, sentinels: Iterable[str] = ()
) -> dict[str, str | int]:
    """Allowlisted, redacted fields of an in-stream (or 200-body) error object."""
    nested = obj.get("error")
    sources: list[Mapping[str, Any]] = []
    if isinstance(nested, Mapping):
        sources.append(nested)
    sources.append(obj)
    details: dict[str, str | int] = {}
    for key, limit in (("type", 128), ("code", 128), ("status_code", 16), ("message", 500)):
        for source in sources:
            raw = source.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            if isinstance(raw, int):
                details[key] = raw
                break
            if isinstance(raw, str) and raw:
                details[key] = redact_provider_text(raw, limit=limit, sentinels=sentinels) or ""
                break
    if not details and isinstance(nested, str) and nested:
        details["message"] = redact_provider_text(nested, limit=500, sentinels=sentinels) or ""
    return details


def is_stream_error_chunk(obj: Mapping[str, Any], event: str | None = None) -> bool:
    """True for an SSE frame reporting an upstream error instead of a delta."""
    return bool(obj.get("error")) or event == "error" or obj.get("type") == "error"


def _error_status(details: Mapping[str, Any]) -> int | None:
    for key in ("status_code", "code"):
        raw = details.get(key)
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str) and raw.strip().isdigit():
            return int(raw.strip())
    return None


def raise_for_http_status(
    prefix: str,
    status: int | None,
    body: str,
    *,
    cause: BaseException | None = None,
) -> NoReturn:
    """Raise ``ModelConfigError`` for non-retryable 4xx, else ``TransportStall``."""
    code = status if status is not None else "?"
    message = f"{prefix}_{code}:{body}"
    if (
        status is not None
        and http_status_is_config_error(status)
        and not http_body_is_transient_unavailable(body)
    ):
        raise ModelConfigError(message) from cause
    raise TransportStall(message, kind="http") from cause


def raise_stream_error(
    prefix: str,
    obj: Mapping[str, Any],
    *,
    sentinels: Iterable[str] = (),
) -> NoReturn:
    """Classify an upstream error frame like an HTTP rejection."""
    details = stream_error_details(obj, sentinels=sentinels)
    message = f"{prefix}:{json.dumps(details, ensure_ascii=False, sort_keys=True)}"
    status = _error_status(details)
    if (
        status is not None
        and http_status_is_config_error(status)
        and not http_body_is_transient_unavailable(message)
    ):
        raise ModelConfigError(message)
    raise TransportStall(message, kind="upstream_stream_error")


def raise_protocol_error(message: str, exc: BaseException | None = None) -> NoReturn:
    """Raise ``ProtocolError(message, kind="bad_json")`` with optional cause."""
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
    subdir: str = _SSE_DUMP_SUBDIR,
) -> None:
    """Write the redacted tail of a failed SSE body under ``dump_dir``. Best effort."""
    if not dump_dir:
        return
    try:
        root = Path(dump_dir) / subdir
        root.mkdir(parents=True, exist_ok=True)
        if sum(1 for _ in root.glob("*.sse.txt")) >= _SSE_DUMP_MAX_FILES:
            return
        raw_text = "\n".join(str(line) for line in lines)
        text = redact_provider_text(raw_text, limit=1 << 30, sentinels=sentinels) or ""
        encoded = text.encode("utf-8", "replace")
        if len(encoded) > _SSE_DUMP_MAX_BYTES:
            encoded = encoded[-_SSE_DUMP_MAX_BYTES:]
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in reason)[:64]
        stamp = f"{time.time():.6f}".replace(".", "_")
        path = root / f"{stamp}-{safe}.sse.txt"
        path.write_bytes(encoded + b"\n")
    except (OSError, ValueError, TypeError):
        return


__all__ = [
    "StreamProtocolError",
    "dump_failed_stream",
    "is_stream_error_chunk",
    "provider_error_details",
    "provider_error_from_body",
    "raise_for_http_status",
    "raise_protocol_error",
    "raise_stream_error",
    "redact_provider_text",
    "sanitize_code",
    "stream_error_details",
]
