"""Package catalog listing, filtering, visibility lookup, enrichment, and marketplace ops."""

from __future__ import annotations

from typing import Any

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.dataset import is_draft_version, parse_task_refs
from services.registry.errors import RegistryAppError
from services.registry.orgs.protocol import OrgStoreProtocol
from services.registry.packages.brand_marks import normalize_icon_github, normalize_icon_key
from services.registry.packages.builtin_agents import (
    builtin_agent_item,
    builtin_agent_items,
    is_builtin_agent_id,
)
from services.registry.packages.builtin_plugins import (
    builtin_plugin_item,
    builtin_plugin_items,
    is_builtin_plugin_id,
)
from services.registry.packages.dto import (
    FavoriteResult,
    package_kind_for_media_type,
    release_to_dict,
    source_to_dict,
)
from services.registry.packages.protocol import PackageStoreProtocol
from services.registry.packages.rows import DraftRow, ReleaseRow, SourceRow

MARKETPLACE_DESCRIPTION_MAX = 500


def overlay_kind(dataset_id: str, package_kind: str | None) -> str | None:
    """Which builtin catalog to serve. Omitted kind prefers plugin on collision."""
    want = (package_kind or "").strip().casefold() or None
    if want not in {None, "plugin", "agent"}:
        return None
    plugin = is_builtin_plugin_id(dataset_id)
    agent = is_builtin_agent_id(dataset_id)
    if want == "plugin":
        return "plugin" if plugin else None
    if want == "agent":
        return "agent" if agent else None
    if plugin:
        return "plugin"
    if agent:
        return "agent"
    return None


def builtin_item(dataset_id: str, kind: str) -> dict[str, Any]:
    item = builtin_plugin_item(dataset_id) if kind == "plugin" else builtin_agent_item(dataset_id)
    if item is None:
        raise RegistryAppError("not_found", f"builtin {kind} not found", http_status=404)
    return item


def normalize_plugin_name_segment(dataset_id: str, raw: object) -> str:
    """Store only the name leaf. ``org/name`` ids cannot change the org prefix."""
    from services.registry.orgs.dto import normalize_display_name

    name = normalize_display_name(raw)
    org, _leaf = (dataset_id.split("/", 1) + [""])[:2] if "/" in dataset_id else ("", dataset_id)
    if "/" in name:
        prefix, rest = name.split("/", 1)
        if org and prefix.casefold() != org.casefold():
            raise RegistryAppError(
                "invalid_request",
                "display_name cannot change the org prefix",
                http_status=400,
            )
        name = normalize_display_name(rest)
    if not name:
        raise RegistryAppError("invalid_request", "display_name required", http_status=400)
    if "/" in name:
        raise RegistryAppError(
            "invalid_request",
            "display_name is the name after org/, not org/name",
            http_status=400,
        )
    return name


def normalize_marketplace_description(raw: object) -> str:
    """Owner-set description override; empty string clears."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise RegistryAppError("invalid_request", "description must be a string", http_status=400)
    text = raw.strip()
    if len(text) > MARKETPLACE_DESCRIPTION_MAX:
        raise RegistryAppError(
            "invalid_request",
            f"description exceeds {MARKETPLACE_DESCRIPTION_MAX} characters",
            http_status=400,
        )
    return text


def with_download_count(
    packages: PackageStoreProtocol, payload: dict[str, Any], auth: TokenInfo | None = None
) -> dict[str, Any]:
    with_download_counts(packages, [payload], auth=auth)
    return payload


def with_download_counts(
    packages: PackageStoreProtocol,
    items: list[dict[str, Any]],
    auth: TokenInfo | None = None,
) -> list[dict[str, Any]]:
    ids = [str(item.get("dataset_id") or "") for item in items]
    counts = packages.package_download_counts(ids)
    fav_counts = packages.package_favorite_counts(ids)
    uid = auth.user_id if auth is not None else None
    starred = packages.package_favorites_for_user(uid, ids) if uid else set()
    for item in items:
        did = str(item.get("dataset_id") or "")
        item["download_count"] = int(counts.get(did, 0))
        item["favorite_count"] = int(fav_counts.get(did, 0))
        item["favorited"] = did in starred
    return items


def apply_icons(
    packages: PackageStoreProtocol, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    icons = packages.package_icons()
    for item in items:
        pair = icons.get(str(item.get("dataset_id") or ""))
        if not pair:
            continue
        key, github = pair
        if key:
            item["icon_key"] = key
        if github:
            item["icon_github"] = github
    return items


def attach_task_counts(packages: PackageStoreProtocol, items: list[dict[str, Any]]) -> None:
    digests = [
        str(item.get("package_digest") or "")
        for item in items
        if item.get("package_kind") == "dataset" and str(item.get("package_digest") or "")
    ]
    counts = packages.package_task_counts(digests)
    descriptions = packages.package_manifest_descriptions(digests)
    for item in items:
        if item.get("package_kind") != "dataset":
            continue
        digest = str(item.get("package_digest") or "")
        if not digest:
            task_ids = item.get("task_ids")
            if isinstance(task_ids, list):
                item["task_count"] = len(task_ids)
            else:
                item.setdefault("task_count", 0)
            continue
        item["task_count"] = counts.get(digest, 0)
        description = descriptions.get(digest)
        if description:
            item["description"] = description


def apply_description_overrides(
    packages: PackageStoreProtocol, items: list[dict[str, Any]]
) -> None:
    overrides = packages.package_descriptions()
    if not overrides:
        return
    for item in items:
        override = overrides.get(str(item.get("dataset_id") or ""))
        if override:
            item["description"] = override


def effective_description(
    packages: PackageStoreProtocol, dataset_id: str, package_digest: str
) -> str:
    override = packages.get_package_description(dataset_id)
    if override:
        return override
    if not package_digest:
        return ""
    manifest = packages.package_manifest_descriptions([package_digest])
    return manifest.get(package_digest, "")


def filter_orgs(
    orgs: OrgStoreProtocol, items: list[dict[str, Any]], auth: TokenInfo
) -> list[dict[str, Any]]:
    """Keep packages published by organizations the caller belongs to."""
    uid = auth.user_id or ""
    if not uid:
        return []
    org_ids = orgs.user_org_ids(uid)
    return [item for item in items if str(item.get("org_id") or "") in org_ids]


def filter_mine(
    packages: PackageStoreProtocol, items: list[dict[str, Any]], auth: TokenInfo
) -> list[dict[str, Any]]:
    """Keep packages the caller uploaded or can maintain (ACL)."""
    uid = auth.user_id or ""
    if not uid:
        return []
    maintainable = {
        row.dataset_id
        for row in packages.list_dataset_acl_for_user(uid)
        if row.role in {"owner", "collaborator"}
    }
    out: list[dict[str, Any]] = []
    for item in items:
        uploader = str(item.get("uploaded_by") or "")
        dataset_id = str(item.get("dataset_id") or "")
        kind = str(item.get("package_kind") or "")
        if uploader and uploader == uid:
            out.append(item)
            continue
        if kind == "dataset" and dataset_id in maintainable:
            out.append(item)
    return out


def attach_task_job_stats(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    page: list[dict[str, Any]],
    *,
    dataset_id: str,
    auth: TokenInfo,
) -> None:
    if not page:
        return
    wanted = {str(item.get("task_id") or "") for item in page}
    wanted.discard("")
    hits: dict[str, list[tuple[float, str | None, float | None]]] = {
        task_id: [] for task_id in wanted
    }
    for row in packages.list_suite_task_refs(dataset_id):
        if not access.visible_result(
            result_kind="suite",
            result_id=str(row.get("suite_run_id") or ""),
            visibility=str(row.get("visibility") or ""),
            uploaded_by=str(row.get("uploaded_by") or ""),
            auth=auth,
        ):
            continue
        created = float(row.get("created_at") or 0)
        for ref in parse_task_refs(row.get("tasks_json")):
            task_id = str(ref.get("task_id") or "").strip()
            if task_id not in hits:
                continue
            status = str(ref.get("status") or "").strip() or None
            raw_score = ref.get("score")
            score = raw_score if isinstance(raw_score, (int, float)) else None
            hits[task_id].append((created, status, score))
    for item in page:
        task_id = str(item.get("task_id") or "")
        found = hits.get(task_id) or []
        found.sort(key=lambda row: row[0], reverse=True)
        last = found[0] if found else None
        item["job_count"] = len(found)
        item["last_status"] = last[1] if last else None
        item["last_score"] = last[2] if last else None


def visible_release(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    auth: TokenInfo,
    package_digest: str | None = None,
    version: str | None = None,
) -> ReleaseRow:
    draft: DraftRow | None = None
    if package_digest:
        row = packages.get_by_digest(dataset_id, package_digest)
        if row is None:
            draft = packages.get_draft_by_digest(dataset_id, package_digest)
    elif version:
        if is_draft_version(version):
            draft = packages.get_draft(dataset_id)
            row = None
        else:
            row = packages.get_by_version(dataset_id, version)
    else:
        row = None
    if draft is not None:
        if not access.entitled_to_draft(draft, auth):
            raise RegistryAppError("not_found", "release not found", http_status=404)
        return draft.as_release()
    if row is None or not access.visible_package(row, auth):
        raise RegistryAppError("not_found", "release not found", http_status=404)
    return row


def latest_visible_release(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    dataset_id: str,
    auth: TokenInfo,
) -> ReleaseRow:
    rows = [
        r
        for r in packages.list_versions(dataset_id, include_private=True)
        if r.dataset_id == dataset_id and access.visible_package(r, auth)
    ]
    if rows:
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[0]
    draft = packages.get_draft(dataset_id)
    if draft is not None and access.entitled_to_draft(draft, auth):
        return draft.as_release()
    raise RegistryAppError("not_found", "package not found", http_status=404)


def latest_managed_release(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    dataset_id: str,
    auth: TokenInfo,
) -> ReleaseRow | SourceRow:
    rows = packages.list_releases(
        dataset_id_prefix=dataset_id,
        include_private=True,
    )
    owned = [r for r in rows if r.dataset_id == dataset_id and access.can_manage_package(r, auth)]
    if not owned:
        draft = packages.get_draft(dataset_id)
        if draft is not None and access.can_write_draft(draft, org_id=draft.org_id, auth=auth):
            return draft.as_release()
        sources = [
            s
            for s in packages.list_sources()
            if s.dataset_id == dataset_id
            and s.org_id
            and access.org_owner_status(org_id=s.org_id, auth=auth) == "ok"
        ]
        if sources:
            sources.sort(key=lambda s: s.created_at, reverse=True)
            return sources[0]
        raise RegistryAppError("forbidden", "org owner required", http_status=403)
    owned.sort(key=lambda r: r.created_at, reverse=True)
    return owned[0]


def list_packages(
    packages: PackageStoreProtocol,
    orgs_store: OrgStoreProtocol,
    access: AccessPolicy,
    *,
    auth: TokenInfo,
    prefix: str | None,
    visibility: str | None,
    version: str | None,
    package_kind: str | None,
    mine: bool = False,
    favorited: bool = False,
    orgs: bool = False,
) -> dict[str, Any]:
    if visibility is not None and visibility not in {"public", "private"}:
        raise RegistryAppError("invalid_request", "bad visibility", http_status=400)
    if package_kind is not None and package_kind not in {"dataset", "plugin", "agent"}:
        raise RegistryAppError(
            "invalid_request",
            "package_kind must be dataset, plugin or agent",
            http_status=400,
        )
    rows = packages.list_releases(
        dataset_id_prefix=prefix or None,
        visibility=visibility,
        version=version or None,
        include_private=True,
    )
    items = [release_to_dict(r) for r in rows if access.visible_package(r, auth)]
    if package_kind in (None, "dataset"):
        have = {(str(i.get("dataset_id")), str(i.get("version"))) for i in items}
        for source in packages.list_sources():
            if (source.dataset_id, source.version) in have:
                continue
            if prefix and not source.dataset_id.startswith(prefix):
                continue
            if version and source.version != version:
                continue
            if visibility in {"public", "private"} and source.visibility != visibility:
                continue
            if not access.visible_source(source, auth):
                continue
            items.append(source_to_dict(source))
        for draft in packages.list_drafts():
            if not access.entitled_to_draft(draft, auth):
                continue
            if prefix and not draft.dataset_id.startswith(prefix):
                continue
            if version and not is_draft_version(version):
                continue
            if visibility in {"public", "private"} and draft.visibility != visibility:
                continue
            items.append(release_to_dict(draft.as_release()))
    if package_kind is not None:
        items = [i for i in items if i.get("package_kind") == package_kind]
    if mine:
        items = filter_mine(packages, items, auth)
    if orgs:
        items = filter_orgs(orgs_store, items, auth)
    labels = packages.package_display_names()
    for item in items:
        label = labels.get(str(item.get("dataset_id") or ""))
        if label:
            item["display_name"] = label
    apply_icons(packages, items)
    with_download_counts(packages, items, auth=auth)
    attach_task_counts(packages, items)
    apply_description_overrides(packages, items)
    if favorited:
        items = [i for i in items if i.get("favorited")]
    explore = not mine and not orgs and not favorited and visibility != "private"
    if package_kind == "plugin" and explore:
        items = builtin_plugin_items(prefix=prefix) + items
    if package_kind == "agent" and explore:
        items = builtin_agent_items(prefix=prefix) + items
    return {"items": items}


def list_versions(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    auth: TokenInfo,
    package_kind: str | None = None,
) -> dict[str, Any]:
    kind = overlay_kind(dataset_id, package_kind)
    if kind is not None:
        builtin = builtin_item(dataset_id, kind)
        return {"dataset_id": builtin["dataset_id"], "items": [builtin]}
    rows = packages.list_versions(dataset_id, include_private=True)
    items = [release_to_dict(r) for r in rows if access.visible_package(r, auth)]
    have_versions = {str(i.get("version")) for i in items}
    for source in packages.list_sources():
        if source.dataset_id != dataset_id or source.version in have_versions:
            continue
        if not access.visible_source(source, auth):
            continue
        items.append(source_to_dict(source))
    draft = packages.get_draft(dataset_id)
    if draft is not None and access.entitled_to_draft(draft, auth):
        items.insert(0, release_to_dict(draft.as_release()))
    label = packages.get_package_display_name(dataset_id)
    if label:
        for item in items:
            item["display_name"] = label
    apply_icons(packages, items)
    with_download_counts(packages, items, auth=auth)
    attach_task_counts(packages, items)
    apply_description_overrides(packages, items)
    return {"dataset_id": dataset_id, "items": items}


def patch_marketplace(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    auth: TokenInfo,
    display_name: object = None,
    icon_key: object = None,
    icon_github: object = None,
    description: object = None,
    has_display_name: bool = False,
    has_icon_key: bool = False,
    has_icon_github: bool = False,
    has_description: bool = False,
) -> dict[str, Any]:
    row = latest_managed_release(packages, access, dataset_id, auth)
    next_name = (
        normalize_plugin_name_segment(dataset_id, display_name) if has_display_name else None
    )
    next_key = normalize_icon_key(icon_key) if has_icon_key else None
    next_github = normalize_icon_github(icon_github) if has_icon_github else None
    next_description = normalize_marketplace_description(description) if has_description else None
    stored_name = None
    if next_name is not None:
        stored_name = packages.set_package_display_name(dataset_id, next_name)
    if has_icon_key or has_icon_github:
        cur_key, cur_github = packages.get_package_icon(dataset_id)
        key = next_key if has_icon_key else cur_key
        github = next_github if has_icon_github else cur_github
        if has_icon_key and has_icon_github:
            key, github = next_key or "", next_github or ""
        packages.set_package_icon(dataset_id, icon_key=key or "", icon_github=github or "")
    if has_description:
        packages.set_package_description(dataset_id, next_description or "")
    base = source_to_dict(row) if isinstance(row, SourceRow) else release_to_dict(row)
    payload = with_download_count(packages, base, auth)
    label = (
        stored_name if stored_name is not None else packages.get_package_display_name(dataset_id)
    )
    if label:
        payload["display_name"] = label
    apply_icons(packages, [payload])
    attach_task_counts(packages, [payload])
    description_value = effective_description(
        packages, dataset_id, str(payload.get("package_digest") or "")
    )
    if description_value:
        payload["description"] = description_value
    return payload


def set_favorite(
    packages: PackageStoreProtocol,
    access: AccessPolicy,
    *,
    dataset_id: str,
    auth: TokenInfo,
    favorited: bool,
) -> FavoriteResult:
    if not auth.user_id:
        raise RegistryAppError("unauthorized", "login required", http_status=401)
    row = latest_visible_release(packages, access, dataset_id, auth)
    try:
        kind = package_kind_for_media_type(row.media_type)
    except ValueError as exc:
        raise RegistryAppError("invalid_format", str(exc), http_status=400) from exc
    if kind not in {"plugin", "agent"}:
        raise RegistryAppError(
            "invalid_request",
            "only plugin and agent packages can be favorited",
            http_status=400,
        )
    if favorited:
        packages.add_package_favorite(auth.user_id, row.dataset_id)
    else:
        packages.remove_package_favorite(auth.user_id, row.dataset_id)
    counts = packages.package_favorite_counts([row.dataset_id])
    starred = packages.package_favorites_for_user(auth.user_id, [row.dataset_id])
    return {
        "dataset_id": row.dataset_id,
        "package_kind": kind,
        "favorite_count": int(counts.get(row.dataset_id, 0)),
        "favorited": row.dataset_id in starred,
    }
