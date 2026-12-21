"""Regression tests for restore robustness, config recovery, scanning and GPU selection."""

from __future__ import annotations

import ctypes
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import core.gpu_detector as gpu_detector
from core.backup import BackupManager
from core.gpu_detector import (
    build_gpu_info,
    classify_gpu_tier,
    is_integrated_gpu,
    nvidia_architecture,
)
from core.override_engine import (
    DRS_DLSS_SR_PRESET_LETTER,
    OverrideEngine,
    OverrideSelection,
    generate_optiscaler_ini,
)
from core.paths import ensure_directories, get_app_paths
from core.scanner import (
    GameEntry,
    UserConfigManager,
    find_upscaler_dlls,
    read_pe_file_version,
    scan_heroic_linux,
)
from core.security import scan_anti_cheat

RTX_3060 = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "566.14", "test")


def _engine(tmp_path: Path, platform: str = "win32", drs=None) -> tuple[OverrideEngine, Path]:
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_DATA_HOME": str(tmp_path / "data")}
    paths = ensure_directories(get_app_paths(platform_override=platform, env_override=env))

    def no_driver():
        pytest.fail("Unit tests must inject a fake DRS session.")

    engine = OverrideEngine(
        paths, BackupManager(paths.backups_dir), UserConfigManager(paths.config_file),
        platform_override=platform, drs_session_factory=drs or no_driver,
    )
    return engine, paths.mods_repo_dir


def _optiscaler_game(tmp_path: Path, engine_mods: Path) -> GameEntry:
    (engine_mods / "OptiScaler.dll").write_bytes(b"OPTISCALER")
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    exe = game_dir / "game.exe"
    exe.write_bytes(b"MZ")
    return GameEntry("game", "Game", "Steam", game_dir, executable=exe)


class FakeDrs:
    def __init__(self, fail_restore: bool = False):
        self.current = {DRS_DLSS_SR_PRESET_LETTER: 6}
        self.staged: dict[int, int] = {}
        self.fail_restore = fail_restore

    def __enter__(self):
        self.staged = self.current.copy()
        return self

    def __exit__(self, *_exc):
        return None

    def stage(self, executable, profile, values):
        previous = {str(k): self.staged.get(k) for k in values}
        self.staged.update(values)
        return {"executable": str(executable), "profile": profile, "created": False, "values": previous}

    def stage_restore(self, baseline):
        if self.fail_restore:
            raise OSError("Perfil NVIDIA original não encontrado.")
        for key, value in baseline["values"].items():
            if value is None:
                self.staged.pop(int(key), None)
            else:
                self.staged[int(key)] = value

    def save(self):
        self.current = self.staged.copy()


# --- Restore never gets stuck ---------------------------------------------------------


def test_restore_ignores_anti_cheat_added_after_apply(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path)
    game = _optiscaler_game(tmp_path, mods)
    assert engine.apply_override(game, OverrideSelection("default", "fsr31_optiscaler"), RTX_3060).success
    (game.install_dir / "EasyAntiCheat").mkdir()
    result = engine.restore_game(game)
    assert result.success, result.error
    assert not (game.install_dir / "dxgi.dll").exists()


def test_driver_restore_failure_still_restores_files(tmp_path: Path) -> None:
    driver = FakeDrs()
    engine, mods = _engine(tmp_path, drs=lambda: driver)
    (mods / "dlssg-to-fsr3").mkdir()
    (mods / "dlssg-to-fsr3" / "dlssg_to_fsr3_amd_is_better.dll").write_bytes(b"N")
    (mods / "dlssg-to-fsr3" / "version.dll").write_bytes(b"P")
    game = _optiscaler_game(tmp_path, mods)
    assert engine.apply_override(game, OverrideSelection("K", "fsr3_nukem"), RTX_3060).success
    assert (game.install_dir / "version.dll").exists()

    driver.fail_restore = True
    result = engine.restore_game(game)
    assert result.success, result.error
    assert not (game.install_dir / "version.dll").exists()
    assert any("perfil NVIDIA não foi restaurado" in w for w in result.warnings)
    assert not engine.backup.has_backup(game.game_id)


def test_changed_launcher_file_does_not_block_restore(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, "linux")
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    heroic = tmp_path / "heroic"
    (heroic / "GamesConfig").mkdir(parents=True)
    settings = heroic / "GamesConfig" / "app.json"
    settings.write_text('{"app": {"enviromentOptions": []}}', encoding="utf-8")
    (mods / "OptiScaler.dll").write_bytes(b"DLL")
    game = GameEntry("g", "Game", "Heroic", game_dir, store_app_id="app",
                     store_metadata={"heroic_config_dir": str(heroic)})
    assert engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler"), RTX_3060, apply_launcher=True).success
    # Heroic rewrites the file with its own formatting
    settings.write_text(json.dumps(json.loads(settings.read_text(encoding="utf-8"))), encoding="utf-8")

    result = engine.restore_game(game)
    assert result.success, result.error
    assert not (game_dir / "dxgi.dll").exists()
    assert any("launcher mudou" in w for w in result.warnings)
    # and a new apply is possible again
    assert engine.apply_override(game, OverrideSelection("K"), RTX_3060).success


def test_restore_keeps_a_file_the_game_updated(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path)
    game = _optiscaler_game(tmp_path, mods)
    assert engine.apply_override(game, OverrideSelection("default", "fsr31_optiscaler"), RTX_3060).success
    (game.install_dir / "dxgi.dll").write_bytes(b"shipped by a game patch")
    result = engine.restore_game(game)
    assert result.success
    assert (game.install_dir / "dxgi.dll").read_bytes() == b"shipped by a game patch"
    assert not (game.install_dir / "OptiScaler.ini").exists()
    assert any("dxgi.dll" in w for w in result.warnings)


@pytest.mark.skipif(os.name != "nt", reason="read-only attribute semantics are Windows-specific")
def test_read_only_files_do_not_break_apply_or_restore(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path)
    game = _optiscaler_game(tmp_path, mods)
    os.chmod(mods / "OptiScaler.dll", stat.S_IREAD)
    original = game.install_dir / "OptiScaler.ini"  # a file the mod replaces (the INI it generates)
    original.write_bytes(b"ORIGINAL")
    os.chmod(original, stat.S_IREAD)

    assert engine.apply_override(game, OverrideSelection("default", "fsr31_optiscaler"), RTX_3060).success
    assert (game.install_dir / "dxgi.dll").read_bytes() == b"OPTISCALER"
    assert original.read_bytes() != b"ORIGINAL"
    result = engine.restore_game(game)
    assert result.success, result.error
    assert original.read_bytes() == b"ORIGINAL"
    assert not list(game.install_dir.glob("tmp*"))


def test_corrupt_manifest_is_reported_not_raised(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path)
    game = _optiscaler_game(tmp_path, mods)
    manifest = engine.backup.manifest_path(game.game_id)
    manifest.parent.mkdir(parents=True)
    manifest.write_text("[1, 2, 3]", encoding="utf-8")
    result = engine.restore_game(game)
    assert not result.success and "ilegível" in result.error
    applied = engine.apply_override(game, OverrideSelection("default", "fsr31_optiscaler"), RTX_3060)
    assert not applied.success and "ilegível" in applied.error


# --- OptiScaler INI and anti-cheat ---------------------------------------------------


def test_template_with_bom_and_amd_nukem_uses_optiscaler_fg(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path)
    release = mods / "OptiScaler"
    release.mkdir()
    (release / "OptiScaler.dll").write_bytes(b"D")
    (release / "OptiScaler.ini").write_bytes("\ufeff[Upscalers]\nDx12Upscaler=auto\n".encode())
    _, template = engine._resolve_optiscaler("dxgi.dll")
    radeon = build_gpu_info("AMD Radeon RX 7800 XT", "AMD", 16384, "x", "test")
    ini = generate_optiscaler_ini(OverrideSelection("default", "fsr3_nukem"), radeon, template)
    assert ini.count("[Upscalers]") == 1
    assert "FGOutput=fsrfg" in ini and "Nukems" not in ini


def test_new_anti_cheat_signatures(tmp_path: Path) -> None:
    for name, system in (
        ("EAAntiCheat.GameServiceLauncher.exe", "EA AntiCheat"),
        ("PnkBstrA.exe", "PunkBuster"),
        ("mhyprot3.sys", "HoYoverse"),
        ("VALORANT.exe", "Vanguard"),
    ):
        game = tmp_path / name.replace(".", "_")
        game.mkdir()
        (game / name).write_bytes(b"x")
        report = scan_anti_cheat(game)
        assert report.detected and any(system in s for s in report.systems), name


def test_nvapi_struct_layout_and_names() -> None:
    from core import nvidia_drs

    assert ctypes.sizeof(nvidia_drs._Setting) == 12320
    assert ctypes.sizeof(nvidia_drs._Application) == 20492
    assert ctypes.sizeof(nvidia_drs._Profile) == 4116
    assert nvidia_drs._versioned(nvidia_drs._Application, 4).version == 0x4500C
    assert nvidia_drs.application_name(Path("C:/Games/X/Game.exe")) == "c:\\games\\x\\game.exe"


# --- Config, scanner -----------------------------------------------------------------


def test_corrupt_config_is_kept_aside_and_types_are_normalized(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_bytes(b'{"custom_folders": ["A\xe7\xe3o"]}')  # cp1252, not UTF-8
    manager = UserConfigManager(cfg)
    assert manager.load_warning and "ilegível" in manager.load_warning
    assert manager.custom_folders == []
    assert list(tmp_path.glob("config.json.corrupt-*"))

    cfg.write_text(
        '\ufeff{"custom_folders": "C:/x", "applied_profiles": [1], "dry_run": true}', encoding="utf-8"
    )
    manager = UserConfigManager(cfg)
    assert manager.load_warning is None
    assert manager.custom_folders == [] and manager.data["applied_profiles"] == {}
    assert manager.data["dry_run"] is True
    assert manager.get_applied_profile("x") is None


@pytest.mark.skipif(os.name != "nt", reason="junctions are a Windows feature")
def test_scanner_skips_junctions(tmp_path: Path) -> None:
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "nvngx_dlss.dll").write_bytes(b"MZ")
    game = tmp_path / "Game"
    game.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(game / "link"), str(outside)],
                          capture_output=True, check=False)
    if made.returncode != 0:
        pytest.skip("could not create a junction")
    assert find_upscaler_dlls(game) == []


def test_heroic_gog_uses_library_titles(tmp_path: Path) -> None:
    heroic = tmp_path / "heroic"
    (heroic / "gog_store").mkdir(parents=True)
    game = tmp_path / "Cyberpunk"
    game.mkdir()
    (heroic / "gog_store" / "installed.json").write_text(json.dumps({"installed": [
        {"appName": "1423049311", "install_path": str(game)},
        {"appName": "999", "install_path": str(game), "is_dlc": True},
    ]}), encoding="utf-8")
    (heroic / "gog_store" / "library.json").write_text(json.dumps({"games": [
        {"app_name": "1423049311", "title": "Cyberpunk 2077"},
    ]}), encoding="utf-8")
    games = scan_heroic_linux(heroic)
    assert [g.name for g in games] == ["Cyberpunk 2077"]


def test_pe_version_skips_signature_bytes_inside_code(tmp_path: Path) -> None:
    import struct

    real = struct.pack("<IIII", 0xFEEF04BD, 0x00010000, (3 << 16) | 8, (10 << 16) | 0) + b"\0" * 36
    fake = struct.pack("<II", 0xFEEF04BD, 0x12345678) + b"\0" * 44
    dll = tmp_path / "nvngx_dlss.dll"
    dll.write_bytes(b"MZ" + b"\0" * 64 + fake + real)
    assert read_pe_file_version(dll) == "3.8.10.0"


# --- GPU -----------------------------------------------------------------------------


def test_gpu_edge_models() -> None:
    assert classify_gpu_tier("NVIDIA TITAN RTX", "NVIDIA").value == "NVIDIA_TURING_AMPERE"
    assert nvidia_architecture("NVIDIA TITAN RTX") == "turing"
    assert nvidia_architecture("NVIDIA GeForce RTX 2050") == "ampere"
    assert is_integrated_gpu(build_gpu_info(
        "AMD Radeon(TM) RX Vega 10 Graphics", "Advanced Micro Devices, Inc.", 512, "x", "t"))


def test_hybrid_laptop_prefers_the_dedicated_gpu() -> None:
    items = [
        {"Name": "AMD Radeon(TM) Graphics", "AdapterCompatibility": "Advanced Micro Devices, Inc.",
         "AdapterRAM": 512 * 1024 * 1024, "DriverVersion": "1"},
        {"Name": "NVIDIA GeForce GTX 1650", "AdapterCompatibility": "NVIDIA",
         "AdapterRAM": 4 * 1024 ** 3 - 1, "DriverVersion": "2"},
    ]
    with mock.patch.object(gpu_detector, "_windows_registry_vram_bytes", return_value={}):
        assert gpu_detector._select_best_windows_controller(items).model == "NVIDIA GeForce GTX 1650"

    apu = build_gpu_info("AMD Renoir [Radeon Vega Series / Radeon Vega Mobile Series]", "AMD", 512, "x", "sysfs")
    gtx = build_gpu_info("NVIDIA TU117M [GeForce GTX 1650 Mobile / Max-Q]", "NVIDIA", 0, "x", "sysfs")
    assert max((apu, gtx), key=gpu_detector._linux_gpu_priority) is gtx

    nvml_gtx = build_gpu_info("NVIDIA GeForce GTX 1650", "NVIDIA", 4096, "x", "pynvml")
    igpu = build_gpu_info("Intel(R) Arc(TM) Graphics", "Intel Corporation", 128, "x", "wmi")
    with mock.patch.object(gpu_detector, "_probe_pynvml", return_value=nvml_gtx), \
            mock.patch.object(gpu_detector, "_probe_nvidia_smi", return_value=None), \
            mock.patch.object(gpu_detector, "_probe_windows_wmi", return_value=igpu):
        assert gpu_detector.detect_gpu("win32") is nvml_gtx


# --- Startup ---------------------------------------------------------------------------


def test_gui_startup_reaches_the_event_loop(tmp_path: Path) -> None:
    """Runs main() for real (single-instance lock included) with the event loop stubbed out."""
    script = (
        "import sys\n"
        "from PySide6.QtWidgets import QApplication\n"
        "import ui.main_window as mw\n"
        "mw.MainWindow.refresh_library = lambda self: None\n"
        "QApplication.exec = lambda self: 0\n"
        "import main\n"
        "sys.exit(main.main([]))\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(tmp_path),
               XDG_CONFIG_HOME=str(tmp_path / "cfg"), XDG_DATA_HOME=str(tmp_path / "data"))
    proc = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parent.parent,
                          env=env, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]


# --- OptiScaler 0.9.x frame generation routing ------------------------------------------


def _streamline_game(tmp_path: Path) -> GameEntry:
    from core.scanner import UpscalerDLL

    game_dir = tmp_path / "Witcher"
    exe_dir = game_dir / "bin" / "x64_dx12"
    exe_dir.mkdir(parents=True)
    (exe_dir / "witcher3.exe").write_bytes(b"MZ")
    (exe_dir / "sl.interposer.dll").write_bytes(b"SL")
    (exe_dir / "nvngx_dlssg.dll").write_bytes(b"G")
    (exe_dir / "amd_fidelityfx_framegeneration_dx12.dll").write_bytes(b"GAME-FSR")
    return GameEntry(
        "w3", "Witcher", "Steam", game_dir, executable=exe_dir / "witcher3.exe",
        upscaler_dlls=[UpscalerDLL("nvngx_dlssg.dll", exe_dir / "nvngx_dlssg.dll", "310.9.1.0", "DLSS FG")],
    )


def _optiscaler_release(mods: Path, with_nukem: bool) -> None:
    release = mods / "OptiScaler"
    release.mkdir()
    (release / "OptiScaler.dll").write_bytes(b"OPTI")
    (release / "amd_fidelityfx_framegeneration_dx12.dll").write_bytes(b"OPTI-FSR")
    (release / "OptiScaler.ini").write_text(
        "[Upscalers]\nDx12Upscaler=auto\n[FrameGen]\nEnabled=auto\nFGInput=auto\nFGOutput=auto\n", encoding="utf-8"
    )
    if with_nukem:
        (release / "dlssg_to_fsr3_amd_is_better.dll").write_bytes(b"NUKEM")


def _ini(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_fsr31_uses_the_games_dlssg_input_on_streamline_games(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _optiscaler_release(mods, with_nukem=False)
    game = _streamline_game(tmp_path)
    exe_dir = game.executable.parent
    assert engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler"), RTX_3060).success
    ini = _ini(exe_dir / "OptiScaler.ini")
    assert "FGInput=dlssg" in ini and "FGOutput=fsrfg" in ini and "Enabled=true" in ini
    assert (exe_dir / "dxgi.dll").read_bytes() == b"OPTI"
    assert engine.restore_game(game).success
    assert (exe_dir / "amd_fidelityfx_framegeneration_dx12.dll").read_bytes() == b"GAME-FSR"
    assert not (exe_dir / "dxgi.dll").exists() and not (exe_dir / "OptiScaler.ini").exists()


def test_nukem_mode_falls_back_to_the_copy_bundled_with_optiscaler(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _optiscaler_release(mods, with_nukem=True)
    game = _streamline_game(tmp_path)
    res = engine.apply_override(game, OverrideSelection("K", "fsr3_nukem", "D"), RTX_3060)
    assert res.success, res.error
    assert any("incluída no OptiScaler" in w for w in res.warnings)
    ini = _ini(game.executable.parent / "OptiScaler.ini")
    assert "FGInput=nukems" in ini and "FGOutput=nukems" in ini
    assert (game.executable.parent / "dlssg_to_fsr3_amd_is_better.dll").is_file()


def test_amd_ini_uses_valid_upscaler_names() -> None:
    radeon = build_gpu_info("AMD Radeon RX 7800 XT", "AMD", 16384, "x", "test")
    from core.override_engine import optiscaler_ini_updates

    updates = optiscaler_ini_updates(OverrideSelection("default", "fsr31_optiscaler"), radeon)
    assert set(updates["Upscalers"].values()) == {"fsr31"}


def test_mods_turn_off_nvidia_app_dll_overrides_and_restore_them(tmp_path: Path) -> None:
    from core.override_engine import (
        DRS_DLSS_FG_DLL_OVERRIDE,
        DRS_DLSS_SR_DLL_OVERRIDE,
        DRS_STREAMLINE_OVERRIDE,
    )

    driver = FakeDrs()
    driver.current = {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1, DRS_DLSS_SR_PRESET_LETTER: 11}
    engine, mods = _engine(tmp_path, drs=lambda: driver)
    _optiscaler_release(mods, with_nukem=True)
    game = _streamline_game(tmp_path)
    res = engine.apply_override(game, OverrideSelection("K", "fsr3_nukem", "D"), RTX_3060)
    assert res.success, res.error
    assert driver.current[DRS_DLSS_SR_DLL_OVERRIDE] == 0
    assert driver.current[DRS_DLSS_FG_DLL_OVERRIDE] == 0
    assert driver.current[DRS_STREAMLINE_OVERRIDE] == 0
    assert any("NVIDIA App" in w for w in res.warnings)
    assert engine.restore_game(game).success
    assert driver.current == {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1, DRS_DLSS_SR_PRESET_LETTER: 11}


def _remix_game(tmp_path: Path) -> GameEntry:
    game_dir = tmp_path / "PortalRTX"
    trex = game_dir / "bin" / ".trex"
    trex.mkdir(parents=True)
    (game_dir / "hl2.exe").write_bytes(b"MZ32")
    (trex / "NvRemixBridge.exe").write_bytes(b"MZ64")
    (trex / "nvngx_dlssg.dll").write_bytes(b"G")
    return GameEntry("portal", "Portal with RTX", "Steam", game_dir, executable=game_dir / "hl2.exe")


def test_remix_games_target_the_bridge_process(tmp_path: Path) -> None:
    driver = FakeDrs()
    engine, mods = _engine(tmp_path, drs=lambda: driver)
    _optiscaler_release(mods, with_nukem=True)
    game = _remix_game(tmp_path)
    trex = game.install_dir / "bin" / ".trex"

    for mode in ("fsr3_nukem", "fsr31_optiscaler"):
        res = engine.apply_override(game, OverrideSelection("K", mode, "D"), RTX_3060)
        assert not res.success and "RTX Remix" in res.error
    assert not any(trex.glob("*.ini")) and not (trex / "version.dll").exists()

    staged = []
    driver.stage = lambda exe, profile, values: staged.append(exe) or {
        "executable": str(exe), "profile": profile, "created": False, "values": {str(k): None for k in values},
    }
    res = engine.apply_override(game, OverrideSelection("K", "none", "D"), RTX_3060)
    assert res.success, res.error
    assert staged and Path(staged[0]).name == "NvRemixBridge.exe"
    assert any("RTX Remix" in w for w in res.warnings)


def test_restore_removes_the_ini_optiscaler_rewrote_at_runtime(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _optiscaler_release(mods, with_nukem=True)
    game = _streamline_game(tmp_path)
    trex = game.executable.parent
    assert engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "D"), RTX_3060).success
    (trex / "OptiScaler.ini").write_text("[XeFG]\nSaved=by OptiScaler\n", encoding="utf-8")
    res = engine.restore_game(game)
    assert res.success, res.error
    assert not (trex / "OptiScaler.ini").exists()
    assert not any("OptiScaler.ini" in w for w in res.warnings)
