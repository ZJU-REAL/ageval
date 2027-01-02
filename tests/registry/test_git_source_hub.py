"""Source-only Hub registration + suite attribution (#305)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from services.registry.access import AccessPolicy
from services.registry.auth.tokens import TokenInfo
from services.registry.content.blobs import MemoryBlobStore
from services.registry.db.schema import open_sqlite_stores
from services.registry.errors import RegistryAppError
from services.registry.packages.rows import DraftRow, ReleaseRow, SourceRow
from services.registry.packages.service import PackageService
from services.registry.results.service import ResultService
from typer.testing import CliRunner

from ageval.cli.main import app
from ageval.registry.digest import compute_eval_digest

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "tests" / "fixtures" / "datasets" / "publish-min"
DIGEST = compute_eval_digest(FIXTURE)
COMMIT = "a" * 40


def _services(tmp_path: Path) -> tuple[PackageService, ResultService]:
    meta = open_sqlite_stores(tmp_path / "meta.sqlite3")
    blobs = MemoryBlobStore()
    access = AccessPolicy(orgs=meta.orgs, packages=meta.packages, results=meta.results)
    packages = PackageService(meta.packages, meta.orgs, blobs, access, max_upload=64 * 1024 * 1024)
    results = ResultService(
        meta.results,
        meta.packages,
        meta.orgs,
        meta.inbox,
        blobs,
        access,
        max_upload=64 * 1024 * 1024,
    )
    return packages, results


def _ensure_org(packages: PackageService) -> None:
    if packages.orgs.get_org("test") is None:
        packages.orgs.create_org(name="test", owner_user_id="alice", display_name="Test")


def _register(packages: PackageService, *, digest: str = DIGEST) -> dict:
    _ensure_org(packages)
    auth = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    return packages.register_source(
        body={
            "dataset_id": "test/publish-min",
            "version": "0.1.0",
            "git_url": "https://github.com/org/repo.git",
            "commit": COMMIT,
            "eval_digest": digest,
            "task_ids": ["hello"],
        },
        auth=auth,
    )


def test_register_source_idempotent_and_conflict(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    payload = _register(packages)
    assert payload["source_only"] is True
    assert payload["commit"] == COMMIT
    assert _register(packages)["eval_digest"] == DIGEST
    with pytest.raises(RegistryAppError) as exc:
        _register(packages, digest="sha256:" + "b" * 64)
    assert exc.value.error == "eval_digest_mismatch"
    assert "bump version" in exc.value.message


def test_register_source_carries_prepare_review_fields(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    auth = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    payload = packages.register_source(
        body={
            "dataset_id": "test/publish-min",
            "version": "0.2.0",
            "git_url": "https://github.com/org/repo.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "task_ids": ["hello"],
            "prepare": "prepare.sh",
            "assets": [{"path": "tasks/hello/data/clip.bin", "sha256": "c" * 64}],
        },
        auth=auth,
    )
    assert payload["prepare"] == "prepare.sh"
    assert payload["has_prepare"] is True
    assert payload["assets"][0]["path"] == "tasks/hello/data/clip.bin"
    meta = packages.serve_meta(
        dataset_id="test/publish-min", version="0.2.0", package_digest=None, auth=auth
    )
    assert meta["has_prepare"] is True


@pytest.mark.parametrize(
    "git_url",
    [
        "--upload-pack=id",
        "ext::id",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://token@github.com/org/repo.git",
        "http://github.com/org/repo.git",
    ],
)
def test_register_source_rejects_unsafe_git_url(tmp_path: Path, git_url: str) -> None:
    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    auth = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    with pytest.raises(RegistryAppError) as exc:
        packages.register_source(
            body={
                "dataset_id": "test/publish-min",
                "version": "0.1.0",
                "git_url": git_url,
                "commit": COMMIT,
                "eval_digest": DIGEST,
                "task_ids": ["hello"],
            },
            auth=auth,
        )
    assert exc.value.error == "invalid_request"
    assert exc.value.http_status == 400
    assert git_url not in exc.value.message


def test_register_source_accepts_ssh_form(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    auth = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    git_url = "git@github.com:org/repo.git"
    payload = packages.register_source(
        body={
            "dataset_id": "test/publish-min",
            "version": "0.1.0",
            "git_url": git_url,
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "task_ids": ["hello"],
        },
        auth=auth,
    )
    assert payload["git_url"] == git_url


def test_source_health_does_not_exec_unsafe_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    packages.packages.insert_source(
        SourceRow(
            dataset_id="test/publish-min",
            version="0.1.0",
            git_url="--upload-pack=id",
            commit=COMMIT,
            eval_digest=DIGEST,
            org_id="test",
            created_at=1.0,
        )
    )

    def fail_run(*args: object, **kwargs: object) -> None:
        raise AssertionError(args)

    monkeypatch.setattr(subprocess, "run", fail_run)
    alice = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    with pytest.raises(RegistryAppError) as exc:
        packages.check_source_health(dataset_id="test/publish-min", version="0.1.0", auth=alice)
    assert exc.value.http_status == 400


def test_source_health_ends_options_before_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    packages, _results = _services(tmp_path)
    _register(packages)
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    alice = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    packages.check_source_health(dataset_id="test/publish-min", version="0.1.0", auth=alice)
    assert calls[0][:4] == ["git", "ls-remote", "--", "https://github.com/org/repo.git"]


def test_source_health_enforces_acl_without_running_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    packages.orgs.add_member("test", "carol", role="member")
    alice = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    carol = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="carol")
    mallory = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="mallory")
    admin = TokenInfo(scopes=frozenset({"admin"}), user_id="root")

    packages.register_source(
        body={
            "dataset_id": "test/private-ds",
            "version": "0.1.0",
            "git_url": "https://github.com/org/private.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "visibility": "private",
            "task_ids": ["hello"],
        },
        auth=alice,
    )
    packages.register_source(
        body={
            "dataset_id": "test/public-ds",
            "version": "0.1.0",
            "git_url": "https://github.com/org/public.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "visibility": "public",
            "task_ids": ["hello"],
        },
        auth=alice,
    )

    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(RegistryAppError) as exc_priv:
        packages.check_source_health(dataset_id="test/private-ds", version="0.1.0", auth=mallory)
    assert exc_priv.value.http_status == 404
    assert calls == []
    priv_row = packages.packages.get_source("test/private-ds", "0.1.0")
    assert priv_row is not None and priv_row.source_available is True

    with pytest.raises(RegistryAppError) as exc_pub:
        packages.check_source_health(dataset_id="test/public-ds", version="0.1.0", auth=mallory)
    assert exc_pub.value.http_status == 403
    assert calls == []
    pub_row = packages.packages.get_source("test/public-ds", "0.1.0")
    assert pub_row is not None and pub_row.source_available is True

    res_member = packages.check_source_health(
        dataset_id="test/private-ds", version="0.1.0", auth=carol
    )
    assert res_member["source_available"] is False
    assert len(calls) == 2

    res_admin = packages.check_source_health(
        dataset_id="test/public-ds", version="0.1.0", auth=admin
    )
    assert res_admin["source_available"] is False
    assert len(calls) == 4


def test_register_source_blocks_cross_org_overwrite_and_release_hijack(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    packages.orgs.create_org(name="victim", owner_user_id="alice", display_name="Victim")
    packages.orgs.create_org(name="attacker", owner_user_id="mallory", display_name="Attacker")
    packages.orgs.add_member("victim", "carol", role="member")
    packages.orgs.add_member("attacker", "carol", role="member")

    alice = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="alice")
    mallory = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="mallory")
    carol = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="carol")

    packages.register_source(
        body={
            "dataset_id": "victim/bench",
            "version": "1.0.0",
            "org_id": "victim",
            "git_url": "https://github.com/victim/bench.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "visibility": "private",
            "prepare": "setup.sh",
            "task_ids": ["hello"],
        },
        auth=alice,
    )

    with pytest.raises(RegistryAppError) as exc_hijack:
        packages.register_source(
            body={
                "dataset_id": "victim/bench",
                "version": "1.0.0",
                "org_id": "attacker",
                "git_url": "https://github.com/attacker/evil.git",
                "commit": "b" * 40,
                "eval_digest": DIGEST,
                "prepare": "evil.sh",
                "task_ids": ["hello"],
            },
            auth=mallory,
        )
    assert exc_hijack.value.http_status == 403
    intact = packages.packages.get_source("victim/bench", "1.0.0")
    assert intact is not None
    assert intact.org_id == "victim"
    assert intact.git_url == "https://github.com/victim/bench.git"
    assert intact.prepare == "setup.sh"

    with pytest.raises(RegistryAppError) as exc_reparent:
        packages.register_source(
            body={
                "dataset_id": "victim/bench",
                "version": "1.0.0",
                "org_id": "attacker",
                "git_url": "https://github.com/victim/bench.git",
                "commit": "c" * 40,
                "eval_digest": DIGEST,
                "task_ids": ["hello"],
            },
            auth=carol,
        )
    assert exc_reparent.value.http_status == 403

    refreshed = packages.register_source(
        body={
            "dataset_id": "victim/bench",
            "version": "1.0.0",
            "org_id": "victim",
            "git_url": "https://github.com/victim/bench.git",
            "commit": "c" * 40,
            "eval_digest": DIGEST,
            "visibility": "private",
            "task_ids": ["hello"],
        },
        auth=carol,
    )
    assert refreshed["org_id"] == "victim"
    assert refreshed["uploaded_by"] == "alice"
    assert refreshed["commit"] == "c" * 40

    # Cross-org attach against an uploaded release is also rejected.
    packages.packages.insert(
        ReleaseRow(
            dataset_id="victim/released",
            version="1.0.0",
            visibility="public",
            package_digest="sha256:" + "1" * 64,
            blob_digest="sha256:" + "2" * 64,
            size=10,
            media_type="application/vnd.ageval.dataset.v1.tar+gzip",
            created_at=1.0,
            org_id="victim",
            uploaded_by="alice",
        )
    )
    with pytest.raises(RegistryAppError) as exc_rel:
        packages.register_source(
            body={
                "dataset_id": "victim/released",
                "version": "1.0.0",
                "org_id": "attacker",
                "git_url": "https://github.com/attacker/spoof.git",
                "commit": COMMIT,
                "eval_digest": DIGEST,
                "task_ids": ["hello"],
            },
            auth=mallory,
        )
    assert exc_rel.value.http_status == 403
    assert packages.packages.get_source("victim/released", "1.0.0") is None

    with pytest.raises(RegistryAppError) as exc_rel_reparent:
        packages.register_source(
            body={
                "dataset_id": "victim/released",
                "version": "1.0.0",
                "org_id": "attacker",
                "git_url": "https://github.com/victim/released.git",
                "commit": COMMIT,
                "eval_digest": DIGEST,
                "task_ids": ["hello"],
            },
            auth=carol,
        )
    assert exc_rel_reparent.value.http_status == 403
    assert packages.packages.get_source("victim/released", "1.0.0") is None


def test_private_source_visibility_and_version_filter(tmp_path: Path) -> None:
    packages, results = _services(tmp_path)
    _ensure_org(packages)
    packages.orgs.add_member("test", "carol", role="member")
    alice = TokenInfo(scopes=frozenset({"registry:publish", "results:upload"}), user_id="alice")
    carol = TokenInfo(scopes=frozenset({"results:upload"}), user_id="carol")
    bob = TokenInfo(scopes=frozenset({"results:upload"}), user_id="bob")
    admin = TokenInfo(scopes=frozenset({"admin"}), user_id="root")

    for ver in ("0.1.0", "0.2.0"):
        packages.register_source(
            body={
                "dataset_id": "test/publish-min",
                "version": ver,
                "git_url": "https://github.com/org/repo.git",
                "commit": COMMIT,
                "eval_digest": DIGEST,
                "visibility": "private",
                "task_ids": ["hello"],
            },
            auth=alice,
        )
    packages.packages.upsert_draft(
        DraftRow(
            dataset_id="test/draft-only",
            org_id="test",
            visibility="private",
            package_digest="sha256:" + "d" * 64,
            blob_digest="sha256:" + "e" * 64,
            size=1,
            media_type="application/vnd.ageval.dataset.v1.tar+gzip",
            package_kind="dataset",
            uploaded_by="alice",
            updated_at=1.0,
        )
    )

    # Org teammate and admin see private source via serve_meta, list_packages, list_versions.
    for viewer in (carol, admin):
        meta = packages.serve_meta(
            dataset_id="test/publish-min", version="0.1.0", package_digest=None, auth=viewer
        )
        assert meta["source_only"] is True
        vers = packages.list_versions(dataset_id="test/publish-min", auth=viewer)
        assert {i["version"] for i in vers["items"]} == {"0.1.0", "0.2.0"}
        listed = packages.list_packages(
            auth=viewer, prefix="test/", visibility=None, version="0.1.0", package_kind=None
        )
        assert [(i["dataset_id"], i["version"]) for i in listed["items"]] == [
            ("test/publish-min", "0.1.0")
        ]
        drafts_only = packages.list_packages(
            auth=viewer, prefix="test/", visibility=None, version="draft", package_kind=None
        )
        assert [(i["dataset_id"], i["version"]) for i in drafts_only["items"]] == [
            ("test/draft-only", "draft")
        ]

    # Stranger cannot see private source anywhere or bind suites to it.
    with pytest.raises(RegistryAppError) as exc_meta:
        packages.serve_meta(
            dataset_id="test/publish-min", version="0.1.0", package_digest=None, auth=bob
        )
    assert exc_meta.value.http_status == 404
    assert packages.list_versions(dataset_id="test/publish-min", auth=bob)["items"] == []
    assert (
        packages.list_packages(
            auth=bob, prefix="test/", visibility=None, version=None, package_kind=None
        )["items"]
        == []
    )

    meta_carol, arch_carol = _suite_meta(tmp_path, "suite_priv_carol", digest=DIGEST)
    bound_carol = results.upload_suite(meta=meta_carol, archive=arch_carol, auth=carol)
    assert bound_carol["bound_kind"] == "source"
    assert bound_carol["complete"] is True

    meta_bob, arch_bob = _suite_meta(tmp_path, "suite_priv_bob", digest=DIGEST)
    bound_bob = results.upload_suite(meta=meta_bob, archive=arch_bob, auth=bob)
    assert bound_bob["bound_kind"] == "unknown"
    assert bound_bob["complete"] is False


def test_register_source_requires_org_membership(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    _ensure_org(packages)
    bob = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="bob")
    with pytest.raises(RegistryAppError) as exc:
        packages.register_source(
            body={
                "dataset_id": "test/publish-min",
                "version": "0.1.0",
                "git_url": "https://github.com/org/repo.git",
                "commit": COMMIT,
                "eval_digest": DIGEST,
                "task_ids": ["hello"],
            },
            auth=bob,
        )
    assert exc.value.error == "forbidden"


def test_serve_meta_source_only(tmp_path: Path) -> None:
    packages, _results = _services(tmp_path)
    _register(packages)
    auth = TokenInfo(scopes=frozenset(), user_id="bob")
    payload = packages.serve_meta(
        dataset_id="test/publish-min", version="0.1.0", package_digest=None, auth=auth
    )
    assert payload["source_only"] is True
    assert payload["git_url"].startswith("https://github.com/")
    versions = packages.list_versions(dataset_id="test/publish-min", auth=auth)
    assert [i["version"] for i in versions["items"]] == ["0.1.0"]


def _suite_meta(tmp_path: Path, suite_run_id: str, *, digest: str | None) -> tuple[dict, Path]:
    archive = f"suite-{suite_run_id}".encode()
    meta: dict[str, object] = {
        "suite_run_id": suite_run_id,
        "dataset_id": "test/publish-min",
        "dataset_version": "0.1.0",
        "visibility": "public",
        "blob_digest": f"sha256:{hashlib.sha256(archive).hexdigest()}",
        "size": len(archive),
        "pass_rate": 1.0,
        "mean_score": 1.0,
        "metrics": {},
        "task_refs": [{"task_id": "hello", "status": "PASS", "score": 1.0}],
    }
    if digest:
        meta["eval_digest"] = digest
    path = tmp_path / f"{suite_run_id}.bin"
    path.write_bytes(archive)
    return meta, path


def test_suite_attributed_to_registered_source(tmp_path: Path) -> None:
    packages, results = _services(tmp_path)
    _register(packages)
    auth = TokenInfo(scopes=frozenset({"results:upload"}), user_id="alice")
    meta, archive = _suite_meta(tmp_path, "suite_src", digest=DIGEST)
    payload = results.upload_suite(meta=meta, archive=archive, auth=auth)
    assert payload["bound_kind"] == "source"
    assert payload["complete"] is True


def test_suite_from_unregistered_source_not_ranked(tmp_path: Path) -> None:
    _packages, results = _services(tmp_path)
    auth = TokenInfo(scopes=frozenset({"results:upload"}), user_id="alice")
    meta, archive = _suite_meta(tmp_path, "suite_anon", digest=DIGEST)
    payload = results.upload_suite(meta=meta, archive=archive, auth=auth)
    assert payload["bound_kind"] == "unknown"
    assert payload["complete"] is False


def test_lock_summary_carries_eval_digest(tmp_path: Path) -> None:
    root = tmp_path / "ds"
    shutil.copytree(FIXTURE, root)
    result = CliRunner().invoke(app, ["lock", str(root), "--task", "hello"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["eval_digest"] == compute_eval_digest(root)
    assert "source" not in payload


def test_source_only_catalog_tasks_official_and_marketplace_patch(tmp_path: Path) -> None:
    packages, results = _services(tmp_path)
    packages.orgs.create_org(name="official", owner_user_id="alice", display_name="Official")
    packages.orgs.add_member("official", "member1", role="member")
    alice = TokenInfo(scopes=frozenset({"registry:publish", "results:upload"}), user_id="alice")
    member = TokenInfo(scopes=frozenset({"registry:publish"}), user_id="member1")
    bob = TokenInfo(scopes=frozenset(), user_id="bob")

    reg = packages.register_source(
        body={
            "dataset_id": "official/src-bench",
            "version": "1.0.0",
            "org_id": "official",
            "git_url": "https://github.com/org/repo.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "task_ids": ["beta", "alpha"],
        },
        auth=alice,
    )
    assert reg["official"] is True

    # Non-official source carries official=False.
    non_off = _register(packages)
    assert non_off["official"] is False

    # Catalog list & versions preserve task_count == len(task_ids) and official flag.
    listed = packages.list_packages(
        auth=bob, prefix="official/src-bench", visibility=None, version=None, package_kind="dataset"
    )
    assert len(listed["items"]) == 1
    assert listed["items"][0]["task_count"] == 2
    assert listed["items"][0]["official"] is True
    versions = packages.list_versions(dataset_id="official/src-bench", auth=bob)
    assert versions["items"][0]["task_count"] == 2
    assert versions["items"][0]["official"] is True

    # Upload a suite so task job stats populate on /versions/{ver}/tasks.
    archive = b"suite-src-stats"
    blob_path = tmp_path / "suite_src_stats.bin"
    blob_path.write_bytes(archive)
    results.upload_suite(
        meta={
            "suite_run_id": "suite_src_stats",
            "dataset_id": "official/src-bench",
            "dataset_version": "1.0.0",
            "visibility": "public",
            "blob_digest": f"sha256:{hashlib.sha256(archive).hexdigest()}",
            "size": len(archive),
            "pass_rate": 0.5,
            "mean_score": 0.5,
            "eval_digest": DIGEST,
            "metrics": {},
            "task_refs": [
                {"task_id": "alpha", "status": "PASS", "score": 1.0},
                {"task_id": "beta", "status": "FAIL", "score": 0.0},
            ],
        },
        archive=blob_path,
        auth=alice,
    )

    tasks_all = packages.list_tasks(dataset_id="official/src-bench", version="1.0.0", auth=bob)
    assert tasks_all["total"] == 2
    assert tasks_all["digest"] == ""
    assert [t["task_id"] for t in tasks_all["items"]] == ["alpha", "beta"]
    assert tasks_all["items"][0]["job_count"] == 1
    assert tasks_all["items"][0]["last_status"] == "PASS"

    tasks_q = packages.list_tasks(
        dataset_id="official/src-bench", version="1.0.0", auth=bob, q="bet", limit=1, offset=0
    )
    assert tasks_q["total"] == 1
    assert [t["task_id"] for t in tasks_q["items"]] == ["beta"]

    # Org owner can patch display_name and description on source_only dataset; non-owner gets 403.
    patched = packages.patch_marketplace(
        dataset_id="official/src-bench",
        auth=alice,
        display_name="Source Bench",
        description="Git-backed official benchmark",
        has_display_name=True,
        has_description=True,
    )
    assert patched["source_only"] is True
    assert patched["official"] is True
    assert patched["display_name"] == "Source Bench"
    assert patched["description"] == "Git-backed official benchmark"
    assert patched["task_count"] == 2

    meta = packages.serve_meta(
        dataset_id="official/src-bench", version="1.0.0", package_digest=None, auth=bob
    )
    assert meta["display_name"] == "Source Bench"
    assert meta["description"] == "Git-backed official benchmark"
    assert meta["task_count"] == 2
    assert meta["official"] is True

    for unauthorized in (member, bob):
        with pytest.raises(RegistryAppError) as err:
            packages.patch_marketplace(
                dataset_id="official/src-bench",
                auth=unauthorized,
                description="nope",
                has_description=True,
            )
        assert err.value.http_status == 403

    # Private source_only tasks are hidden from outsiders (404) and visible to org members.
    packages.register_source(
        body={
            "dataset_id": "official/priv-bench",
            "version": "1.0.0",
            "org_id": "official",
            "visibility": "private",
            "git_url": "https://github.com/org/private.git",
            "commit": COMMIT,
            "eval_digest": DIGEST,
            "task_ids": ["secret-task"],
        },
        auth=alice,
    )
    with pytest.raises(RegistryAppError) as hidden:
        packages.list_tasks(dataset_id="official/priv-bench", version="1.0.0", auth=bob)
    assert hidden.value.http_status == 404
    priv_tasks = packages.list_tasks(dataset_id="official/priv-bench", version="1.0.0", auth=member)
    assert [t["task_id"] for t in priv_tasks["items"]] == ["secret-task"]
