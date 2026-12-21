"""dlssg_for_sm86 mode: NVIDIA DLSS Frame Generation unlocked on RTX 20/30 with a 2x/3x/4x choice."""

from __future__ import annotations

import os
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from core.gpu_detector import build_gpu_info
from core.mod_diagnostics import STATUS_BLOCKED, STATUS_FG_ACTIVE, STATUS_LOADED, diagnose
from core.mod_import import import_release
from core.override_engine import (
    DRS_DLSS_SR_DLL_OVERRIDE,
    DRS_STREAMLINE_OVERRIDE,
    OverrideSelection,
    generate_sm86_ini,
)
from core.scanner import GameEntry, UpscalerDLL
from tests.test_robustness import RTX_3060, FakeDrs, _engine, _remix_game, _streamline_game

RTX_4070 = build_gpu_info("NVIDIA GeForce RTX 4070", "NVIDIA", 12288, "621.47", "test")
RX_6700 = build_gpu_info("AMD Radeon RX 6700 XT", "AMD", 12288, "24.1", "test")

TEMPLATE = (
    "[General]\nEnabled=1\n\n[FrameGeneration]\nEngine=DLSS\n; 1=2X\nMaxGeneratedFrames=3\n\n"
    "[DLSSG]\nOptimized=1\n\n[SuperResolution]\nMode=Off\n\n[Logging]\nLevel=1\nDirectory=dlssg_sm86\\logs\n"
)


def _sm86_release(mods: Path) -> Path:
    release = mods / "dlssg_for_sm86"
    for rel, data in {
        "version.dll": b"PROXY",
        "dlssg_sm86.ini": TEMPLATE.encode(),
        "dlssg_sm86/backend/sm86_backend.dll": b"BACKEND",
        "dlssg_sm86/kernels/fg_kernels.dll": b"KERNELS",
        "dlssg_sm86/runtime/nvngx_dlssg.dll": b"NVIDIA",
        "dlssg_sm86/manifest.json": b"{}",
        "dlssg_sm86/logs/old.log": b"left by the author",
        "alternatives/winmm.dll": b"ALT",
        "MANUAL.en.html": b"<html>",
    }.items():
        path = release / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return release


def _ini(multiplier: int) -> str:
    return generate_sm86_ini(multiplier, TEMPLATE)


def test_ini_sets_the_chosen_multiplier_and_info_logging() -> None:
    for multiplier, frames in ((2, "1"), (3, "2"), (4, "3")):
        text = _ini(multiplier)
        assert f"MaxGeneratedFrames={frames}" in text
        assert text.count("MaxGeneratedFrames=") == 1
        assert "Level=2" in text and "Engine=DLSS" in text and "Mode=Off" in text


def test_selection_keeps_the_multiplier_only_for_multi_frame_modes() -> None:
    assert OverrideSelection("K", "dlss_fg_sm86", "D", 3).to_dict()["fg_multiplier"] == "3"
    assert "fg_multiplier" not in OverrideSelection("K", "fsr3_nukem", "D", 3).to_dict()


def test_apply_deploys_release_and_restore_cleans_runtime_folders(tmp_path: Path) -> None:
    driver = FakeDrs()
    driver.current = {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1}
    engine, mods = _engine(tmp_path, drs=lambda: driver)
    _sm86_release(mods)
    game = _streamline_game(tmp_path)
    exe_dir = game.executable.parent

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 3), RTX_3060)
    assert res.success, res.error
    assert (exe_dir / "version.dll").read_bytes() == b"PROXY"
    assert (exe_dir / "dlssg_sm86" / "backend" / "sm86_backend.dll").is_file()
    assert (exe_dir / "dlssg_sm86" / "runtime" / "nvngx_dlssg.dll").is_file()
    assert not (exe_dir / "dlssg_sm86" / "logs").exists()
    assert not (exe_dir / "alternatives").exists() and not (exe_dir / "MANUAL.en.html").exists()
    assert "MaxGeneratedFrames=2" in (exe_dir / "dlssg_sm86.ini").read_text(encoding="utf-8")
    assert driver.current[DRS_STREAMLINE_OVERRIDE] == 0 and driver.current[DRS_DLSS_SR_DLL_OVERRIDE] == 0
    assert any("3x" in w for w in res.warnings)
    assert game.applied_profile["fg_multiplier"] == "3"

    # what the mod writes while the game runs
    logs = exe_dir / "dlssg_sm86" / "logs"
    logs.mkdir()
    (logs / "dlssg_sm86.log").write_text("install active=true\nbackend_install status=0\nfg evaluates=240\n", encoding="utf-8")
    (exe_dir / "dlssg_sm86" / "jit").mkdir()
    (exe_dir / "dlssg_sm86" / "jit" / "fg.cubin").write_bytes(b"JIT")
    assert engine.diagnose(game).status == STATUS_FG_ACTIVE

    res = engine.restore_game(game)
    assert res.success, res.error
    assert not (exe_dir / "version.dll").exists()
    assert not (exe_dir / "dlssg_sm86.ini").exists()
    assert not (exe_dir / "dlssg_sm86").exists()
    assert driver.current == {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1}


def test_restore_keeps_a_dlssg_sm86_folder_the_app_did_not_create(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    game = _streamline_game(tmp_path)
    own = game.executable.parent / "dlssg_sm86" / "logs"
    own.mkdir(parents=True)
    (own / "user.log").write_text("installed by hand", encoding="utf-8")
    assert engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060).success
    assert engine.restore_game(game).success
    assert (own / "user.log").is_file()


def test_unavailable_combinations_are_refused(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    game = _streamline_game(tmp_path)
    sel = OverrideSelection("default", "dlss_fg_sm86", "default", 2)
    for gpu, words in ((RX_6700, "RTX 20 ou 30"), (RTX_4070, "nativo")):
        res = engine.apply_override(game, sel, gpu)
        assert not res.success and words in res.error
    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 5), RTX_3060)
    assert not res.success and "Multiplicador" in res.error
    res = engine.apply_override(_remix_game(tmp_path), sel, RTX_3060)
    assert not res.success and "Vulkan" in res.error
    linux, _ = _engine(tmp_path / "linux", platform="linux")
    res = linux.apply_override(game, sel, RTX_3060)
    assert not res.success and "Windows" in res.error
    assert not (game.executable.parent / "version.dll").exists()


def test_missing_release_and_old_dlssg_runtime(tmp_path: Path) -> None:
    engine, _mods = _engine(tmp_path, drs=lambda: FakeDrs())
    game = _streamline_game(tmp_path)
    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060)
    assert not res.success and "Importar mod" in res.error

    old = GameEntry(
        "old", "Old", "Steam", game.install_dir, executable=game.executable,
        upscaler_dlls=[UpscalerDLL("nvngx_dlssg.dll", game.executable.parent / "nvngx_dlssg.dll", "3.8.1.0", "DLSS FG")],
    )
    res = engine.apply_override(old, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060, dry_run=True)
    assert res.success and any("3.8.1.0" in w for w in res.warnings)


def test_sm86_log_diagnosis(tmp_path: Path) -> None:
    logs = tmp_path / "dlssg_sm86" / "logs"
    logs.mkdir(parents=True)
    log = logs / "dlssg_sm86.log"
    log.write_text(
        'install active=true\nbackend_install status=0\n{"max_generated_frames":5,"multi_frame_reason":"max_generated_frames_1"}\n',
        encoding="utf-8",
    )
    result = diagnose(tmp_path)
    assert result.status == STATUS_LOADED and "Multiplicador configurado: 2x." in result.details
    log.write_text('{"event":"game_runtime_generation","action":"passed through","dlssg":"3.8.1"}\n', encoding="utf-8")
    result = diagnose(tmp_path)
    assert result.status == STATUS_BLOCKED and "3.8" in result.summary
    log.write_text(
        '{"action":"the bundled runtime takes over","event":"game_runtime_generation"}\n'
        '{"enabled":false,"event":"fg_gate_hags_disabled","supported":true,"value":"0x9"}\n',
        encoding="utf-8",
    )
    result = diagnose(tmp_path)
    assert result.status == STATUS_BLOCKED and "HAGS" in result.summary
    log.write_text('{"action":"the bundled runtime takes over","event":"game_runtime_generation"}\n', encoding="utf-8")
    assert diagnose(tmp_path).status == STATUS_LOADED
    log.write_text("install active=true\nforeign_fg_mod OptiScaler\n", encoding="utf-8")
    assert diagnose(tmp_path).status == STATUS_BLOCKED
    log.write_text(
        '{"event":"log_session"}\n{"enabled":false,"event":"fg_gate_hags_disabled"}\n'
        '{"event":"log_session"}\n{"multi_frame_reason":"max_generated_frames_1"}\n'
        '{"caller":{"module":"sl.common.dll"},"event":"fg_gate_create_feature","feature_id":11,'
        '"parameters":{"height":1080,"multi_frame_count_max":1,"width":1920},"status":"0x1","succeeded":true}\n',
        encoding="utf-8",
    )
    result = diagnose(tmp_path)  # only the latest session counts: HAGS was fixed before it
    assert result.status == STATUS_FG_ACTIVE
    assert "O jogo criou o Frame Generation em 2x." in result.details
    old = (datetime.now() - timedelta(hours=2)).timestamp()
    os.utime(log, (old, old))
    assert diagnose(tmp_path, applied_at=datetime.now()).status == "stale"


def test_import_recognizes_the_release_zip(tmp_path: Path) -> None:
    archive = tmp_path / "dlssg-release-0.4.3-bugfix2-x64.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("dlssg-release-0.4.3-bugfix2-x64/version.dll", b"PROXY")
        zf.writestr("dlssg-release-0.4.3-bugfix2-x64/dlssg_sm86.ini", TEMPLATE)
        zf.writestr("dlssg-release-0.4.3-bugfix2-x64/dlssg_sm86/runtime/nvngx_dlssg.dll", b"NVIDIA")
        zf.writestr("dlssg-release-0.4.3-bugfix2-x64/alternatives/dxgi.dll", b"ALT")
    repo = tmp_path / "mods_repo"
    res = import_release(archive, repo)
    assert res.success, res.error
    assert (repo / "dlssg_for_sm86" / "version.dll").read_bytes() == b"PROXY"
    assert (repo / "dlssg_for_sm86" / "dlssg_sm86" / "runtime" / "nvngx_dlssg.dll").is_file()
