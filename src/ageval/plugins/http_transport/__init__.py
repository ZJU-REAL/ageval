"""Shared LLM HTTP / SSE / stall / retry / usage transport package.

Adapters import provider-specific helpers from submodules directly; this barrel
exposes only the small cross-plugin surface imported by external callers.
"""

from __future__ import annotations

from ageval.plugins.http_transport.errors import StreamProtocolError
from ageval.plugins.http_transport.sse import SSEDecoder
from ageval.plugins.http_transport.sse_anthropic import MessagesAssembler
from ageval.plugins.http_transport.sse_openai import responses_input_from_messages
from ageval.plugins.http_transport.stall_watch import redact_stream_events, transport_clocks
from ageval.plugins.http_transport.usage import normalize_openai_usage, sum_messages_usage

__all__ = [
    "MessagesAssembler",
    "SSEDecoder",
    "StreamProtocolError",
    "normalize_openai_usage",
    "redact_stream_events",
    "responses_input_from_messages",
    "sum_messages_usage",
    "transport_clocks",
]
