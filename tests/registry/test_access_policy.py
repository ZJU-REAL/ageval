"""AccessPolicy centralizes Registry ACL decisions."""

from __future__ import annotations

from pathlib import Path

from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.clock import now
from services.registry.db.schema import open_sqlite_stores
from services.registry.packages.rows import (
    ReleaseRow,
    SourceRow,
)


def test_visible_package_public_and_org_member(tmp_path: Path) -> None:
    meta = open_sqlite_stores(tmp_path / "meta.sqlite")
    meta.orgs.create_org(name="acme", display_name="Acme", owner_user_id="alice")
    policy = AccessPolicy(orgs=meta.orgs, packages=meta.packages, results=meta.results)
    private = ReleaseRow(
        dataset_id="acme/db",
        version="1.0.0",
        visibility="private",
        package_digest="sha256:" + "a" * 64,
        blob_digest="sha256:" + "b" * 64,
        size=1,
        media_type="application/vnd.ageval.dataset.v1.tar+gzip",
        created_at=now(),
        org_id="acme",
    )
    meta.packages.insert(private)
    public = ReleaseRow(
        dataset_id="acme/pub",
        version="1.0.0",
        visibility="public",
        package_digest="sha256:" + "c" * 64,
        blob_digest="sha256:" + "d" * 64,
        size=1,
        media_type="application/vnd.ageval.dataset.v1.tar+gzip",
        created_at=now(),
        org_id="acme",
    )
    meta.packages.insert(public)
    anon = TokenInfo(scopes=frozenset())
    assert policy.visible_package(public, anon) is True
    assert policy.visible_package(private, anon) is False
    member = TokenInfo(scopes=frozenset({"read"}), user_id="alice")
    assert policy.visible_package(private, member) is True
    admin = TokenInfo(scopes=frozenset({"admin"}), user_id="bob")
    assert policy.visible_package(private, admin) is True
    stranger = TokenInfo(scopes=frozenset({"read"}), user_id="carol")
    assert policy.visible_package(private, stranger) is False


def test_can_manage_package_owner_only(tmp_path: Path) -> None:
    meta = open_sqlite_stores(tmp_path / "meta.sqlite")
    meta.orgs.create_org(name="acme", display_name="Acme", owner_user_id="alice")
    meta.orgs.add_member("acme", "dave", role="member")
    policy = AccessPolicy(orgs=meta.orgs, packages=meta.packages, results=meta.results)
    row = ReleaseRow(
        dataset_id="acme/db",
        version="1.0.0",
        visibility="private",
        package_digest="sha256:" + "a" * 64,
        blob_digest="sha256:" + "b" * 64,
        size=1,
        media_type="application/vnd.ageval.dataset.v1.tar+gzip",
        created_at=now(),
        org_id="acme",
    )
    assert policy.can_manage_package(row, TokenInfo(scopes=frozenset({"read"}), user_id="alice"))
    assert not policy.can_manage_package(row, TokenInfo(scopes=frozenset({"read"}), user_id="dave"))
    assert policy.can_manage_package(row, TokenInfo(scopes=frozenset({"admin"})))


def test_visible_and_can_manage_source(tmp_path: Path) -> None:
    meta = open_sqlite_stores(tmp_path / "meta.sqlite")
    meta.orgs.create_org(name="acme", display_name="Acme", owner_user_id="alice")
    meta.orgs.add_member("acme", "dave", role="member")
    policy = AccessPolicy(orgs=meta.orgs, packages=meta.packages, results=meta.results)
    private = SourceRow(
        dataset_id="acme/priv",
        version="1.0.0",
        git_url="https://github.com/acme/priv.git",
        commit="a" * 40,
        eval_digest="sha256:" + "a" * 64,
        org_id="acme",
        visibility="private",
        uploaded_by="alice",
        created_at=now(),
    )
    public = SourceRow(
        dataset_id="acme/pub",
        version="1.0.0",
        git_url="https://github.com/acme/pub.git",
        commit="a" * 40,
        eval_digest="sha256:" + "b" * 64,
        org_id="acme",
        visibility="public",
        uploaded_by="alice",
        created_at=now(),
    )
    unowned = SourceRow(
        dataset_id="legacy/pub",
        version="1.0.0",
        git_url="https://github.com/legacy/pub.git",
        commit="a" * 40,
        eval_digest="sha256:" + "c" * 64,
        org_id=None,
        visibility="private",
        uploaded_by="alice",
        created_at=now(),
    )
    anon = TokenInfo(scopes=frozenset())
    owner = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    member = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="dave")
    stranger = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="carol")
    admin = TokenInfo(scopes=frozenset({"admin"}), user_id="root")

    assert policy.visible_source(public, anon) is True
    assert policy.visible_source(private, anon) is False
    assert policy.visible_source(private, owner) is True
    assert policy.visible_source(private, member) is True
    assert policy.visible_source(private, admin) is True
    assert policy.visible_source(private, stranger) is False
    assert policy.visible_source(unowned, owner) is False
    assert policy.visible_source(unowned, admin) is True

    assert policy.can_manage_source(public, anon) is False
    assert policy.can_manage_source(public, stranger) is False
    assert policy.can_manage_source(public, owner) is True
    assert policy.can_manage_source(public, member) is True
    assert policy.can_manage_source(public, admin) is True
    assert policy.can_manage_source(private, stranger) is False
    assert policy.can_manage_source(unowned, owner) is False
    assert policy.can_manage_source(unowned, admin) is True


def test_org_owner_status_matrix(tmp_path: Path) -> None:
    meta = open_sqlite_stores(tmp_path / "meta.sqlite")
    meta.orgs.create_org(name="acme", display_name="Acme", owner_user_id="alice")
    policy = AccessPolicy(orgs=meta.orgs, packages=meta.packages, results=meta.results)
    assert policy.org_owner_status(org_id="missing", auth=TokenInfo(scopes=frozenset())) == (
        "not_found"
    )
    assert (
        policy.org_owner_status(
            org_id="acme", auth=TokenInfo(scopes=frozenset({"admin"}), user_id=None)
        )
        == "ok"
    )
    assert (
        policy.org_owner_status(org_id="acme", auth=TokenInfo(scopes=frozenset())) == "unauthorized"
    )
    assert (
        policy.org_owner_status(
            org_id="acme", auth=TokenInfo(scopes=frozenset({"read"}), user_id="bob")
        )
        == "forbidden"
    )
    assert (
        policy.org_owner_status(
            org_id="acme", auth=TokenInfo(scopes=frozenset({"read"}), user_id="alice")
        )
        == "ok"
    )
