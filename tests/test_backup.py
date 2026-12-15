"""Tests for transactional SHA-256 backup and 1-click restore."""

from pathlib import Path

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
