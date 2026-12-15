"""Tests for multi-store scanner, custom folder scanner, PE version reader, and anti-cheat shield."""

import json
import sqlite3
import struct
from pathlib import Path

from core.scanner import (
    UserConfigManager,
    find_primary_executable,
    parse_vdf,
    read_pe_file_version,
    scan_custom_folder,
    scan_epic_manifests,
    scan_heroic_linux,
    scan_lutris_linux,
    scan_single_executable,
    scan_steam_libraries,
)
from core.security import scan_anti_cheat, store_anti_cheat


def _create_fake_pe_with_version(path: Path, major: int, minor: int, patch: int, build: int) -> None:
    ver_ms = (major << 16) | minor
    ver_ls = (patch << 16) | build
    fixed_info = struct.pack("<IIII", 0xFEEF04BD, 0x00010000, ver_ms, ver_ls) + b"\x00" * 36
    payload = b"MZ" + b"\x00" * 128 + fixed_info
    path.write_bytes(payload)


def test_anti_cheat_detects_all_supported_systems(tmp_path: Path) -> None:
    for folder_name, expected in (
        ("EasyAntiCheat", "EasyAntiCheat"),
        ("BattlEye", "BattlEye"),
        ("Vanguard", "Vanguard"),
        ("FACEIT", "FACEIT"),
        ("RICOCHET", "RICOCHET"),
        ("XIGNCODE3", "XIGNCODE3"),
    ):
        game_dir = tmp_path / f"game_{folder_name}"
        (game_dir / folder_name).mkdir(parents=True)
        report = scan_anti_cheat(game_dir)
        assert report.detected is True
        assert expected in report.systems
        assert "BLOQUEADO (Anti-Cheat" in report.badge_text


def test_anti_cheat_clean_folder(tmp_path: Path) -> None:
    game_dir = tmp_path / "clean_game"
    game_dir.mkdir()
    (game_dir / "game.exe").write_bytes(b"MZ")
    report = scan_anti_cheat(game_dir)
    assert report.detected is False
    assert report.badge_text == "Seguro"


def test_read_pe_file_version(tmp_path: Path) -> None:
    dll = tmp_path / "nvngx_dlss.dll"
    _create_fake_pe_with_version(dll, 3, 7, 10, 0)
    assert read_pe_file_version(dll) == "3.7.10.0"


def test_parse_vdf_and_scan_steam_libraries(tmp_path: Path) -> None:
    steam_root = tmp_path / "Steam"
    steamapps = steam_root / "steamapps"
    game_dir = steamapps / "common" / "Cyberpunk 2077"
    game_dir.mkdir(parents=True)
    _create_fake_pe_with_version(game_dir / "nvngx_dlss.dll", 3, 7, 0, 0)

    vdf_text = f'''"libraryfolders"
{{
    "0"
    {{
        "path" "{str(steam_root).replace(chr(92), chr(92)*2)}"
    }}
}}'''
    (steamapps / "libraryfolders.vdf").write_text(vdf_text, encoding="utf-8")
    acf_text = '''"AppState"
{
    "appid" "1091500"
    "name" "Cyberpunk 2077"
    "installdir" "Cyberpunk 2077"
}'''
    (steamapps / "appmanifest_1091500.acf").write_text(acf_text, encoding="utf-8")

    parsed = parse_vdf(acf_text)
    assert parsed["AppState"]["name"] == "Cyberpunk 2077"

    games = scan_steam_libraries([steam_root])
    assert len(games) == 1
    assert games[0].name == "Cyberpunk 2077"
    assert games[0].source == "Steam"
    assert len(games[0].upscaler_dlls) == 1
    assert games[0].upscaler_dlls[0].version == "3.7.0.0"


def test_scan_epic_heroic_lutris_and_custom_folders(tmp_path: Path) -> None:
    # Epic
    epic_manifests = tmp_path / "EpicManifests"
    epic_manifests.mkdir()
    epic_game = tmp_path / "AlanWake2"
    epic_game.mkdir()
    (epic_game / "AlanWake2.exe").write_bytes(b"MZ")
    (epic_manifests / "aw2.item").write_text(
        json.dumps({"DisplayName": "Alan Wake 2", "InstallLocation": str(epic_game)}),
        encoding="utf-8",
    )
    assert len(scan_epic_manifests(epic_manifests)) == 1

    # Heroic
    heroic_cfg = tmp_path / "heroic"
    leg_dir = heroic_cfg / "legendaryConfig" / "legendary"
    leg_dir.mkdir(parents=True)
    heroic_game = tmp_path / "Control"
    heroic_game.mkdir()
    (leg_dir / "installed.json").write_text(
        json.dumps({"ControlApp": {"title": "Control", "install_path": str(heroic_game)}}),
        encoding="utf-8",
    )
    assert len(scan_heroic_linux(heroic_cfg)) == 1

    # Lutris
    lutris_data = tmp_path / "lutris_data"
    lutris_cfg = tmp_path / "lutris_cfg"
    lutris_data.mkdir()
    lutris_cfg.mkdir()
    lutris_game = tmp_path / "Witcher3"
    lutris_game.mkdir()
    conn = sqlite3.connect(str(lutris_data / "pga.db"))
    conn.execute(
        "CREATE TABLE games (id INTEGER PRIMARY KEY, name TEXT, slug TEXT, directory TEXT, configpath TEXT, installed INTEGER)"
    )
    conn.execute(
        "INSERT INTO games VALUES (1, 'The Witcher 3', 'witcher-3', ?, 'witcher-3-1', 1)",
        (str(lutris_game),),
    )
    conn.commit()
    conn.close()
    assert len(scan_lutris_linux(lutris_data, lutris_cfg)) == 1

    # Custom folder + single exe + config persistence
    custom_root = tmp_path / "CustomGames"
    custom_game = custom_root / "MyPortableGame"
    custom_game.mkdir(parents=True)
    exe_file = custom_game / "PortableGame.exe"
    exe_file.write_bytes(b"MZ")
    assert len(scan_custom_folder(custom_root)) == 1
    single = scan_single_executable(exe_file)
    assert single is not None
    assert single.name == "PortableGame"

    cfg = UserConfigManager(tmp_path / "config.json")
    assert cfg.add_custom_folder(custom_root) is True
    assert cfg.add_custom_executable(exe_file) is True
    cfg_reloaded = UserConfigManager(tmp_path / "config.json")
    assert len(cfg_reloaded.custom_folders) == 1
    assert len(cfg_reloaded.custom_executables) == 1


def test_custom_library_keeps_games_separate_and_checks_nested_anticheat(tmp_path: Path) -> None:
    for name in ("GameA", "GameB"):
        binaries = tmp_path / name / "Binaries" / "Win64"
        binaries.mkdir(parents=True)
        (binaries / f"{name}.exe").touch()
        (binaries / "nvngx_dlss.dll").touch()
    marker = tmp_path.joinpath("GameA", *["Data"] * 6, "BattlEye")
    marker.mkdir(parents=True)

    games = {game.name: game for game in scan_custom_folder(tmp_path)}
    assert set(games) == {"GameA", "GameB"}
    assert games["GameA"].anti_cheat.detected
    assert not games["GameB"].anti_cheat.detected


def test_heroic_sideload_omits_invalid_manifests(tmp_path: Path) -> None:
    heroic = tmp_path / "heroic"
    legendary = heroic / "legendaryConfig" / "legendary"
    legendary.mkdir(parents=True)
    (legendary / "installed.json").write_text('{"missing":{"title":"Missing path"}}', encoding="utf-8")
    sideload = heroic / "sideload_apps"
    sideload.mkdir()
    game = tmp_path / "Game"
    game.mkdir()
    (game / "game.exe").touch()
    payload = {
        "games": [{
            "app_name": "app", "title": "Sideloaded", "is_installed": True,
            "install": {"install_path": str(game), "executable": str(game / "game.exe")},
        }]
    }
    (sideload / "library.json").write_text(json.dumps(payload), encoding="utf-8")
    games = scan_heroic_linux(heroic)
    assert [entry.name for entry in games] == ["Sideloaded"]
    assert games[0].executable == game / "game.exe"


def test_anti_cheat_ignores_asset_names_and_detects_ace_and_ncguard(tmp_path: Path) -> None:
    assets = tmp_path / "assets_game" / "sprites" / "a" / "b" / "c" / "d"
    assets.mkdir(parents=True)
    for name in ("a_Flag1a_VanguardCayde.png", "vanguardcapdrop.ao.bundle.bin", "ricochet_fx.png", "faceitem.dds"):
        (assets / name).write_bytes(b"")
    assert not scan_anti_cheat(tmp_path / "assets_game").detected

    ace = tmp_path / "ace_game" / "Game" / "Binaries" / "Win64" / "AntiCheatExpert"
    ace.mkdir(parents=True)
    (ace / "ACE-Service64.exe").write_bytes(b"MZ")
    assert scan_anti_cheat(tmp_path / "ace_game").systems == ("Anti-Cheat Expert (ACE)",)

    nc = tmp_path / "nc_game" / "Game" / "Plugins" / "NCGuardSDK"
    nc.mkdir(parents=True)
    assert scan_anti_cheat(tmp_path / "nc_game").systems == ("NC Guard",)


def test_store_anti_cheat_blocks_vac_titles(tmp_path: Path) -> None:
    assert store_anti_cheat("Steam", "730").systems == ("VAC",)
    assert not store_anti_cheat("Steam", "292030").detected

    steamapps = tmp_path / "Steam" / "steamapps"
    (steamapps / "common" / "Counter-Strike Global Offensive" / "game").mkdir(parents=True)
    (steamapps / "appmanifest_730.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"730"\n\t"name"\t\t"Counter-Strike 2"\n'
        '\t"installdir"\t\t"Counter-Strike Global Offensive"\n}\n',
        encoding="utf-8",
    )
    games = scan_steam_libraries([tmp_path / "Steam"])
    assert len(games) == 1 and games[0].anti_cheat.systems == ("VAC",)


def test_primary_executable_prefers_game_binary(tmp_path: Path) -> None:
    source2 = tmp_path / "Deadlock" / "game" / "bin" / "win64"
    source2.mkdir(parents=True)
    (source2 / "deadlock.exe").write_bytes(b"MZ" * 1000)
    (source2 / "vconsole2.exe").write_bytes(b"MZ" * 4_000_000)
    assert find_primary_executable(tmp_path / "Deadlock").name == "deadlock.exe"

    ue = tmp_path / "TheDivision"
    (ue / "TheDivision" / "Binaries" / "Win64").mkdir(parents=True)
    (ue / "TheDivision.exe").write_bytes(b"MZ")
    (ue / "UbisoftConnectInstaller.exe").write_bytes(b"MZ" * 4_000_000)
    (ue / "TheDivision" / "Binaries" / "Win64" / "TheDivision-Win64-Shipping.exe").write_bytes(b"MZ")
    assert find_primary_executable(ue).name == "TheDivision-Win64-Shipping.exe"
