"""Headless PySide6 smoke tests for MainWindow, Live Inspector, Anti-Cheat UI lock, and Dry-Run."""

import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.gpu_detector import build_gpu_info
from core.paths import get_app_paths
from core.scanner import GameEntry
from core.security import AntiCheatReport
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_main_window_live_inspector_anticheat_and_dry_run(tmp_path: Path) -> None:
    _get_qapp()
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_DATA_HOME": str(tmp_path / "data")}
    paths = get_app_paths(platform_override="win32", env_override=env)
    gpu = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")

    win = MainWindow(paths=paths, gpu_info=gpu, platform_override="win32", auto_scan=False)
    clean_dir = tmp_path / "Witcher3"
    clean_dir.mkdir()
    ac_dir = tmp_path / "Valorant"
    ac_dir.mkdir()

    games = [
        GameEntry(game_id="w3", name="The Witcher 3", source="Steam", install_dir=clean_dir),
        GameEntry(
            game_id="val",
            name="Valorant",
            source="Pasta Custom",
            install_dir=ac_dir,
            anti_cheat=AntiCheatReport(detected=True, systems=("Vanguard",)),
        ),
    ]
    win.set_games_for_testing(games)
    assert win.games_table.rowCount() == 2

    # Dropdown changes update Live Inspector
    win.dlss_sr_combo.setCurrentIndex(win.dlss_sr_combo.findData("M"))
    assert "Preset M" in win.inspector_card.title_label.text()

    win.frame_gen_combo.setCurrentIndex(win.frame_gen_combo.findData("fsr31_optiscaler"))
    assert "OptiScaler" in win.inspector_card.title_label.text()
    assert win.fg_multiplier_combo.isEnabled() is False  # FSR 3 modes only generate 2x

    win.frame_gen_combo.setCurrentIndex(win.frame_gen_combo.findData("dlss_fg_sm86"))
    assert win.fg_multiplier_combo.isEnabled() is True
    assert win.current_selection().fg_multiplier == 2
    win.fg_multiplier_combo.setCurrentIndex(win.fg_multiplier_combo.findData(4))
    assert win.current_selection().fg_multiplier == 4
    win.frame_gen_combo.setCurrentIndex(win.frame_gen_combo.findData("fsr31_optiscaler"))

    # Selecting Anti-Cheat game disables Apply button
    win.games_table.selectRow(1)
    assert win.apply_btn.isEnabled() is False

    # Selecting clean game + Dry-Run executes safely
    win.games_table.selectRow(0)
    assert win.apply_btn.isEnabled() is True
    win.dry_run_checkbox.setChecked(True)
    win._on_apply_clicked()
    assert win.apply_btn.isEnabled() is False  # busy while the engine runs off the GUI thread
    win._task.wait_for_testing()
    assert "[DRY-RUN]" in win.log_console.toPlainText()
    assert win.apply_btn.isEnabled() is True
    win.close()


def test_cli_diagnostics_flag() -> None:
    proc = subprocess.run(
        [sys.executable, "main.py", "--diagnostics"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert "gpu" in data and "paths" in data and "system" in data


def test_minecraft_tab_lists_instances_and_installs_in_dry_run(tmp_path: Path) -> None:
    import zipfile

    from core.minecraft_scanner import LAUNCHER_CURSEFORGE, scan_instances

    _get_qapp()
    env = {"LOCALAPPDATA": str(tmp_path / "local")}
    paths = get_app_paths(platform_override="win32", env_override=env)
    gpu = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")
    win = MainWindow(paths=paths, gpu_info=gpu, platform_override="win32", auto_scan=False)
    panel = win.minecraft_panel

    root = tmp_path / "Instances"
    for name, forge in (("ATM9", "47.4.0"), ("Nightfall", "47.4.4")):
        inst = root / name
        (inst / "mods").mkdir(parents=True)
        (inst / "minecraftinstance.json").write_text(json.dumps({
            "name": name, "gameVersion": "1.20.1",
            "baseModLoader": {"forgeVersion": forge, "type": 1},
        }), encoding="utf-8")
        with zipfile.ZipFile(inst / "mods" / "oculus.jar", "w") as archive:
            archive.writestr("META-INF/mods.toml", '[[mods]]\nmodId="oculus"\nversion="1.8.0"\n')

    panel.set_instances(scan_instances([(LAUNCHER_CURSEFORGE, root)]))
    assert win.tabs.count() == 2
    assert panel.table.rowCount() == 2
    assert panel.table.item(0, 3).text() == "Falta baixar"
    assert panel.table.item(1, 3).text() == "Bloqueado"
    panel.table.selectRow(0)
    assert "ATM9" in panel.name_label.text()
    assert "Falta baixar" in panel.files_label.text()
    assert panel.apply_btn.isEnabled() is False
    assert panel.download_btn.isEnabled() is True
    assert "DLSS" in panel.settings_label.text()
    win.close()


def test_offline_release_button_for_anti_cheat_games(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    _get_qapp()
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "XDG_DATA_HOME": str(tmp_path / "data")}
    paths = get_app_paths(platform_override="win32", env_override=env)
    gpu = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")
    win = MainWindow(paths=paths, gpu_info=gpu, platform_override="win32", auto_scan=False)
    (tmp_path / "Clean").mkdir()
    (tmp_path / "Lords").mkdir()
    win.set_games_for_testing([
        GameEntry(game_id="clean", name="Clean", source="Steam", install_dir=tmp_path / "Clean"),
        GameEntry(
            game_id="lotf", name="Lords of the Fallen", source="Executável Avulso",
            install_dir=tmp_path / "Lords",
            anti_cheat=AntiCheatReport(detected=True, systems=("EasyAntiCheat",)),
        ),
    ])

    win.games_table.selectRow(0)
    assert win.offline_btn.isHidden()

    win.games_table.selectRow(1)
    assert not win.offline_btn.isHidden() and win.offline_btn.text() == "Liberar offline"
    assert win.apply_btn.isEnabled() is False

    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.No)
    win._on_offline_clicked()
    assert win.apply_btn.isEnabled() is False

    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._on_offline_clicked()
    assert win.config_manager.is_offline_game("lotf")
    assert win.apply_btn.isEnabled() is True
    assert win.offline_btn.text() == "Bloquear de novo"
    assert "Liberado offline" in win.games_table.item(1, 3).text()

    win._on_offline_clicked()
    assert not win.config_manager.is_offline_game("lotf")
    assert win.apply_btn.isEnabled() is False
