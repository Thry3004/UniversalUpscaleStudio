"""Tests for transactional SHA-256 backup and 1-click restore."""

from pathlib import Path

import pytest

from core import backup
from core.backup import BackupManager, compute_sha256


def test_snapshot_and_one_click_restore(tmp_path: Path) -> None:
    backups_dir = tmp_path / "backups"
    game_dir = tmp_path / "Game"
    game_dir.mkdir()

    orig_dll = game_dir / "nvngx_dlss.dll"
    orig_dll.write_bytes(b"ORIGINAL_DLSS_BINARY")
    orig_hash = compute_sha256(orig_dll)

    mgr = BackupManager(backups_dir)
    manifest = mgr.create_snapshot(
        game_id="game_1",
        game_name="Test Game",
        game_dir=game_dir,
        target_rel_paths=["nvngx_dlss.dll"],
        added_rel_paths=["OptiScaler.ini", "dxgi.dll"],
    )
    assert mgr.has_backup("game_1") is True
    assert manifest.files[0].sha256 == orig_hash

    # Simulate applying mods
    orig_dll.write_bytes(b"MODDED_DLSS_BINARY")
    (game_dir / "OptiScaler.ini").write_text("[Upscalers]\n", encoding="utf-8")
    (game_dir / "dxgi.dll").write_bytes(b"OPTISCALER_DLL")

    # Repeated snapshot must preserve original baseline hash
    mgr.create_snapshot(
        game_id="game_1",
        game_name="Test Game",
        game_dir=game_dir,
        target_rel_paths=["nvngx_dlss.dll"],
        added_rel_paths=["nvngx.ini"],
    )
    assert mgr.get_manifest("game_1").files[0].sha256 == orig_hash  # type: ignore[union-attr]

    # Dry-run restore leaves files untouched
    dry = mgr.restore_original("game_1", dry_run=True)
    assert dry.success is True
    assert orig_dll.read_bytes() == b"MODDED_DLSS_BINARY"
    assert (game_dir / "OptiScaler.ini").exists()

    # Real restore restores original bytes and removes injected files
    real = mgr.restore_original("game_1", dry_run=False)
    assert real.success is True
    assert orig_dll.read_bytes() == b"ORIGINAL_DLSS_BINARY"
    assert not (game_dir / "OptiScaler.ini").exists()
    assert not (game_dir / "dxgi.dll").exists()
    assert mgr.has_backup("game_1") is False


def test_restore_detects_tampered_backup(tmp_path: Path) -> None:
    backups_dir = tmp_path / "backups"
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    dll = game_dir / "nvngx_dlss.dll"
    dll.write_bytes(b"ORIGINAL")

    mgr = BackupManager(backups_dir)
    mgr.create_snapshot("game_2", "Game 2", game_dir, ["nvngx_dlss.dll"], [])

    # Corrupt backup copy
    corrupted = backups_dir / "game_2" / "files" / "nvngx_dlss.dll"
    corrupted.write_bytes(b"CORRUPTED")

    res = mgr.restore_original("game_2", dry_run=False)
    assert res.success is False
    assert "SHA-256" in res.message


def test_restore_removes_empty_directories_created_by_a_mod(tmp_path: Path) -> None:
    game = tmp_path / "Game"
    game.mkdir()
    manager = BackupManager(tmp_path / "backup")
    manager.create_snapshot("game", "Game", game, [], ["mods/nested/helper.dll"])
    added = game / "mods" / "nested" / "helper.dll"
    added.parent.mkdir(parents=True)
    added.touch()
    assert manager.restore_original("game", expected_game_dir=game).success
    assert not (game / "mods").exists()


def test_failed_restore_leaves_the_previous_files_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    game = tmp_path / "Game"
    game.mkdir()
    for name in ("first.dll", "second.dll"):
        (game / name).write_bytes(b"original")
    manager = BackupManager(tmp_path / "backup")
    manager.create_snapshot("game", "Game", game, ["first.dll", "second.dll"], [])
    for name in ("first.dll", "second.dll"):
        (game / name).write_bytes(b"applied")

    write = backup.atomic_write

    def fail_second(path, writer):
        if path.name == "second.dll":
            raise PermissionError("Restore failure")
        write(path, writer)

    with monkeypatch.context() as scoped:
        scoped.setattr(backup, "atomic_write", fail_second)
        assert not manager.restore_original("game").success
    assert manager.has_backup("game")
    assert (game / "first.dll").read_bytes() == b"applied"
    assert (game / "second.dll").read_bytes() == b"applied"
    assert manager.restore_original("game").success
    assert (game / "first.dll").read_bytes() == b"original"
    assert (game / "second.dll").read_bytes() == b"original"
