"""Tests for Windows/Linux override engine, anti-cheat guard, and Proton DRS generator."""

import json
from pathlib import Path

import pytest

from core.backup import BackupManager
from core.gpu_detector import build_gpu_info
from core.override_engine import (
    DRS_DLSS_RR_PRESET_LETTER,
    DRS_DLSS_SR_DLL_OVERRIDE,
    DRS_DLSS_SR_PRESET_LETTER,
    OverrideEngine,
    OverrideSelection,
    apply_to_heroic_config,
    apply_to_lutris_config,
    generate_proton_env_vars,
    generate_proton_launch_command,
)
from core.paths import ensure_directories, get_app_paths
from core.scanner import GameEntry, UserConfigManager
from core.security import AntiCheatReport


def _make_engine(tmp_path: Path, platform_override: str) -> tuple[OverrideEngine, Path]:
    env = {
        "LOCALAPPDATA": str(tmp_path / "local"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }
    paths = ensure_directories(get_app_paths(platform_override=platform_override, env_override=env))
    backup = BackupManager(paths.backups_dir)
    cfg = UserConfigManager(paths.config_file)
    def unexpected_driver_session():
        pytest.fail("Unit tests must inject a fake DRS session.")

    return OverrideEngine(
        paths, backup, cfg, platform_override=platform_override,
        drs_session_factory=unexpected_driver_session,
    ), paths.mods_repo_dir


def test_engine_blocks_anti_cheat_games(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "win32")
    gpu = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "566.14", "test")
    game_dir = tmp_path / "ACGame"
    game_dir.mkdir()
    game = GameEntry(
        game_id="ac_1",
        name="Competitive Shooter",
        source="Steam",
        install_dir=game_dir,
        anti_cheat=AntiCheatReport(detected=True, systems=("EasyAntiCheat",)),
    )
    res = engine.apply_override(game, OverrideSelection("K", "none", "D"), gpu)
    assert res.success is False
    assert "Anti-Cheat" in res.error


def test_engine_enforces_gpu_tier_guards(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "win32")
    game_dir = tmp_path / "SinglePlayer"
    game_dir.mkdir()
    game = GameEntry(game_id="sp_1", name="SP Game", source="Steam", install_dir=game_dir)

    rtx3060 = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "566.14", "test")
    res_fg = engine.apply_override(game, OverrideSelection("K", "native_dlss_fg", "D"), rtx3060)
    assert res_fg.success is False
    assert "RTX 20/30" in res_fg.error

    rx7800 = build_gpu_info("AMD Radeon RX 7800 XT", "AMD", 16384, "Mesa", "test")
    res_nv = engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "default"), rx7800)
    assert res_nv.success is False
    assert "AMD/Intel" in res_nv.error


def test_windows_optiscaler_dry_run_apply_and_restore(tmp_path: Path) -> None:
    engine, mods_repo = _make_engine(tmp_path, "win32")
    (mods_repo / "OptiScaler.dll").write_bytes(b"OPTISCALER_BIN")
    game_dir = tmp_path / "Witcher3"
    game_dir.mkdir()
    exe = game_dir / "witcher3.exe"
    exe.write_bytes(b"MZ")

    rtx3060 = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "566.14", "test")
    game = GameEntry(game_id="w3", name="Witcher 3", source="Steam", install_dir=game_dir, executable=exe)
    sel = OverrideSelection("K", "fsr31_optiscaler", "D")

    dry = engine.apply_override(game, sel, rtx3060, dry_run=True)
    assert dry.success is True
    assert not (game_dir / "OptiScaler.ini").exists()
    assert not (game_dir / "dxgi.dll").exists()

    real = engine.apply_override(game, sel, rtx3060, dry_run=False)
    assert real.success is True
    assert (game_dir / "OptiScaler.ini").exists()
    # OptiScaler only loads when renamed to a proxy DLL
    assert (game_dir / "dxgi.dll").read_bytes() == b"OPTISCALER_BIN"
    assert not (game_dir / "OptiScaler.dll").exists()

    restored = engine.restore_game(game, dry_run=False)
    assert restored.success is True
    assert not (game_dir / "OptiScaler.ini").exists()
    assert not (game_dir / "dxgi.dll").exists()


def test_linux_proton_command_and_heroic_lutris_injection(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "linux")
    rtx4070 = build_gpu_info("NVIDIA GeForce RTX 4070", "NVIDIA", 12288, "565.57", "test")
    sel = OverrideSelection("K", "native_dlss_fg", "F")
    cmd = generate_proton_launch_command(sel, rtx4070)
    assert "PROTON_ENABLE_NVAPI=1" in cmd
    assert "PROTON_ENABLE_NGX_UPDATER=1" in cmd
    assert "NGX_DLSS_SR_OVERRIDE=on" in cmd
    assert "NGX_DLSS_SR_OVERRIDE_RENDER_PRESET_SELECTION=render_preset_k" in cmd
    assert "NGX_DLSS_RR_OVERRIDE_RENDER_PRESET_SELECTION=render_preset_f" in cmd
    assert "NGX_DLSS_FG_OVERRIDE=on" in cmd
    assert cmd.endswith("%command%")

    game_dir = tmp_path / "CP2077"
    game_dir.mkdir()
    game = GameEntry(game_id="cp", name="Cyberpunk 2077", source="Heroic", install_dir=game_dir)
    res = engine.apply_override(game, sel, rtx4070, dry_run=False)
    assert res.success is True
    assert "%command%" in res.proton_launch_command

    # Heroic JSON injection
    heroic_cfg = tmp_path / "heroic"
    (heroic_cfg / "GamesConfig").mkdir(parents=True)
    (heroic_cfg / "GamesConfig" / "cp_app.json").write_text(
        json.dumps({"cp_app": {"enviromentOptions": []}}), encoding="utf-8"
    )
    env_vars = generate_proton_env_vars(sel, rtx4070)
    updated_heroic = apply_to_heroic_config(heroic_cfg, "cp_app", env_vars)
    assert updated_heroic is not None
    assert "PROTON_ENABLE_NVAPI" in updated_heroic.read_text(encoding="utf-8")

    # Lutris YAML injection
    lutris_yaml = tmp_path / "cp2077.yml"
    lutris_yaml.write_text("game:\n  exe: cp2077.exe\n", encoding="utf-8")
    updated_lutris = apply_to_lutris_config(lutris_yaml, env_vars)
    assert updated_lutris is not None
    assert "DXVK_NVAPI_DRS_SETTINGS" in updated_lutris.read_text(encoding="utf-8")


def test_lutris_injection_targets_system_env_block(tmp_path: Path) -> None:
    yml = tmp_path / "game.yml"
    yml.write_text(
        "game:\n  exe: a.exe\nsystem:\n  gamemode: true\nwine:\n  version: proton\n",
        encoding="utf-8",
    )
    apply_to_lutris_config(yml, {"FOO": "1"})
    lines = yml.read_text(encoding="utf-8").splitlines()
    assert lines[lines.index("system:") + 1 :][:3] == ["  gamemode: true", "  env:", "    FOO: '1'"]
    assert lines[-2:] == ["wine:", "  version: proton"]

    # Re-applying replaces the value instead of duplicating the key
    apply_to_lutris_config(yml, {"FOO": "2"})
    text = yml.read_text(encoding="utf-8")
    assert text.count("FOO:") == 1 and "FOO: '2'" in text


def _rtx(model: str = "NVIDIA GeForce RTX 3060"):
    return build_gpu_info(model, "NVIDIA", 12288, "566.14", "test")


class FakeDrs:
    def __init__(self):
        self.current = {DRS_DLSS_SR_PRESET_LETTER: 6, 99: 10}
        self.staged = {}
        self.fail_save = False

    def __enter__(self):
        self.staged = self.current.copy()
        return self

    def __exit__(self, *_exc):
        pass

    def stage(self, executable, profile, values):
        previous = {str(key): self.staged.get(key) for key in values}
        self.staged.update(values)
        return {
            "executable": str(executable), "profile": profile, "created": False, "values": previous,
        }

    def stage_restore(self, baseline):
        for key, value in baseline["values"].items():
            if value is None:
                self.staged.pop(int(key), None)
            else:
                self.staged[int(key)] = value

    def save(self):
        if self.fail_save:
            self.fail_save = False
            raise OSError("Driver indisponível")
        self.current = self.staged.copy()


def test_windows_drs_restores_previous_values_after_switching(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "win32")
    driver = FakeDrs()
    engine.drs_session_factory = lambda: driver
    exe = tmp_path / "game.exe"
    exe.touch()
    game = GameEntry(game_id="game", name="Game", source="Steam", install_dir=tmp_path, executable=exe)

    assert engine.apply_override(game, OverrideSelection("K", "none", "D"), _rtx()).success
    assert driver.current[DRS_DLSS_SR_DLL_OVERRIDE] == 1
    assert driver.current[DRS_DLSS_SR_PRESET_LETTER] == 11
    assert driver.current[DRS_DLSS_RR_PRESET_LETTER] == 4
    assert engine.apply_override(game, OverrideSelection("M"), _rtx()).success
    assert DRS_DLSS_RR_PRESET_LETTER not in driver.current
    assert driver.current[DRS_DLSS_SR_PRESET_LETTER] == 13
    assert engine.restore_game(game).success
    assert driver.current == {DRS_DLSS_SR_PRESET_LETTER: 6, 99: 10}


def test_failed_drs_save_does_not_mark_profile_as_applied(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "win32")
    driver = FakeDrs()
    driver.fail_save = True
    engine.drs_session_factory = lambda: driver
    exe = tmp_path / "game.exe"
    exe.touch()
    game = GameEntry(game_id="game", name="Game", source="Steam", install_dir=tmp_path, executable=exe)
    result = engine.apply_override(game, OverrideSelection("K"), _rtx())

    assert not result.success
    assert "Driver indisponível" in result.error
    assert driver.current == {DRS_DLSS_SR_PRESET_LETTER: 6, 99: 10}
    assert engine.config.get_applied_profile(game.game_id) is None
    assert not engine.backup.has_backup(game.game_id)


def test_optiscaler_release_folder_template_and_mode_switch(tmp_path: Path) -> None:
    engine, mods_repo = _make_engine(tmp_path, "linux")
    rel = mods_repo / "OptiScaler"
    rel.mkdir()
    (rel / "OptiScaler.dll").write_bytes(b"OPTI")
    (rel / "libxess.dll").write_bytes(b"XESS")
    (rel / "setup_windows.bat").write_text("echo", encoding="utf-8")
    (rel / "OptiScaler.ini").write_text(
        "[Upscalers]\n; comment\nDx12Upscaler=auto\n\n[FrameGen]\nFGInput=auto\nFGOutput=auto\n\n[Menu]\nShortcutKey=auto\n",
        encoding="utf-8",
    )
    nukem = mods_repo / "dlssg-to-fsr3"
    nukem.mkdir()
    (nukem / "dlssg_to_fsr3_amd_is_better.dll").write_bytes(b"NUKEM")
    (nukem / "version.dll").write_bytes(b"PROXY")

    game_dir = tmp_path / "W3"
    game_dir.mkdir()
    exe = game_dir / "witcher3.exe"
    exe.write_bytes(b"MZ")
    game = GameEntry(game_id="w3", name="W3", source="Steam", install_dir=game_dir, executable=exe)

    res = engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "default"), _rtx())
    assert res.success is True
    assert (game_dir / "dxgi.dll").read_bytes() == b"OPTI"
    assert (game_dir / "libxess.dll").exists()
    assert not (game_dir / "setup_windows.bat").exists()
    ini = (game_dir / "OptiScaler.ini").read_text(encoding="utf-8")
    assert "; comment" in ini and "ShortcutKey=auto" in ini
    assert "Dx12Upscaler=dlss" in ini
    assert "FGInput=upscaler" in ini and "FGOutput=fsrfg" in ini
    assert "RenderPresetOverride=true" in ini and "RenderPresetQuality=11" in ini
    assert 'WINEDLLOVERRIDES="dxgi=n,b"' in res.proton_launch_command

    # Switching to dlssg-to-fsr3 removes every OptiScaler file first
    res2 = engine.apply_override(game, OverrideSelection("K", "fsr3_nukem", "default"), _rtx())
    assert res2.success is True
    assert not (game_dir / "dxgi.dll").exists()
    assert not (game_dir / "libxess.dll").exists()
    assert not (game_dir / "OptiScaler.ini").exists()
    assert (game_dir / "dlssg_to_fsr3_amd_is_better.dll").exists()
    assert (game_dir / "version.dll").exists()
    assert 'WINEDLLOVERRIDES="version=n,b"' in res2.proton_launch_command
    assert any("nvngx_dlssg.dll" in w for w in res2.warnings)

    assert engine.restore_game(game).success is True
    assert sorted(p.name for p in game_dir.iterdir()) == ["witcher3.exe"]


def test_missing_mod_fails_real_apply(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "linux")
    game_dir = tmp_path / "G"
    game_dir.mkdir()
    game = GameEntry(game_id="g", name="G", source="Steam", install_dir=game_dir)
    res = engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "default"), _rtx())
    assert res.success is False
    assert "OptiScaler" in res.error
    assert list(game_dir.iterdir()) == []


def test_launcher_simulation_apply_switch_and_restore(tmp_path: Path) -> None:
    engine, mods = _make_engine(tmp_path, "linux")
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    launcher_dir = tmp_path / "heroic"
    config_dir = launcher_dir / "GamesConfig"
    config_dir.mkdir(parents=True)
    settings = config_dir / "app.json"
    original = (
        b'{"app":{"enviromentOptions":[{"key":"EXISTING","value":"42"},'
        b'{"key":"WINEDLLOVERRIDES","value":"xaudio2_7,dxgi=b"}]}}'
    )
    settings.write_bytes(original)
    (mods / "OptiScaler.dll").write_bytes(b"DLL")
    game = GameEntry(
        "game", "Game", "Heroic", game_dir, store_app_id="app",
        store_metadata={"heroic_config_dir": str(launcher_dir)},
    )
    selection = OverrideSelection("K", "fsr31_optiscaler")
    assert engine.apply_override(game, selection, _rtx(), True, apply_launcher=True).success
    assert settings.read_bytes() == original
    assert engine.apply_override(game, selection, _rtx(), apply_launcher=True).success
    assert "xaudio2_7=b;dxgi=n,b" in settings.read_text(encoding="utf-8")
    assert (game_dir / "dxgi.dll").is_file()
    assert engine.apply_override(game, OverrideSelection("M"), _rtx()).success
    assert "xaudio2_7,dxgi=b" in settings.read_text(encoding="utf-8")
    assert not (game_dir / "dxgi.dll").is_file()
    assert engine.restore_game(game).success
    assert settings.read_bytes() == original


def test_launcher_block_checks_files_added_after_scanning(tmp_path: Path) -> None:
    engine, _ = _make_engine(tmp_path, "linux")
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    marker = game_dir.joinpath(*["Data"] * 6, "EasyAntiCheat")
    marker.mkdir(parents=True)
    config = tmp_path / "game.yml"
    config.write_text("system: {}\n", encoding="utf-8")
    game = GameEntry("game", "Game", "Lutris", game_dir, store_metadata={"lutris_yaml": str(config)})
    result = engine.apply_override(game, OverrideSelection("K"), _rtx(), apply_launcher=True)
    assert not result.success
    assert "Anti-Cheat" in result.error
    assert config.read_text(encoding="utf-8") == "system: {}\n"


def test_apply_rolls_back_incomplete_mod_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import override_engine

    engine, mods = _make_engine(tmp_path, "linux")
    (mods / "OptiScaler.dll").write_bytes(b"MOD")
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    proxy = game_dir / "dxgi.dll"
    proxy.write_bytes(b"ORIGINAL")
    game = GameEntry("game", "Game", "Steam", game_dir)
    write = override_engine.atomic_write

    def fail_ini(path, writer):
        if path.name == "OptiScaler.ini":
            raise PermissionError("Falha de gravação simulada")
        write(path, writer)

    monkeypatch.setattr(override_engine, "atomic_write", fail_ini)
    selected = OverrideSelection("K", "fsr31_optiscaler")
    result = engine.apply_override(game, selected, _rtx())
    assert not result.success
    assert "revertidos" in result.error
    assert proxy.read_bytes() == b"ORIGINAL"
    assert not engine.backup.has_backup(game.game_id)
    assert engine.config.get_applied_profile(game.game_id) is None


def test_lutris_flow_yaml_preserves_other_settings(tmp_path: Path) -> None:
    config = tmp_path / "game.yml"
    config.write_text("system: {env: {ORIGINAL: 'yes'}} # keep\n", encoding="utf-8")
    assert apply_to_lutris_config(config, {"NEW": "'value'"}) == config
    from ruamel.yaml import YAML

    text = config.read_text(encoding="utf-8")
    assert "# keep" in text
    assert YAML(typ="safe").load(text)["system"]["env"] == {"ORIGINAL": "yes", "NEW": "'value'"}


def test_nukem_release_uses_the_same_proxy_in_preview_and_apply(tmp_path: Path) -> None:
    engine, mods = _make_engine(tmp_path, "linux")
    variant = mods / "dlssg-to-fsr3" / "dll_winhttp"
    variant.mkdir(parents=True)
    (variant / "dlssg_to_fsr3_amd_is_better.dll").touch()
    (variant / "winhttp.dll").touch()
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    game = GameEntry("game", "Game", "Steam", game_dir)
    selection = OverrideSelection("K", "fsr3_nukem")
    preview = engine.preview_proton(selection, _rtx())
    result = engine.apply_override(game, selection, _rtx())

    assert result.success
    assert (game_dir / "winhttp.dll").exists()
    assert result.proton_launch_command == preview
    assert 'WINEDLLOVERRIDES="winhttp=n,b"' in preview
