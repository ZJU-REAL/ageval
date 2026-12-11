"""Miniswe HTTP mapping for the core ``ModelSpec``."""

from __future__ import annotations

from typing import Any

from ageval.model import (
    API_CHAT,
    API_MESSAGES,
    API_RESPONSES,
    ModelConfigError,
    ModelSpec,
    resolve_model,
)
from ageval.model.wire import chat_body, messages_body, responses_body
from ageval.plugins.http_transport import transport_clocks as _transport_clocks

DEFAULT_MODEL_ID = "openai/gpt-4o-mini"

__all__ = [
    "API_CHAT",
    "API_MESSAGES",
    "API_RESPONSES",
    "DEFAULT_MODEL_ID",
    "ModelConfigError",
    "ModelSpec",
    "resolve_model",
    "transport_clocks",
    "wire_body",
]


def transport_clocks(spec: ModelSpec) -> tuple[float, float]:
    """``(http_timeout, watchdog)`` from the shared clock table."""
    return _transport_clocks(spec, prefix="miniswe")


def wire_body(spec: ModelSpec) -> dict[str, Any]:
    """Body fields taken from the spec. Unset effort and timeout are absent."""
    if spec.api == API_CHAT:
        return chat_body(spec)
    if spec.api == API_RESPONSES:
        return responses_body(spec)
    if spec.api == API_MESSAGES:
        return messages_body(spec)
    raise ModelConfigError(f"miniswe_api_invalid:{spec.api!r}")
