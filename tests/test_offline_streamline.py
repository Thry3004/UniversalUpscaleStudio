"""Anti-cheat games released for offline play, and the Streamline upgrade for DLSS-G 3.x games.

Modeled on Lords of the Fallen: Unreal Engine 5, Easy Anti-Cheat bootstrapper at the root,
Streamline 2.2.0 with DLSS-G 3.5 inside Plugins\\Streamline.
"""

from __future__ import annotations

from pathlib import Path

from core.override_engine import OverrideSelection
from core.scanner import read_pe_file_version, scan_single_executable
from tests.test_dlssg_sm86 import _sm86_release
from tests.test_robustness import RTX_3060, FakeDrs, _engine
from tests.test_scanner_security import _create_fake_pe_with_version

SL_DIR = ("LOTF2", "Plugins", "Streamline", "Binaries", "ThirdParty", "Win64")
SL_PLUGINS = ("sl.interposer.dll", "sl.common.dll", "sl.dlss_g.dll", "sl.reflex.dll")


def _lotf(root: Path) -> Path:
    (root / "Engine").mkdir(parents=True)
    (root / "EasyAntiCheat").mkdir()
    (root / "EasyAntiCheat" / "EasyAntiCheat_EOS_Setup.exe").write_bytes(b"MZ")
    (root / "LOTF2.exe").write_bytes(b"MZ" * 1000)
    shipping = root / "LOTF2" / "Binaries" / "Win64" / "LOTF2-Win64-Shipping.exe"
    shipping.parent.mkdir(parents=True)
    shipping.write_bytes(b"MZ" * 10)
    sl = root.joinpath(*SL_DIR)
    sl.mkdir(parents=True)
    for name in SL_PLUGINS:
        _create_fake_pe_with_version(sl / name, 2, 2, 0, 0)
    _create_fake_pe_with_version(sl / "nvngx_dlssg.dll", 3, 5, 0, 0)
    return root / "LOTF2.exe"


def _streamline_release(mods: Path, sl_minor: int = 7) -> None:
    release = mods / "streamline"
    release.mkdir(parents=True)
    for name in (*SL_PLUGINS, "sl.pcl.dll"):
        _create_fake_pe_with_version(release / name, 2, sl_minor, 30, 0)
    _create_fake_pe_with_version(release / "nvngx_dlssg.dll", 310, 2, 1, 0)


def test_anti_cheat_game_needs_an_explicit_offline_release(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    game = scan_single_executable(_lotf(tmp_path / "Lords of the Fallen"))
    assert game.anti_cheat.systems == ("EasyAntiCheat",)
    selection = OverrideSelection("K", "dlss_fg_sm86", "default", 2)

    res = engine.apply_override(game, selection, RTX_3060, dry_run=True)
    assert not res.success and "Anti-Cheat" in res.error

    engine.config.set_offline_game(game.game_id, True)
    assert engine.config.is_offline_game(game.game_id)
    res = engine.apply_override(game, selection, RTX_3060, dry_run=True)
    assert res.success, res.error
    assert "offline" in res.warnings[0] and "LOTF2-Win64-Shipping.exe" in res.warnings[0]

    engine.config.set_offline_game(game.game_id, False)
    assert not engine.apply_override(game, selection, RTX_3060, dry_run=True).success


def test_generation_a_streamline_is_upgraded_and_restored(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    _streamline_release(mods)
    game = scan_single_executable(_lotf(tmp_path / "Lords of the Fallen"))
    engine.config.set_offline_game(game.game_id, True)
    sl = game.install_dir.joinpath(*SL_DIR)
    selection = OverrideSelection("K", "dlss_fg_sm86", "default", 2)

    res = engine.apply_override(game, selection, RTX_3060)
    assert res.success, res.error
    assert any("2.2.0.0" in w and "2.7.30.0" in w and "310.2.1.0" in w for w in res.warnings)
    assert read_pe_file_version(sl / "sl.interposer.dll") == "2.7.30.0"
    assert read_pe_file_version(sl / "nvngx_dlssg.dll") == "310.2.1.0"
    assert (sl / "sl.pcl.dll").is_file()  # Streamline 2.5+ splits PCL out of Reflex
    assert (game.executable.parent / "version.dll").is_file()

    # re-applying (as after a rescan that now sees DLSS-G 310) keeps the upgrade
    rescanned = scan_single_executable(game.install_dir / "LOTF2.exe")
    res = engine.apply_override(rescanned, OverrideSelection("K", "dlss_fg_sm86", "default", 3), RTX_3060)
    assert res.success, res.error
    assert read_pe_file_version(sl / "nvngx_dlssg.dll") == "310.2.1.0"

    res = engine.restore_game(rescanned)
    assert res.success, res.error
    assert read_pe_file_version(sl / "sl.interposer.dll") == "2.2.0.0"
    assert read_pe_file_version(sl / "nvngx_dlssg.dll") == "3.5.0.0"
    assert not (sl / "sl.pcl.dll").exists()
    assert not (game.executable.parent / "version.dll").exists()


def test_streamline_upgrade_needs_every_plugin_the_game_ships(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    _streamline_release(mods)
    root = tmp_path / "Lords of the Fallen"
    game_exe = _lotf(root)
    _create_fake_pe_with_version(root.joinpath(*SL_DIR, "sl.dlss.dll"), 2, 2, 0, 0)
    game = scan_single_executable(game_exe)
    engine.config.set_offline_game(game.game_id, True)

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "default", 2), RTX_3060, dry_run=True)
    assert res.success, res.error
    assert any("sl.dlss.dll" in w for w in res.warnings)
    assert not any("sl.interposer.dll" in a for a in res.actions)


def test_older_streamline_release_is_not_used(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    _streamline_release(mods, sl_minor=1)  # 2.1.30 is older than the game's 2.2.0
    game = scan_single_executable(_lotf(tmp_path / "Lords of the Fallen"))
    engine.config.set_offline_game(game.game_id, True)

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "default", 2), RTX_3060, dry_run=True)
    assert res.success, res.error
    assert any("anterior ao 3.10" in w for w in res.warnings)
    assert not any("sl.interposer.dll" in a for a in res.actions)


def test_lords_of_the_fallen_engine_ini_survives_game_rewrites(tmp_path: Path, monkeypatch) -> None:
    local = tmp_path / "localappdata"
    ini = local / "LOTF2" / "Saved" / "Config" / "Windows" / "Engine.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text("[Core.System]\r\nPaths=../../../Engine/Content\r\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    _streamline_release(mods)
    game = scan_single_executable(_lotf(tmp_path / "Lords of the Fallen"))
    engine.config.set_offline_game(game.game_id, True)

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "default", 2), RTX_3060)
    assert res.success, res.error
    assert "r.Streamline.DLSSG.Enable=1" in ini.read_text(encoding="utf-8")
    assert any("esconde a opção" in w for w in res.warnings)

    # Unreal rewrites Engine.ini on exit: other content changes, our key stays
    ini.write_text(
        "[Core.System]\r\nPaths=../../../Engine/Content\r\nPaths=%GAMEDIR%Content\r\n\r\n"
        "[SystemSettings]\r\nr.Streamline.DLSSG.Enable=1\r\n",
        encoding="utf-8",
    )
    res = engine.restore_game(game)
    assert res.success, res.error
    text = ini.read_text(encoding="utf-8")
    assert "r.Streamline.DLSSG.Enable" not in text
    assert "Paths=%GAMEDIR%Content" in text  # the game's own changes are kept


def test_engine_ini_restores_a_previous_value(tmp_path: Path, monkeypatch) -> None:
    local = tmp_path / "localappdata"
    ini = local / "LOTF2" / "Saved" / "Config" / "Windows" / "Engine.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text("[SystemSettings]\r\nr.Streamline.DLSSG.Enable=0\r\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    _streamline_release(mods)
    game = scan_single_executable(_lotf(tmp_path / "Lords of the Fallen"))
    engine.config.set_offline_game(game.game_id, True)

    assert engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "default", 2), RTX_3060).success
    assert "r.Streamline.DLSSG.Enable=1" in ini.read_text(encoding="utf-8")
    assert engine.restore_game(game).success
    assert "r.Streamline.DLSSG.Enable=0" in ini.read_text(encoding="utf-8")
