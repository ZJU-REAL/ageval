"""Validation and normalization for environment-scoped ``mcp_servers``."""

from __future__ import annotations

import copy
import ipaddress
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

import yaml

from ageval.config.env_refs import extract_env_refs, is_http_url, is_locator_name
from ageval.config.errors import (
    ERROR_INVALID_OVERRIDE,
    ERROR_INVALID_SCHEMA,
    ConfigError,
)
from ageval.config.schema_types import McpServerDict, McpServerSpec

ALLOWED_MCP_KEYS = frozenset(
    {
        "name",
        "transport",
        "command",
        "args",
        "url",
        "env",
        "headers",
        "version",
        "digest",
        "image",
        "resettable",
        "direct",
    }
)
MCP_TRANSPORTS = frozenset({"stdio", "http", "sse"})

_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SECRET_KEY_PARTS = (
    "secret",
    "token",
    "password",
    "passwd",
    "credential",
    "api_key",
    "apikey",
    "api-key",
    "authorization",
    "cookie",
    "auth",
)
_PLAINTEXT_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"),
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"(?i)xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://[^:\s/]+:[^@\s]+@"),
    re.compile(r"(?i)(?:api[_-]?key|secret|token|password|passwd|credential)\s*[:=]\s*\S+"),
)


def is_loopback_host(hostname: str) -> bool:
    """True when *hostname* addresses container/host loopback."""
    host = hostname.strip().lower().rstrip(".")
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_compose_internal_host(hostname: str) -> bool:
    """True for single-label compose service DNS names and ``.internal``/``.local`` hosts."""
    host = hostname.strip().lower().rstrip(".")
    if not host or is_loopback_host(host):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    if "." not in host:
        return True
    return host.endswith((".internal", ".local"))


def is_box_local_mcp_url(url: str) -> bool:
    """True when an MCP HTTP/SSE URL targets loopback or compose-internal DNS."""
    parsed = urlsplit(url.strip())
    host = parsed.hostname or ""
    return is_loopback_host(host) or is_compose_internal_host(host)


def _is_secret_key_name(key: str) -> bool:
    lowered = key.strip().lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _strip_env_refs(value: str, refs: tuple[str, ...]) -> str:
    stripped = value
    for name in refs:
        stripped = stripped.replace("${" + name + "}", "")
    return stripped


def _reject_plaintext_secret(value: str, *, key: str | None, location: str) -> None:
    refs = extract_env_refs(value, location=location)
    remainder = _strip_env_refs(value, refs).strip()
    if key is not None and _is_secret_key_name(key) and not refs:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"{key!r} must use a ${{ENV_NAME}} locator; plaintext secrets are rejected",
            location=location,
        )
    if key is not None and _is_secret_key_name(key) and refs:
        # Allow standard auth scheme prefixes like "Bearer ${TOKEN}" or "Token ${KEY}",
        # reject extra literal credentials appended alongside a locator.
        prefix_only = remainder.lower()
        if prefix_only not in {"", "bearer", "token", "basic", "apikey", "api-key"}:
            for pat in _PLAINTEXT_SECRET_PATTERNS:
                if pat.search(remainder):
                    raise ConfigError(
                        ERROR_INVALID_SCHEMA,
                        f"{key!r} contains a plaintext secret literal; use ${{ENV_NAME}}",
                        location=location,
                    )
            if len(remainder) >= 8 and not remainder.endswith((":", "=", " ", "/")):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    f"{key!r} mixes literal secret text with ${{ENV_NAME}}; use ${{ENV_NAME}} only",
                    location=location,
                )
        return
    for pat in _PLAINTEXT_SECRET_PATTERNS:
        if pat.search(remainder):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "plaintext secret literal is not allowed in mcp_servers; use ${ENV_NAME}",
                location=location,
            )


def _validate_string_map(
    raw: object,
    *,
    location: str,
    require_env_key: bool,
) -> Mapping[str, str]:
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, Mapping):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"{location.rsplit('/', 1)[-1]} must be a mapping of string -> string",
            location=location,
        )
    out: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mapping keys must be non-empty strings",
                location=location,
            )
        key = k.strip()
        if require_env_key and not is_locator_name(key):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"invalid env var name: {key!r}",
                location=f"{location}/{key}",
            )
        if not isinstance(v, str):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"{key!r} value must be a string",
                location=f"{location}/{key}",
            )
        _reject_plaintext_secret(v, key=key, location=f"{location}/{key}")
        out[key] = v
    return MappingProxyType(out)


def _validate_one(item: object, *, index: int, seen: set[str]) -> McpServerSpec:
    loc = f"/mcp_servers/{index}"
    if not isinstance(item, Mapping):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "mcp_servers entry must be a mapping",
            location=loc,
        )
    unknown = sorted(str(k) for k in item if k not in ALLOWED_MCP_KEYS)
    if unknown:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"unknown mcp_servers keys: {unknown}",
            location=loc,
        )
    name_raw = item.get("name")
    if not isinstance(name_raw, str) or not _SERVER_NAME_RE.fullmatch(name_raw.strip()):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "mcp_servers.name must be a non-empty identifier (letters, digits, ., _, -)",
            location=f"{loc}/name",
        )
    name = name_raw.strip()
    if name in seen:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"duplicate mcp_servers name: {name!r}",
            location=f"{loc}/name",
        )
    seen.add(name)

    transport_raw = item.get("transport")
    if not isinstance(transport_raw, str) or transport_raw.strip().lower() not in MCP_TRANSPORTS:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            f"mcp_servers.transport must be one of {sorted(MCP_TRANSPORTS)}",
            location=f"{loc}/transport",
        )
    transport = transport_raw.strip().lower()

    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    headers: Mapping[str, str] = MappingProxyType({})
    direct = False

    if transport == "stdio":
        if item.get("url") is not None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "stdio mcp_servers entry must not set url",
                location=f"{loc}/url",
            )
        if item.get("headers") is not None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "stdio mcp_servers entry must not set headers",
                location=f"{loc}/headers",
            )
        direct_raw = item.get("direct")
        if direct_raw is not None:
            if not isinstance(direct_raw, bool):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "mcp_servers.direct must be a boolean",
                    location=f"{loc}/direct",
                )
            if direct_raw is True:
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "stdio mcp_servers entry does not accept direct: true",
                    location=f"{loc}/direct",
                )
        cmd_raw = item.get("command")
        if not isinstance(cmd_raw, str) or not cmd_raw.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "stdio mcp_servers entry requires a non-empty command",
                location=f"{loc}/command",
            )
        command = cmd_raw.strip()
        if "${" in command:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.command must not use ${ENV_NAME} interpolation",
                location=f"{loc}/command",
            )
        _reject_plaintext_secret(command, key=None, location=f"{loc}/command")
        args_raw = item.get("args")
        if args_raw is not None:
            if not isinstance(args_raw, list) or not all(isinstance(a, str) for a in args_raw):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "mcp_servers.args must be a list of strings",
                    location=f"{loc}/args",
                )
            for arg_idx, arg in enumerate(args_raw):
                if "${" in arg:
                    raise ConfigError(
                        ERROR_INVALID_SCHEMA,
                        "mcp_servers.args must not use ${ENV_NAME} interpolation",
                        location=f"{loc}/args/{arg_idx}",
                    )
                _reject_plaintext_secret(arg, key=None, location=f"{loc}/args/{arg_idx}")
            args = tuple(args_raw)
    else:
        if item.get("command") is not None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"{transport} mcp_servers entry must not set command",
                location=f"{loc}/command",
            )
        if item.get("args") is not None:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"{transport} mcp_servers entry must not set args",
                location=f"{loc}/args",
            )
        url_raw = item.get("url")
        if not isinstance(url_raw, str) or not is_http_url(url_raw):
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                f"{transport} mcp_servers entry requires an http(s) url",
                location=f"{loc}/url",
            )
        url = url_raw.strip()
        if "${" in url:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.url must not use ${ENV_NAME} interpolation",
                location=f"{loc}/url",
            )
        parsed = urlsplit(url)
        if not parsed.hostname:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.url must include a valid hostname",
                location=f"{loc}/url",
            )
        if parsed.username or parsed.password:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.url must not embed credentials; use headers with ${ENV_NAME}",
                location=f"{loc}/url",
            )
        _reject_plaintext_secret(url, key=None, location=f"{loc}/url")
        headers = _validate_string_map(
            item.get("headers"),
            location=f"{loc}/headers",
            require_env_key=False,
        )
        direct_raw = item.get("direct")
        if direct_raw is not None:
            if not isinstance(direct_raw, bool):
                raise ConfigError(
                    ERROR_INVALID_SCHEMA,
                    "mcp_servers.direct must be a boolean",
                    location=f"{loc}/direct",
                )
            direct = direct_raw

    env = _validate_string_map(
        item.get("env"),
        location=f"{loc}/env",
        require_env_key=True,
    )

    version: str | None = None
    if item.get("version") is not None:
        v_raw = item.get("version")
        if not isinstance(v_raw, str) or not v_raw.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.version must be a non-empty string",
                location=f"{loc}/version",
            )
        version = v_raw.strip()

    digest: str | None = None
    if item.get("digest") is not None:
        d_raw = item.get("digest")
        if not isinstance(d_raw, str) or not d_raw.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.digest must be a non-empty string",
                location=f"{loc}/digest",
            )
        digest = d_raw.strip()

    image: str | None = None
    if item.get("image") is not None:
        img_raw = item.get("image")
        if not isinstance(img_raw, str) or not img_raw.strip():
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.image must be a non-empty string",
                location=f"{loc}/image",
            )
        if "${" in img_raw:
            raise ConfigError(
                ERROR_INVALID_SCHEMA,
                "mcp_servers.image must not use ${ENV_NAME} interpolation",
                location=f"{loc}/image",
            )
        _reject_plaintext_secret(img_raw, key=None, location=f"{loc}/image")
        image = img_raw.strip()

    default_resettable = transport == "stdio" or bool(url and is_box_local_mcp_url(url))
    resettable_raw = item.get("resettable")
    if resettable_raw is None:
        resettable = default_resettable
    elif isinstance(resettable_raw, bool):
        resettable = resettable_raw
    else:
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "mcp_servers.resettable must be a boolean",
            location=f"{loc}/resettable",
        )

    return McpServerSpec(
        name=name,
        transport=transport,
        resettable=resettable,
        command=command,
        args=args,
        url=url,
        env=env,
        headers=headers,
        version=version,
        digest=digest,
        image=image,
        direct=direct,
    )


def validate_mcp_servers(raw: object) -> tuple[McpServerSpec, ...]:
    """Validate ``mcp_servers`` on ``ageval.task/1`` and return immutable specs."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(
            ERROR_INVALID_SCHEMA,
            "mcp_servers must be a list",
            location="/mcp_servers",
        )
    seen: set[str] = set()
    return tuple(_validate_one(item, index=idx, seen=seen) for idx, item in enumerate(raw))


def normalize_mcp_servers(specs: Sequence[McpServerSpec]) -> list[McpServerDict]:
    """Project validated ``McpServerSpec`` items into deterministic secret-free lock rows."""
    out: list[McpServerDict] = []
    for spec in specs:
        row: McpServerDict = {
            "name": spec.name,
            "transport": spec.transport,
            "resettable": spec.resettable,
        }
        if spec.command is not None:
            row["command"] = spec.command
        if spec.args:
            row["args"] = list(spec.args)
        if spec.url is not None:
            row["url"] = spec.url
        if spec.env:
            row["env"] = dict(spec.env)
        if spec.headers:
            row["headers"] = dict(spec.headers)
        if spec.version is not None:
            row["version"] = spec.version
        if spec.digest is not None:
            row["digest"] = spec.digest
        if spec.image is not None:
            row["image"] = spec.image
        if spec.direct:
            row["direct"] = True
        out.append(row)
    return out


_ALLOWED_MCP_OVERRIDE_KEYS = ALLOWED_MCP_KEYS - {"name"}


def parse_mcp_overrides(
    raw: str | Path | Mapping[str, object],
) -> dict[str, dict[str, object]]:
    """Parse ``--mcp-overrides`` from a YAML/JSON file path, inline JSON, or mapping."""
    loaded: object
    location = "--mcp-overrides"
    if isinstance(raw, Mapping):
        loaded = dict(raw)
    elif isinstance(raw, Path):
        loaded = _load_override_file(raw)
        location = str(raw)
    else:
        text = str(raw).strip()
        if not text:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                "mcp_overrides must not be empty",
                location=location,
            )
        candidate = Path(text).expanduser()
        if candidate.is_file():
            loaded = _load_override_file(candidate)
            location = str(candidate)
        elif text.startswith("{"):
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ConfigError(
                    ERROR_INVALID_OVERRIDE,
                    f"invalid JSON in --mcp-overrides: {exc}",
                    location=location,
                ) from exc
        else:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                f"mcp_overrides file not found (or invalid JSON object): {text}",
                location=location,
            )

    if not isinstance(loaded, Mapping):
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            "mcp_overrides must be a mapping of server_name -> override fields",
            location=location,
        )
    if len(loaded) == 1 and "mcp_servers" in loaded and isinstance(loaded["mcp_servers"], Mapping):
        loaded = loaded["mcp_servers"]

    assert isinstance(loaded, Mapping)
    if not loaded:
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            "mcp_overrides must specify at least one server",
            location=location,
        )
    out: dict[str, dict[str, object]] = {}
    for raw_name, raw_patch in loaded.items():
        if not isinstance(raw_name, str) or not _SERVER_NAME_RE.fullmatch(raw_name.strip()):
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                f"invalid mcp_overrides server name: {raw_name!r}",
                location=location,
            )
        name = raw_name.strip()
        if not isinstance(raw_patch, Mapping) or not raw_patch:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                f"mcp_overrides entry for {name!r} must be a non-empty mapping",
                location=f"{location}:/{name}",
            )
        unknown = sorted(str(k) for k in raw_patch if str(k) not in _ALLOWED_MCP_OVERRIDE_KEYS)
        if unknown:
            raise ConfigError(
                ERROR_INVALID_OVERRIDE,
                f"unknown mcp_overrides keys for {name!r}: {unknown}",
                location=f"{location}:/{name}",
            )
        out[name] = {str(k): copy.deepcopy(v) for k, v in raw_patch.items()}
    return out


def _load_override_file(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            f"cannot read mcp_overrides file: {exc}",
            location=str(path),
        ) from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(
            ERROR_INVALID_OVERRIDE,
            f"invalid YAML/JSON in mcp_overrides file: {exc}",
            location=str(path),
        ) from exc


def apply_mcp_overrides(
    raw_servers: object,
    overrides: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """Merge validated-target MCP server overrides onto task ``mcp_servers`` rows."""
    if not isinstance(raw_servers, list):
        raw_list: list[object] = []
    else:
        raw_list = list(raw_servers)
    by_name: dict[str, int] = {}
    merged: list[dict[str, object]] = []
    for item in raw_list:
        if isinstance(item, Mapping):
            row = copy.deepcopy({str(k): v for k, v in item.items()})
            name = str(row.get("name") or "").strip()
            if name:
                by_name[name] = len(merged)
            merged.append(row)
    for target_name, patch in overrides.items():
        if target_name not in by_name:
            raise ConfigError(
                "unknown_mcp_override_target",
                f"mcp_overrides targets undeclared server {target_name!r}",
                location=f"/mcp_servers/{target_name}",
            )
        row = merged[by_name[target_name]]
        for key, value in patch.items():
            if key in {"env", "headers"} and isinstance(value, Mapping):
                existing = row.get(key)
                base_map = dict(existing) if isinstance(existing, Mapping) else {}
                base_map.update({str(k): v for k, v in value.items()})
                row[key] = base_map
            else:
                row[key] = copy.deepcopy(value)
    return merged


__all__ = [
    "ALLOWED_MCP_KEYS",
    "MCP_TRANSPORTS",
    "apply_mcp_overrides",
    "is_box_local_mcp_url",
    "is_compose_internal_host",
    "is_loopback_host",
    "normalize_mcp_servers",
    "parse_mcp_overrides",
    "validate_mcp_servers",
]
