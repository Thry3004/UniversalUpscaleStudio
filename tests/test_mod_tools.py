"""Tests for mod log diagnosis, release import and background engine tasks."""

from __future__ import annotations

import os
import subprocess
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.mod_diagnostics import (
    STATUS_BLOCKED,
    STATUS_FG_ACTIVE,
    STATUS_LOADED,
    STATUS_NO_LOGS,
    STATUS_STALE,
    diagnose,
)
from core.mod_import import find_7zip, import_release

OPTI_LOG_OK = (
    "[16:23:47.000] [I] FrameGen.FGInput: nukems\n[16:23:47.001] [I] FrameGen.FGOutput: nukems\n"
    "[16:23:49.000] [I] ota.cpp:699[readOTAOverrideDRS] Read SL_DLSS_OVERRIDE DRS key (app profile): 0\n"
    "[16:23:50.000] [I] RunVersionCheck OptiScaler is up to date (current 0.9.5)\n"
    "[16:24:03.000] [W] FGHooks::CreateSwapChainForHwnd Can't init FG Feature or invalid FGOutput setting!\n"
)
NUKEM_LOG_ACTIVE = (
    "[17:33:24] [warning] dlssg-to-fsr3 v0.130 loaded. AMD FSR 3.1 Frame Generation will replace ...\n"
    "[17:35:35] [info] NVSDK_NGX_D3D12_CreateFeature: Succeeded.\n"
    "[17:35:37] [info] NVSDK_NGX_D3D12_EvaluateFeature: Succeeded.\n"
)


def _logs(tmp_path: Path, opti: str | None, nukem: str | None) -> Path:
    if opti is not None:
        (tmp_path / "OptiScaler.log").write_text(opti, encoding="utf-8")
    if nukem is not None:
        (tmp_path / "dlssg_to_fsr3.log").write_text(nukem, encoding="utf-8")
    return tmp_path


def test_diagnosis_states(tmp_path: Path) -> None:
    assert diagnose(tmp_path).status == STATUS_NO_LOGS

    (tmp_path / "a").mkdir()
    active = diagnose(_logs(tmp_path / "a", OPTI_LOG_OK, NUKEM_LOG_ACTIVE))
    assert active.status == STATUS_FG_ACTIVE
    assert any("0.9.5" in d for d in active.details) and any("0.130" in d for d in active.details)

    (tmp_path / "b").mkdir()
    blocked = diagnose(_logs(tmp_path / "b", OPTI_LOG_OK.replace("(app profile): 0", "(app profile): 1"), None))
    assert blocked.status == STATUS_BLOCKED and "Streamline" in blocked.summary

    (tmp_path / "c").mkdir()
    loaded = diagnose(_logs(tmp_path / "c", OPTI_LOG_OK, NUKEM_LOG_ACTIVE.split("\n")[0]))
    assert loaded.status == STATUS_LOADED  # "Can't init FG" is expected in nukems mode

    (tmp_path / "d").mkdir()
    fsrfg_failed = diagnose(_logs(tmp_path / "d", OPTI_LOG_OK.replace("FGOutput: nukems", "FGOutput: fsrfg"), None))
    assert fsrfg_failed.status == STATUS_BLOCKED

    stale = diagnose(tmp_path / "a", applied_at=datetime.now() + timedelta(minutes=5))
    assert stale.status == STATUS_STALE


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def test_import_optiscaler_release_and_keep_previous(tmp_path: Path) -> None:
    repo = tmp_path / "mods_repo"
    archive = _zip(tmp_path / "Optiscaler_0.9.5.zip", {
        "Optiscaler_0.9.5/OptiScaler.dll": b"OPTI", "Optiscaler_0.9.5/OptiScaler.ini": b"[FrameGen]\n",
        "Optiscaler_0.9.5/D3D12_Optiscaler/D3D12Core.dll": b"D3D",
    })
    (repo / "OptiScaler").mkdir(parents=True)
    (repo / "OptiScaler" / "OptiScaler.dll").write_bytes(b"OLD")
    res = import_release(archive, repo)
    assert res.success, res.error
    assert (repo / "OptiScaler" / "OptiScaler.dll").read_bytes() == b"OPTI"
    assert (repo / "OptiScaler" / "D3D12_Optiscaler" / "D3D12Core.dll").is_file()
    kept = list(repo.glob("OptiScaler.anterior-*"))
    assert len(kept) == 1 and (kept[0] / "OptiScaler.dll").read_bytes() == b"OLD"
    assert not list(repo.glob(".importando-*"))


def test_import_nukem_universal_layout(tmp_path: Path) -> None:
    repo = tmp_path / "mods_repo"
    archive = _zip(tmp_path / "dlssg-to-fsr3-0.130.zip", {
        "dll_version/dlssg_to_fsr3_amd_is_better.dll": b"N", "dll_version/version.dll": b"V",
        "dll_winhttp/dlssg_to_fsr3_amd_is_better.dll": b"N", "dll_winhttp/winhttp.dll": b"W",
        "READ ME.txt": b"x",
    })
    res = import_release(archive, repo)
    assert res.success, res.error
    assert (repo / "dlssg-to-fsr3" / "dll_version" / "version.dll").is_file()


def test_import_rejects_unsafe_or_unknown_archives(tmp_path: Path) -> None:
    repo = tmp_path / "mods_repo"
    evil = _zip(tmp_path / "evil.zip", {"../outside.dll": b"x", "OptiScaler.dll": b"x"})
    res = import_release(evil, repo)
    assert not res.success and "inseguro" in res.error
    assert not (tmp_path / "outside.dll").exists()
    unknown = _zip(tmp_path / "other.zip", {"readme.txt": b"x"})
    assert "não parece" in import_release(unknown, repo).error
    assert not list(repo.glob(".importando-*"))


def test_import_minecraft_files_go_to_the_minecraft_folder(tmp_path: Path) -> None:
    repo = tmp_path / "mods_repo"
    jar = _zip(tmp_path / "super_resolution.jar", {"META-INF/mods.toml": b""})
    pack = _zip(tmp_path / "Sundial Lite v1.3.0.zip", {"shaders/shaders.properties": b""})
    assert import_release(jar, repo).success and import_release(pack, repo).success
    assert (repo / "minecraft" / "super_resolution.jar").is_file()
    assert (repo / "minecraft" / "Sundial Lite v1.3.0.zip").is_file()


def test_import_7z_with_the_installed_7zip(tmp_path: Path) -> None:
    seven_zip = find_7zip()
    if seven_zip is None:
        pytest.skip("7-Zip not available")
    src = tmp_path / "src" / "Optiscaler"
    src.mkdir(parents=True)
    (src / "OptiScaler.dll").write_bytes(b"OPTI")
    archive = tmp_path / "opti.7z"
    proc = subprocess.run([str(seven_zip), "a", str(archive), str(src)], capture_output=True, check=False)
    if proc.returncode != 0:
        pytest.skip("7-Zip could not create an archive here")
    res = import_release(archive, tmp_path / "mods_repo")
    assert res.success, res.error
    assert (tmp_path / "mods_repo" / "OptiScaler" / "OptiScaler.dll").read_bytes() == b"OPTI"


def test_restore_removes_mod_logs_and_diagnose_reports(tmp_path: Path) -> None:
    from core.override_engine import OverrideSelection
    from tests.test_robustness import (
        RTX_3060,
        FakeDrs,
        _engine,
        _optiscaler_release,
        _streamline_game,
    )

    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _optiscaler_release(mods, with_nukem=True)
    game = _streamline_game(tmp_path)
    assert engine.diagnose(game) is None
    assert engine.apply_override(game, OverrideSelection("K", "fsr3_nukem"), RTX_3060).success
    exe_dir = game.executable.parent
    ini = (exe_dir / "OptiScaler.ini").read_text(encoding="utf-8")
    assert "LogToFile=true" in ini and "LogLevel=2" in ini
    assert engine.diagnose(game).status == STATUS_NO_LOGS
    time.sleep(0.05)
    _logs(exe_dir, OPTI_LOG_OK, NUKEM_LOG_ACTIVE)
    os.utime(exe_dir / "OptiScaler.log")
    assert engine.diagnose(game).status == STATUS_FG_ACTIVE
    assert engine.restore_game(game).success
    assert not (exe_dir / "OptiScaler.log").exists() and not (exe_dir / "dlssg_to_fsr3.log").exists()


def test_minecraft_install_runs_in_the_background(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from core.gpu_detector import build_gpu_info
    from core.minecraft_scanner import LAUNCHER_CURSEFORGE, scan_instances
    from core.paths import get_app_paths
    from tests.test_minecraft import _curseforge_instance
    from ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None
    paths = get_app_paths(platform_override="win32", env_override={"LOCALAPPDATA": str(tmp_path / "local")})
    gpu = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")
    win = MainWindow(paths=paths, gpu_info=gpu, platform_override="win32", auto_scan=False)
    panel = win.minecraft_panel
    _curseforge_instance(tmp_path / "Instances", "Pack")
    panel.set_instances(scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")]))
    panel.table.selectRow(0)
    panel.dry_run_checkbox.setChecked(True)
    panel._on_apply()
    assert panel.is_busy
    panel._task.wait_for_testing()
    assert not panel.is_busy
    assert "Instalando em Pack" in win.log_console.toPlainText()
    win.close()
