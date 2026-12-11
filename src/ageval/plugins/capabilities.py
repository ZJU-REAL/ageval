"""Plugin-backed declaration capability catalog and ACP lock-time helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ageval.config.errors import ConfigError
from ageval.config.profiles import acp_entry_from_profile, plugin_row_options
from ageval.plugins.contrib.acp.registry import (
    AcpRegistryError,
    get_entry,
    load_acp_entries,
    peek_acp_entries,
)


def require_acp_registry() -> None:
    """Load the merged ACP table. A bad home file is one ConfigError, then stop."""
    try:
        load_acp_entries()
    except AcpRegistryError as exc:
        raise ConfigError(exc.error_code, exc.message, location=exc.location) from exc


def referenced_acp_user_entries(
    profiles: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Lock snapshots for home-file entries a profile names. Packaged ids are omitted."""
    ids: set[str] = set()
    for row in profiles:
        if not isinstance(row, Mapping):
            continue
        named = acp_entry_from_profile(row)
        if named:
            ids.add(named)
        oneshot = plugin_row_options(row, "acp-oneshot").get("entry")
        if isinstance(oneshot, str) and oneshot.strip():
            ids.add(oneshot.strip())
    snaps: dict[str, object] = {}
    for entry_id in sorted(ids):
        try:
            desc = get_entry(entry_id)
        except AcpRegistryError as exc:
            raise ConfigError(exc.error_code, exc.message, location=exc.location) from exc
        if desc is None or desc.source != "user":
            continue
        snaps[entry_id] = desc.as_lock_snapshot()
    return snaps or None


class DeclarationCapabilityCatalog:
    """v1 catalog: recognizes declared formats and ACP entry ids."""

    FORMATS: frozenset[str] = frozenset({"ageval.task/1"})

    def supports_format(self, format_id: str) -> bool:
        return format_id in self.FORMATS

    def supports_acp_entry(self, entry_id: str) -> bool:
        table = peek_acp_entries()
        if not table:
            return False
        return entry_id in table

    def ensure_acp_registry(self) -> None:
        require_acp_registry()
