"""Unix-socket server and client exports for ParentAgentService.

Implementation lives in ``ageval.runtime.rpc_transport``. Kept here as a thin
re-export for external callers in ``ageval.application``.
"""

from __future__ import annotations

from ageval.runtime.rpc_transport import AgentServiceServer, agent_service_client_call

__all__ = ["AgentServiceServer", "agent_service_client_call"]
