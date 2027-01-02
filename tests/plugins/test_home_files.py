"""home-files dest safety, overwrite, and directory merge."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "plugins" / "home-files" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from home_files.hooks import HomeFilesError, apply_files, expand_embedded_env_refs  # noqa: E402


def _ctx(tmp: Path) -> dict[str, Path]:
    pkg = tmp / "db"
    ws = tmp / "ws"
    cred = tmp / "cred"
    pkg.mkdir()
    ws.mkdir()
    cred.mkdir()
    (cred / "home_overlay").mkdir()
    return {"package_root": pkg, "workspace_root": ws, "cred_root": cred}


def test_file_overwrite_home(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = ctx["package_root"] / "overlays" / "a.json"
    src.parent.mkdir()
    src.write_text('{"v":1}\n', encoding="utf-8")
    dest = ctx["cred_root"] / "home_overlay" / ".config" / "x.json"
    dest.parent.mkdir(parents=True)
    dest.write_text("old\n", encoding="utf-8")
    apply_files(
        [{"src": "overlays/a.json", "dest": ".config/x.json", "dest_root": "home"}],
        {k: str(v) for k, v in ctx.items()},
    )
    assert dest.read_text(encoding="utf-8") == '{"v":1}\n'


def test_directory_merge_keeps_extra(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src_dir = ctx["package_root"] / "overlays" / "skills"
    (src_dir / "foo").mkdir(parents=True)
    (src_dir / "foo" / "SKILL.md").write_text("new\n", encoding="utf-8")
    dest_dir = ctx["workspace_root"] / ".agents" / "skills"
    (dest_dir / "foo").mkdir(parents=True)
    (dest_dir / "foo" / "SKILL.md").write_text("old\n", encoding="utf-8")
    (dest_dir / "keep").mkdir()
    (dest_dir / "keep" / "x.md").write_text("stay\n", encoding="utf-8")
    apply_files(
        [{"src": "overlays/skills", "dest": ".agents/skills", "dest_root": "workspace"}],
        {k: str(v) for k, v in ctx.items()},
    )
    assert (dest_dir / "foo" / "SKILL.md").read_text(encoding="utf-8") == "new\n"
    assert (dest_dir / "keep" / "x.md").read_text(encoding="utf-8") == "stay\n"


def test_reject_parent_and_absolute(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    payload = {k: str(v) for k, v in ctx.items()}
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "../secret", "dest": "x", "dest_root": "home"}],
            payload,
        )
    assert ei.value.kind == "home_files_path_invalid"
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "/etc/passwd", "dest": "x", "dest_root": "home"}],
            payload,
        )
    assert ei.value.kind == "home_files_path_invalid"
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "overlays/a", "dest": "../escape", "dest_root": "home"}],
            payload,
        )
    assert ei.value.kind == "home_files_path_invalid"


def test_reject_evaluation_dest(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = ctx["package_root"] / "overlays" / "gold.json"
    src.parent.mkdir()
    src.write_text("{}\n", encoding="utf-8")
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [
                {
                    "src": "overlays/gold.json",
                    "dest": "evaluation/gold.json",
                    "dest_root": "workspace",
                }
            ],
            {k: str(v) for k, v in ctx.items()},
        )
    assert ei.value.kind == "home_files_dest_invalid"


def test_dest_file_src_dir_fails(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src_dir = ctx["package_root"] / "overlays" / "dir"
    src_dir.mkdir(parents=True)
    (src_dir / "a.txt").write_text("x\n", encoding="utf-8")
    dest = ctx["workspace_root"] / "out"
    dest.write_text("file\n", encoding="utf-8")
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "overlays/dir", "dest": "out", "dest_root": "workspace"}],
            {k: str(v) for k, v in ctx.items()},
        )
    assert ei.value.kind == "home_files_dest_invalid"


def test_symlink_child_outside_src_fails(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src_dir = ctx["package_root"] / "overlays" / "skills"
    src_dir.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (src_dir / "link").symlink_to(outside)
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "overlays/skills", "dest": ".agents/skills", "dest_root": "workspace"}],
            {k: str(v) for k, v in ctx.items()},
        )
    assert ei.value.kind == "home_files_path_invalid"


def test_expand_embedded_refs_and_leave_bare_dollar() -> None:
    env = {"GW": "http://example.test/v1", "KEY": "secret"}
    assert (
        expand_embedded_env_refs(
            '{"baseUrl": "${GW}", "apiKey": "$KEY", "other": "{env:GW}"}',
            environ=env,
        )
        == '{"baseUrl": "http://example.test/v1", "apiKey": "$KEY", "other": "http://example.test/v1"}'
    )
    with pytest.raises(HomeFilesError) as ei:
        expand_embedded_env_refs("${MISSING}", environ={})
    assert ei.value.kind == "home_files_env_unset"


def test_copy_interpolates_from_dataset_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGEVAL_TEST_OVERLAY_URL", raising=False)
    ctx = _ctx(tmp_path)
    (ctx["package_root"] / ".env").write_text(
        "AGEVAL_TEST_OVERLAY_URL=http://from-dataset/v1\n",
        encoding="utf-8",
    )
    src = ctx["package_root"] / "overlays" / "pi.json"
    src.parent.mkdir()
    src.write_text(
        '{"baseUrl": "${AGEVAL_TEST_OVERLAY_URL}", "apiKey": "$litellm_api_key"}\n',
        encoding="utf-8",
    )
    apply_files(
        [{"src": "overlays/pi.json", "dest": ".pi/models.json", "dest_root": "home"}],
        {k: str(v) for k, v in ctx.items()},
    )
    dest = ctx["cred_root"] / "home_overlay" / ".pi" / "models.json"
    text = dest.read_text(encoding="utf-8")
    assert "http://from-dataset/v1" in text
    assert "$litellm_api_key" in text
    assert "${AGEVAL_TEST_OVERLAY_URL}" not in text


def test_copy_process_env_wins_over_dataset_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGEVAL_TEST_OVERLAY_URL", "http://from-process/v1")
    ctx = _ctx(tmp_path)
    (ctx["package_root"] / ".env").write_text(
        "AGEVAL_TEST_OVERLAY_URL=http://from-dataset/v1\n",
        encoding="utf-8",
    )
    src = ctx["package_root"] / "overlays" / "a.json"
    src.parent.mkdir()
    src.write_text('{"u": "${AGEVAL_TEST_OVERLAY_URL}"}\n', encoding="utf-8")
    apply_files(
        [{"src": "overlays/a.json", "dest": "a.json", "dest_root": "workspace"}],
        {k: str(v) for k, v in ctx.items()},
    )
    text = (ctx["workspace_root"] / "a.json").read_text(encoding="utf-8")
    assert text == '{"u": "http://from-process/v1"}\n'


def test_copy_unset_locator_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGEVAL_TEST_OVERLAY_MISSING", raising=False)
    ctx = _ctx(tmp_path)
    src = ctx["package_root"] / "overlays" / "a.json"
    src.parent.mkdir()
    src.write_text('{"u": "${AGEVAL_TEST_OVERLAY_MISSING}"}\n', encoding="utf-8")
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "overlays/a.json", "dest": "a.json", "dest_root": "home"}],
            {k: str(v) for k, v in ctx.items()},
        )
    assert ei.value.kind == "home_files_env_unset"


def test_dest_root_required(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    src = ctx["package_root"] / "overlays" / "a.json"
    src.parent.mkdir()
    src.write_text("{}\n", encoding="utf-8")
    with pytest.raises(HomeFilesError) as ei:
        apply_files(
            [{"src": "overlays/a.json", "dest": "x.json"}],
            {k: str(v) for k, v in ctx.items()},
        )
    assert ei.value.kind == "home_files_dest_invalid"
