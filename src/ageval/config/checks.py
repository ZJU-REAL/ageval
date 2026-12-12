"""Shared Config validation helpers (single raise site per rule)."""

from __future__ import annotations

from collections.abc import Mapping

from ageval.config.errors import ERROR_INVALID_SCHEMA, ConfigError

_OS_ENV_MARKER = "os.environ"


def reject_env_interpolation(text: str, *, what: str, location: str) -> None:
    """Fail closed when yaml embeds env-style interpolation markers."""
    if "${" in text or _OS_ENV_MARKER in text:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"environment variable interpolation is not allowed in {what}",
            location=location,
        )


def reject_task_env_interpolation(
    doc: Mapping[str, object],
    *,
    what: str = "task.yaml",
) -> None:
    """Reject ``${`` and env-access markers in ``task.yaml`` outside MCP env/headers."""

    err_msg = f"environment variable interpolation is not allowed in {what}"

    def _walk(node: object, *, path: str, allow_env_refs: bool) -> None:
        if isinstance(node, str):
            if _OS_ENV_MARKER in node or (not allow_env_refs and "${" in node):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    err_msg,
                    location=path or what,
                )
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                key_s = str(key)
                child_path = f"{path}/{key_s}"
                if _OS_ENV_MARKER in key_s or "${" in key_s:
                    raise ConfigError(ERROR_INVALID_SCHEMA, err_msg, location=child_path)
                if path == "" and key_s == "mcp_servers" and isinstance(value, list):
                    for idx, item in enumerate(value):
                        item_path = f"/mcp_servers/{idx}"
                        if isinstance(item, Mapping):
                            for mk, mv in item.items():
                                mk_s = str(mk)
                                if _OS_ENV_MARKER in mk_s or "${" in mk_s:
                                    raise ConfigError(
                                        ERROR_INVALID_SCHEMA,
                                        err_msg,
                                        location=f"{item_path}/{mk_s}",
                                    )
                                _walk(
                                    mv,
                                    path=f"{item_path}/{mk_s}",
                                    allow_env_refs=mk_s in {"env", "headers"},
                                )
                        else:
                            _walk(item, path=item_path, allow_env_refs=False)
                else:
                    _walk(value, path=child_path, allow_env_refs=allow_env_refs)
            return
        if isinstance(node, list | tuple):
            for idx, item in enumerate(node):
                _walk(item, path=f"{path}/{idx}", allow_env_refs=False)

    _walk(doc, path="", allow_env_refs=False)


def require_agent_profiles_list(profiles: object) -> list[object]:
    """Return agent_profiles when it is a list; raise otherwise."""
    if not isinstance(profiles, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA, "agent_profiles must be a list", location="/agent_profiles"
        )
    return profiles
