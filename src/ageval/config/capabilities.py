"""Declaration-only capability catalog protocol.

Config asks "is this declaration recognizable?" — never "is the adapter ready?".
Concrete implementations live in ``ageval.plugins.capabilities``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class CapabilityCatalog(Protocol):
    """Read-only catalog used during Config validation."""

    def supports_format(self, format_id: str) -> bool:
        """Return True if the package format id is known to Config."""
        ...

    def supports_acp_entry(self, entry_id: str) -> bool:
        """Return True if the ACP entry id exists in the static entry registry."""
        ...

    def ensure_acp_registry(self) -> None:
        """Validate the merged ACP entry table, raising ConfigError on corruption."""
        ...
