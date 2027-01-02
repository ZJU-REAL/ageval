"""Published agent_ref attachment and detachment on stored suite overlays."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.content.blob_io import BlobStoreProtocol, read_blob
from services.registry.errors import RegistryAppError
from services.registry.inbox.maintainers import auth_is_maintainer
from services.registry.inbox.protocol import InboxStoreProtocol
from services.registry.orgs.official import official_dataset_ids
from services.registry.packages.artifacts import agent_preview_from_archive
from services.registry.packages.dto import package_kind_for_media_type
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.results.dto import DetachAgentPayload, suite_to_dict
from services.registry.results.protocol import ResultStoreProtocol
from services.registry.results.query import serve_suite_meta
from services.registry.results.rows import SuiteResultRow
from services.registry.runtimes.service import attach_agent_refs

from ageval.config.profiles import model_id


def _load_suite_config(row: SuiteResultRow) -> dict[str, object]:
    try:
        cfg = json.loads(row.config_json or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def attach_agent(
    results: ResultStoreProtocol,
    packages: PackageStoreProtocol,
    inbox: InboxStoreProtocol,
    blobs: BlobStoreProtocol,
    access: AccessPolicy,
    *,
    suite_run_id: str,
    agent: str,
    auth: TokenInfo,
    role: str | None = None,
    grant_consent: bool | None = None,
    skip_owner_check: bool = False,
    canonical_model: str | None = None,
) -> dict[str, Any]:
    """Write published ``agent_ref`` onto the stored suite overlay.

    Compare/write is this function only. Callers (CLI, Hub, Performance
    approve) must not reimplement Performance alignment. Lock bytes and
    ``config_fingerprint`` stay as uploaded. Agent-org owners also grant
    Performance consent; other uploaders only stamp provenance. Builtin
    short ids require a platform maintainer (or an approved request).
    """
    from ageval.application.suite.attach_agent_ref import (
        AttachAgentRefError,
        format_published_agent_ref,
        inject_published_agent_ref,
        load_builtin_attach,
        parse_published_agent_spec,
    )

    row = results.get_suite(suite_run_id)
    if row is None or (
        not skip_owner_check
        and not access.can_manage_result("suite", suite_run_id, auth, for_read=False)
    ):
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    try:
        spec_role, package_id, version = parse_published_agent_spec(agent)
    except AttachAgentRefError as exc:
        raise RegistryAppError(exc.error_code, exc.message, http_status=400) from exc
    want_role = (role or "").strip() or spec_role
    if role and spec_role and role.strip() != spec_role:
        raise RegistryAppError(
            "invalid_request",
            "conflicting role in --agent and --role",
            http_status=400,
        )
    try:
        builtin = load_builtin_attach(package_id, version)
    except AttachAgentRefError as exc:
        raise RegistryAppError(exc.error_code, exc.message, http_status=400) from exc
    release_org_id: str | None = None
    if builtin is not None:
        if not skip_owner_check and not auth_is_maintainer(auth):
            raise RegistryAppError(
                "forbidden",
                "builtin agent attach requires a maintainer or an approved request",
                http_status=403,
            )
        binding, package_id, agent_ref = builtin
        if grant_consent is None:
            grant_consent = True
    else:
        release = packages.get_by_version(package_id, version)
        if release is None or not access.visible_package(release, auth):
            raise RegistryAppError("not_found", "agent package not found", http_status=404)
        try:
            kind = package_kind_for_media_type(release.media_type)
        except ValueError as exc:
            raise RegistryAppError("invalid_request", str(exc), http_status=400) from exc
        if kind != "agent":
            raise RegistryAppError(
                "invalid_request",
                "agent ref must name an agent package",
                http_status=400,
            )
        data = read_blob(blobs, release.blob_digest, prefix="packages")
        if data is None:
            raise RegistryAppError("not_found", "agent package blob missing", http_status=404)
        preview = agent_preview_from_archive(data)
        binding = preview.get("binding")
        if not isinstance(binding, Mapping):
            raise RegistryAppError(
                "invalid_request",
                "published agent binding is missing",
                http_status=400,
            )
        agent_ref = format_published_agent_ref(package_id, version, release.package_digest)
        release_org_id = (release.org_id or "").strip() or None
    cfg = _load_suite_config(row)
    overlay = cfg.get("job_overlay")
    fingerprint_before = cfg.get("config_fingerprint")
    try:
        result = inject_published_agent_ref(
            overlay if isinstance(overlay, Mapping) else None,
            published_binding=binding,
            agent_ref=agent_ref,
            role=want_role,
        )
    except AttachAgentRefError as exc:
        raise RegistryAppError(exc.error_code, exc.message, http_status=400) from exc
    if result.changed:
        cfg["job_overlay"] = result.overlay
        if fingerprint_before is not None:
            cfg["config_fingerprint"] = fingerprint_before
        results.update_suite_config_json(suite_run_id, json.dumps(cfg, sort_keys=True))
    agent_org_owner = bool(
        release_org_id and access.org_owner_status(org_id=release_org_id, auth=auth) == "ok"
    )
    if grant_consent is True or (grant_consent is None and agent_org_owner):
        inbox.grant_agent_consent(
            suite_run_id=suite_run_id,
            package_id=package_id,
            granted_by=auth.user_id or "",
            source="attach",
        )
    chosen_canonical = (canonical_model or "").strip()
    if chosen_canonical:
        overlay_after = result.overlay if isinstance(result.overlay, Mapping) else {}
        profiles = overlay_after.get("agent_profiles")
        if isinstance(profiles, Mapping):
            for role_id in result.roles:
                raw = profiles.get(role_id)
                if not isinstance(raw, Mapping):
                    continue
                overlay_model = model_id(raw.get("model"))
                if overlay_model:
                    inbox.set_suite_canonical_model(suite_run_id, overlay_model, chosen_canonical)
        payload_canonical = chosen_canonical
    else:
        payload_canonical = ""
    if skip_owner_check:
        stored = results.get_suite(suite_run_id)
        if stored is None:
            raise RegistryAppError("not_found", "suite not found", http_status=404)
        official = official_dataset_ids(
            packages.list_releases(include_private=True),
            packages.list_sources(),
        )
        consented = set(inbox.list_agent_consents(suite_run_id))
        payload = attach_agent_refs(suite_to_dict(stored), official, consented=consented)
    else:
        payload = serve_suite_meta(
            results, packages, inbox, access, suite_run_id=suite_run_id, auth=auth
        )
    payload["attached"] = True
    payload["idempotent"] = not result.changed
    payload["attached_roles"] = list(result.roles)
    payload["agent_ref"] = result.agent_ref
    if payload_canonical:
        payload["canonical_model"] = payload_canonical
    return payload


def detach_agent_role(
    results: ResultStoreProtocol,
    inbox: InboxStoreProtocol,
    *,
    suite_run_id: str,
    package_id: str,
    role: str,
) -> DetachAgentPayload:
    """Strip ``agent_ref`` on one overlay role. Fingerprint stays as uploaded."""
    from ageval.agents.reserved import canonical_harness_id
    from ageval.application.suite.attach_agent_ref import (
        AttachAgentRefError,
        hub_agent_ref_parts,
        strip_published_agent_ref,
    )

    row = results.get_suite(suite_run_id)
    if row is None:
        raise RegistryAppError("not_found", "suite not found", http_status=404)
    cfg = _load_suite_config(row)
    overlay = cfg.get("job_overlay")
    fingerprint_before = cfg.get("config_fingerprint")
    try:
        result = strip_published_agent_ref(
            overlay if isinstance(overlay, Mapping) else None,
            package_id=package_id,
            role=role,
        )
    except AttachAgentRefError as exc:
        raise RegistryAppError(exc.error_code, exc.message, http_status=400) from exc
    if result.changed:
        cfg["job_overlay"] = result.overlay
        if fingerprint_before is not None:
            cfg["config_fingerprint"] = fingerprint_before
        results.update_suite_config_json(suite_run_id, json.dumps(cfg, sort_keys=True))
    remaining = False
    profiles = result.overlay.get("agent_profiles") if isinstance(result.overlay, Mapping) else None
    if isinstance(profiles, Mapping):
        for raw in profiles.values():
            if not isinstance(raw, Mapping):
                continue
            parts = hub_agent_ref_parts(raw.get("agent_ref"))
            if parts is None:
                continue
            named = parts[0]
            hit = canonical_harness_id(named)
            if named == package_id or (hit is not None and hit == package_id):
                remaining = True
                break
    if not remaining:
        inbox.revoke_agent_consent(suite_run_id=suite_run_id, package_id=package_id)
    return {"ok": True, "changed": result.changed, "remaining": remaining}
