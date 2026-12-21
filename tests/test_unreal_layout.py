"""Unreal Engine games added through the root bootstrapper exe (e.g. Clair Obscur: Expedition 33)."""

from __future__ import annotations

from pathlib import Path

from core.override_engine import (
    DRS_DLSS_SR_DLL_OVERRIDE,
    DRS_DLSS_SR_PRESET_LETTER,
    DRS_STREAMLINE_OVERRIDE,
    OverrideSelection,
)
from core.scanner import scan_single_executable, unreal_shipping_executable
from tests.test_dlssg_sm86 import _sm86_release
from tests.test_robustness import RTX_3060, FakeDrs, _engine

PLUGINS = ("Sandfall", "Plugins", "NVIDIA")


def _unreal_game(root: Path) -> Path:
    """Lay out an UE5 install: bootstrapper at the root, Streamline and DLSS inside Plugins."""
    files = {
        ("Expedition33_Steam.exe",): b"MZ" * 300_000,
        ("Engine", "Binaries", "Win64", "CrashReportClient-Win64-Shipping.exe"): b"MZ",
        ("Sandfall", "Binaries", "Win64", "SandFall-Win64-Shipping.exe"): b"MZ" * 10,
        (*PLUGINS, "StreamlineCore", "Binaries", "ThirdParty", "Win64", "sl.interposer.dll"): b"SL",
        (*PLUGINS, "StreamlineCore", "Binaries", "ThirdParty", "Win64", "nvngx_dlssg.dll"): b"G",
        (*PLUGINS, "DLSS", "Binaries", "ThirdParty", "Win64", "nvngx_dlss.dll"): b"SR",
    }
    for parts, data in files.items():
        path = root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root / "Expedition33_Steam.exe"


def test_bootstrapper_resolves_to_the_shipping_exe_and_plugin_dlls(tmp_path: Path) -> None:
    bootstrapper = _unreal_game(tmp_path / "Clair Obscur")
    shipping = tmp_path / "Clair Obscur" / "Sandfall" / "Binaries" / "Win64" / "SandFall-Win64-Shipping.exe"
    assert unreal_shipping_executable(bootstrapper) == shipping
    assert unreal_shipping_executable(shipping) is None

    game = scan_single_executable(bootstrapper)
    assert game is not None
    assert game.executable == shipping.resolve()
    assert {dll.name for dll in game.upscaler_dlls} >= {"nvngx_dlssg.dll", "nvngx_dlss.dll"}


def test_non_unreal_root_exe_is_kept(tmp_path: Path) -> None:
    game_dir = tmp_path / "Game"
    game_dir.mkdir()
    (game_dir / "game.exe").write_bytes(b"MZ")
    assert unreal_shipping_executable(game_dir / "game.exe") is None


def test_sm86_on_unreal_deploys_beside_shipping_exe_and_keeps_preset(tmp_path: Path) -> None:
    driver = FakeDrs()
    driver.current = {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1}
    engine, mods = _engine(tmp_path, drs=lambda: driver)
    _sm86_release(mods)
    game = scan_single_executable(_unreal_game(tmp_path / "Clair Obscur"))
    exe_dir = game.executable.parent

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "default", 2), RTX_3060)
    assert res.success, res.error
    assert (exe_dir / "version.dll").is_file()
    assert not (game.install_dir / "version.dll").exists()
    # Streamline sits in Plugins\, not next to the exe: the NVIDIA App overrides must still go off
    assert driver.current[DRS_STREAMLINE_OVERRIDE] == 0
    assert driver.current[DRS_DLSS_SR_DLL_OVERRIDE] == 0
    # the chosen DLSS SR preset is applied by the driver to the game's own DLL
    assert driver.current[DRS_DLSS_SR_PRESET_LETTER] == 11
    assert not any("nvngx_dlssg.dll não foi encontrada" in w for w in res.warnings)

    res = engine.restore_game(game)
    assert res.success, res.error
    assert not (exe_dir / "version.dll").exists()
    assert driver.current == {DRS_DLSS_SR_DLL_OVERRIDE: 1, DRS_STREAMLINE_OVERRIDE: 1}
