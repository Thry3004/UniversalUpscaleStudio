"""Simulated installs of Cyberpunk 2077, Clair Obscur and Elden Ring (layouts of the Steam releases)."""

from __future__ import annotations

from pathlib import Path

from core.game_profiles import is_unreal_engine, known_game
from core.gpu_detector import build_gpu_info
from core.override_engine import OverrideSelection
from core.scanner import _build_game_entry
from tests.test_dlssg_sm86 import _sm86_release
from tests.test_robustness import FakeDrs, _engine, _optiscaler_release

RTX_3060_621 = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")


def _files(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _cyberpunk(tmp_path: Path, with_mods: bool = True):
    files = {
        "REDprelauncher.exe": b"MZ" * 10,
        "bin/x64/Cyberpunk2077.exe": b"MZ" * 10,
        "bin/x64/sl.interposer.dll": b"SL",
        "bin/x64/nvngx_dlss.dll": b"SR",
        "bin/x64/nvngx_dlssg.dll": b"FG",
    }
    if with_mods:
        files |= {
            "bin/x64/version.dll": b"CET-LOADER",  # Cyber Engine Tweaks
            "bin/x64/plugins/cyber_engine_tweaks.asi": b"CET",
            "bin/x64/winmm.dll": b"RED4EXT-LOADER",  # RED4ext
        }
    root = _files(tmp_path / "Cyberpunk 2077", files)
    return _build_game_entry("Cyberpunk 2077", "Steam", root)


def test_cyberpunk_renders_in_bin_x64(tmp_path: Path) -> None:
    game = _cyberpunk(tmp_path)
    assert game.executable.relative_to(game.install_dir).as_posix() == "bin/x64/Cyberpunk2077.exe"
    assert not game.anti_cheat.detected
    assert known_game(game).key == "cyberpunk2077"


def test_cyberpunk_mod_loaders_are_not_overwritten(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    alternatives = mods / "dlssg_for_sm86" / "alternatives"
    for name in ("winmm.dll", "dbghelp.dll", "dinput8.dll"):
        (alternatives / name).write_bytes(f"SM86-{name}".encode())
    game = _cyberpunk(tmp_path)
    bin_x64 = game.executable.parent

    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060_621)
    assert res.success, res.error
    assert (bin_x64 / "version.dll").read_bytes() == b"CET-LOADER"
    assert (bin_x64 / "winmm.dll").read_bytes() == b"RED4EXT-LOADER"
    assert (bin_x64 / "dbghelp.dll").read_bytes() == b"SM86-dbghelp.dll"
    assert any("dbghelp.dll" in w and "Cyber Engine Tweaks" in w for w in res.warnings)
    assert any("Cyberpunk2077.exe" in w for w in res.warnings)
    assert not any("Unreal Engine 5" in w for w in res.warnings)

    # re-applying sees its own dbghelp.dll as free, not as another mod's
    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 3), RTX_3060_621)
    assert res.success, res.error
    assert (bin_x64 / "dbghelp.dll").read_bytes() == b"SM86-dbghelp.dll"

    assert engine.restore_game(game).success
    assert not (bin_x64 / "dbghelp.dll").exists() and not (bin_x64 / "dlssg_sm86").exists()
    assert (bin_x64 / "version.dll").read_bytes() == b"CET-LOADER"
    assert (bin_x64 / "plugins" / "cyber_engine_tweaks.asi").is_file()


def test_optiscaler_avoids_a_reshade_dxgi(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _optiscaler_release(mods, with_nukem=True)
    game = _cyberpunk(tmp_path, with_mods=False)
    bin_x64 = game.executable.parent
    (bin_x64 / "dxgi.dll").write_bytes(b"RESHADE")

    res = engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "D"), RTX_3060_621)
    assert res.success, res.error
    assert (bin_x64 / "dxgi.dll").read_bytes() == b"RESHADE"
    assert (bin_x64 / "winmm.dll").read_bytes() == b"OPTI"
    assert engine.restore_game(game).success
    assert not (bin_x64 / "winmm.dll").exists() and (bin_x64 / "dxgi.dll").read_bytes() == b"RESHADE"


def test_all_proxy_names_taken_is_reported(tmp_path: Path) -> None:
    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    game = _cyberpunk(tmp_path)  # version.dll and winmm.dll taken; the test release ships no other names
    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060_621)
    assert not res.success and "já estão em uso" in res.error


def test_clair_obscur_unreal_engine_5(tmp_path: Path) -> None:
    root = _files(tmp_path / "Expedition 33", {
        "Expedition33_Steam.exe": b"MZ" * 10,
        "Sandfall/Binaries/Win64/SandFall-Win64-Shipping.exe": b"MZ",
        "Sandfall/Binaries/Win64/sl.interposer.dll": b"SL",
        "Sandfall/Binaries/Win64/nvngx_dlssg.dll": b"FG",
        "Engine/Binaries/ThirdParty/NVIDIA/NGX/Win64/nvngx_dlss.dll": b"SR",
    })
    game = _build_game_entry("Clair Obscur: Expedition 33", "Steam", root)
    assert game.executable.name == "SandFall-Win64-Shipping.exe"
    assert known_game(game).key == "clair_obscur" and is_unreal_engine(game)

    engine, mods = _engine(tmp_path, drs=lambda: FakeDrs())
    _sm86_release(mods)
    res = engine.apply_override(game, OverrideSelection("K", "dlss_fg_sm86", "D", 2), RTX_3060_621, dry_run=True)
    assert res.success, res.error
    assert any("621.47" in w and "Unreal Engine 5" in w for w in res.warnings)
    assert any(str(Path("Binaries", "Win64")) in a for a in res.actions)


def test_elden_ring_stays_blocked_with_an_explanation(tmp_path: Path) -> None:
    root = _files(tmp_path / "ELDEN RING", {
        "Game/eldenring.exe": b"MZ" * 10,
        "Game/start_protected_game.exe": b"MZ",
        "Game/EasyAntiCheat/settings.json": b"{}",
    })
    game = _build_game_entry("ELDEN RING", "Steam", root)
    assert game.anti_cheat.detected and "EasyAntiCheat" in game.anti_cheat.systems
    assert known_game(game).key == "elden_ring"
    engine, _mods = _engine(tmp_path, drs=lambda: FakeDrs())
    res = engine.apply_override(game, OverrideSelection("K", "fsr31_optiscaler", "D"), RTX_3060_621)
    assert not res.success
    assert "Escudo Anti-Cheat" in res.error and "Elden Ring não tem DLSS" in res.error
    assert not any(root.joinpath("Game").glob("*.dll"))
