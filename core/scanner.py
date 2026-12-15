"""Multi-store and custom folder game library scanner with PE DLL version inspection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.paths import AppPaths
from core.security import AntiCheatReport, scan_anti_cheat

UPSCALER_DLL_NAMES: dict[str, str] = {
    "nvngx_dlss.dll": "DLSS SR",
    "nvngx_dlssd.dll": "DLSS RR",
    "nvngx_dlssg.dll": "DLSS FG",
    "libxess.dll": "XeSS",
    "amd_fidelityfx_dx12.dll": "FSR 3 (DX12)",
    "amd_fidelityfx_vk.dll": "FSR 3 (Vulkan)",
}

_IGNORED_EXE_TOKENS = (
    "unins",
    "crash",
    "redist",
    "dxsetup",
    "vcredist",
    "ue4prereq",
    "ueprereq",
    "easyanticheat",
    "battleye",
    "cleanup",
    "touchup",
    "report",
    "helper",
    "cefprocess",
)


@dataclass(frozen=True, slots=True)
class UpscalerDLL:
    """Detected upscaling / frame generation DLL inside a game directory."""

    name: str
    path: Path
    version: str
    kind: str


@dataclass(slots=True)
class GameEntry:
    """Normalized representation of a detected game."""

    game_id: str
    name: str
    source: str
    install_dir: Path
    executable: Path | None = None
    upscaler_dlls: list[UpscalerDLL] = field(default_factory=list)
    anti_cheat: AntiCheatReport = field(default_factory=lambda: AntiCheatReport(detected=False))
    applied_profile: dict[str, str] | None = None
    store_app_id: str | None = None
    store_metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def dll_summary(self) -> str:
        if not self.upscaler_dlls:
            return "Nenhuma DLL detectada"
        parts = []
        for dll in self.upscaler_dlls:
            ver = dll.version if dll.version != "Desconhecida" else "?"
            parts.append(f"{dll.kind} ({ver})")
        return " | ".join(parts)


def make_game_id(source: str, install_dir: Path) -> str:
    """Create a deterministic, filesystem-safe game identifier."""
    norm = str(install_dir.resolve()).lower()
    digest = hashlib.sha1(f"{source}:{norm}".encode()).hexdigest()[:12]
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", install_dir.name).strip("_").lower()[:24] or "game"
    return f"{slug}_{digest}"


def read_pe_file_version(dll_path: Path) -> str:
    """Extract FileVersion from a Windows PE DLL/EXE without Windows-only APIs."""
    try:
        data = dll_path.read_bytes()
    except OSError:
        return "Desconhecida"

    if len(data) < 64 or data[:2] != b"MZ":
        return "Desconhecida"

    # VS_FIXEDFILEINFO signature is 0xFEEF04BD (little-endian: BD 04 EF FE)
    sig_offset = data.find(b"\xbd\x04\xef\xfe")
    if sig_offset == -1 or sig_offset + 52 > len(data):
        return "Desconhecida"

    try:
        # dwFileVersionMS at +8, dwFileVersionLS at +12
        _, _, ver_ms, ver_ls = struct.unpack_from("<IIII", data, sig_offset)
        major = (ver_ms >> 16) & 0xFFFF
        minor = ver_ms & 0xFFFF
        patch = (ver_ls >> 16) & 0xFFFF
        build = ver_ls & 0xFFFF
        if major == 0 and minor == 0 and patch == 0 and build == 0:
            return "Desconhecida"
        return f"{major}.{minor}.{patch}.{build}"
    except struct.error:
        return "Desconhecida"


def find_upscaler_dlls(game_dir: Path, max_depth: int = 5) -> list[UpscalerDLL]:
    """Recursively locate known upscaler DLLs inside a game folder."""
    if not game_dir.exists() or not game_dir.is_dir():
        return []

    found: list[UpscalerDLL] = []
    seen_names: set[str] = set()
    base_parts = len(game_dir.resolve().parts)

    for root, dirs, files in os.walk(game_dir):
        root_path = Path(root)
        if len(root_path.resolve().parts) - base_parts > max_depth:
            dirs[:] = []
            continue
        for fname in files:
            low = fname.lower()
            if low in UPSCALER_DLL_NAMES:
                full = root_path / fname
                key = f"{low}:{full}"
                if key in seen_names:
                    continue
                seen_names.add(key)
                found.append(
                    UpscalerDLL(
                        name=fname,
                        path=full,
                        version=read_pe_file_version(full),
                        kind=UPSCALER_DLL_NAMES[low],
                    )
                )
    return found


def find_primary_executable(game_dir: Path, max_depth: int = 3) -> Path | None:
    """Heuristically locate the main game `.exe` inside a game directory."""
    if not game_dir.exists() or not game_dir.is_dir():
        return None

    candidates: list[tuple[int, Path]] = []
    base_parts = len(game_dir.resolve().parts)

    for root, dirs, files in os.walk(game_dir):
        root_path = Path(root)
        depth = len(root_path.resolve().parts) - base_parts
        if depth > max_depth:
            dirs[:] = []
            continue
        for fname in files:
            if not fname.lower().endswith(".exe"):
                continue
            low = fname.lower()
            if any(tok in low for tok in _IGNORED_EXE_TOKENS):
                continue
            full = root_path / fname
            try:
                size_mb = full.stat().st_size // (1024 * 1024)
            except OSError:
                size_mb = 0
            score = size_mb + (10 if depth == 0 else 0)
            candidates.append((score, full))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1]


def parse_vdf(text: str) -> dict[str, Any]:
    """Parse Valve KeyValues (`.vdf` / `.acf`) text into nested dictionaries."""
    tokens = re.findall(r'"((?:\\.|[^"\\])*)"|(\{)|(\})', text)
    stack: list[dict[str, Any]] = [{}]
    pending_key: str | None = None

    for quoted, open_brace, close_brace in tokens:
        if open_brace:
            new_dict: dict[str, Any] = {}
            if pending_key is not None:
                stack[-1][pending_key] = new_dict
                pending_key = None
            stack.append(new_dict)
        elif close_brace:
            if len(stack) > 1:
                stack.pop()
        else:
            val = quoted.replace("\\\\", "\\").replace('\\"', '"')
            if pending_key is None:
                pending_key = val
            else:
                stack[-1][pending_key] = val
                pending_key = None

    return stack[0]


def _extract_steam_library_paths(vdf_path: Path) -> list[Path]:
    if not vdf_path.exists():
        return []
    try:
        parsed = parse_vdf(vdf_path.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        return []

    libs_node = parsed.get("libraryfolders") or parsed.get("LibraryFolders") or {}
    paths: list[Path] = []
    if isinstance(libs_node, dict):
        for val in libs_node.values():
            if isinstance(val, dict) and "path" in val:
                p = Path(str(val["path"]))
                if p.exists():
                    paths.append(p)
            elif isinstance(val, str):
                p = Path(val)
                if p.exists():
                    paths.append(p)
    return paths


def scan_steam_libraries(steam_roots: list[Path]) -> list[GameEntry]:
    """Scan Steam libraryfolders.vdf and appmanifest_*.acf files."""
    games: list[GameEntry] = []
    lib_dirs: list[Path] = []

    for root in steam_roots:
        if not root.exists():
            continue
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            lib_dirs.extend(_extract_steam_library_paths(vdf))
        if root not in lib_dirs:
            lib_dirs.append(root)

    seen_libs: set[Path] = set()
    for lib in lib_dirs:
        resolved_lib = lib.resolve()
        if resolved_lib in seen_libs:
            continue
        seen_libs.add(resolved_lib)

        steamapps = lib / "steamapps"
        if not steamapps.exists():
            continue

        for acf in steamapps.glob("appmanifest_*.acf"):
            try:
                data = parse_vdf(acf.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            state = data.get("AppState")
            if not isinstance(state, dict):
                continue
            name = str(state.get("name") or "").strip()
            installdir_name = str(state.get("installdir") or "").strip()
            appid = str(state.get("appid") or "").strip()
            if not name or not installdir_name:
                continue
            if "steamworks common redistributables" in name.lower() or "proton" in name.lower():
                continue
            install_dir = steamapps / "common" / installdir_name
            if not install_dir.exists():
                continue
            games.append(
                _build_game_entry(
                    name=name,
                    source="Steam",
                    install_dir=install_dir,
                    store_app_id=appid or None,
                )
            )
    return games


def scan_epic_manifests(manifests_dir: Path) -> list[GameEntry]:
    """Scan Epic Games Launcher `.item` manifest files."""
    if not manifests_dir.exists():
        return []
    games: list[GameEntry] = []
    for item_file in manifests_dir.glob("*.item"):
        try:
            data = json.loads(item_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, json.JSONDecodeError):
            continue
        name = str(data.get("DisplayName") or "").strip()
        install_loc = str(data.get("InstallLocation") or "").strip()
        if not name or not install_loc:
            continue
        install_dir = Path(install_loc)
        if not install_dir.exists():
            continue
        launch_exe = str(data.get("LaunchExecutable") or "").strip()
        exe_path = (install_dir / launch_exe) if launch_exe else None
        if exe_path and not exe_path.exists():
            exe_path = None
        games.append(
            _build_game_entry(
                name=name,
                source="Epic",
                install_dir=install_dir,
                executable=exe_path,
                store_app_id=str(data.get("AppName") or "") or None,
            )
        )
    return games


def scan_gog_windows_registry() -> list[GameEntry]:
    """Scan GOG Galaxy installed games from Windows Registry."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return []

    games: list[GameEntry] = []
    reg_paths = [
        r"SOFTWARE\WOW6432Node\GOG.com\Games",
        r"SOFTWARE\GOG.com\Games",
    ]
    for reg_path in reg_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path) as root_key:
                idx = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    with winreg.OpenKey(root_key, subkey_name) as sub:
                        try:
                            name, _ = winreg.QueryValueEx(sub, "gameName")
                            path_val, _ = winreg.QueryValueEx(sub, "path")
                        except OSError:
                            continue
                        install_dir = Path(str(path_val))
                        if install_dir.exists():
                            games.append(
                                _build_game_entry(
                                    name=str(name),
                                    source="GOG",
                                    install_dir=install_dir,
                                    store_app_id=subkey_name,
                                )
                            )
        except OSError:
            continue
    return games


def scan_xbox_gamepass_windows() -> list[GameEntry]:
    """Scan standard PC Game Pass / XboxGames folders on Windows drives."""
    if not sys.platform.startswith("win"):
        return []
    games: list[GameEntry] = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        xbox_root = Path(f"{letter}:\\XboxGames")
        if not xbox_root.exists():
            continue
        for entry in xbox_root.iterdir():
            if not entry.is_dir():
                continue
            content_dir = entry / "Content"
            target_dir = content_dir if content_dir.exists() else entry
            games.append(
                _build_game_entry(
                    name=entry.name,
                    source="Xbox",
                    install_dir=target_dir,
                )
            )
    return games


def scan_heroic_linux(heroic_config_dir: Path) -> list[GameEntry]:
    """Scan Heroic Games Launcher (Legendary, GOG, Sideload) on Linux."""
    if not heroic_config_dir.exists():
        return []
    games: list[GameEntry] = []

    # 1. Legendary (Epic via Heroic)
    legendary_installed = heroic_config_dir / "legendaryConfig" / "legendary" / "installed.json"
    if legendary_installed.exists():
        try:
            data = json.loads(legendary_installed.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                for app_id, info in data.items():
                    if not isinstance(info, dict):
                        continue
                    install_path = Path(str(info.get("install_path") or ""))
                    title = str(info.get("title") or "").strip()
                    if title and install_path.exists():
                        games.append(
                            _build_game_entry(
                                name=title,
                                source="Heroic",
                                install_dir=install_path,
                                store_app_id=str(app_id),
                                store_metadata={
                                    "heroic_config_dir": str(heroic_config_dir),
                                    "runner": "legendary",
                                },
                            )
                        )
        except (OSError, json.JSONDecodeError):
            pass

    # 2. GOG Store via Heroic
    gog_installed = heroic_config_dir / "gog_store" / "installed.json"
    if gog_installed.exists():
        try:
            data = json.loads(gog_installed.read_text(encoding="utf-8", errors="ignore"))
            items = data.get("installed", []) if isinstance(data, dict) else []
            for info in items:
                if not isinstance(info, dict):
                    continue
                install_path = Path(str(info.get("install_path") or ""))
                title = str(info.get("appName") or install_path.name)
                if install_path.exists():
                    games.append(
                        _build_game_entry(
                            name=title,
                            source="Heroic",
                            install_dir=install_path,
                            store_app_id=str(info.get("appName") or "") or None,
                            store_metadata={
                                "heroic_config_dir": str(heroic_config_dir),
                                "runner": "gog",
                            },
                        )
                    )
        except (OSError, json.JSONDecodeError):
            pass

    return games


def scan_lutris_linux(lutris_data_dir: Path, lutris_config_dir: Path) -> list[GameEntry]:
    """Scan Lutris `pga.db` SQLite database and game YAML configs on Linux."""
    games: list[GameEntry] = []
    pga_db = lutris_data_dir / "pga.db"
    if pga_db.exists():
        try:
            conn = sqlite3.connect(str(pga_db))
            cur = conn.cursor()
            cur.execute("SELECT id, name, slug, directory, configpath FROM games WHERE installed = 1")
            for row in cur.fetchall():
                game_db_id, name, slug, directory, configpath = row
                if not directory:
                    continue
                install_dir = Path(str(directory))
                if not install_dir.exists():
                    continue
                yaml_path = (
                    lutris_config_dir / "games" / f"{configpath}.yml" if configpath else None
                )
                games.append(
                    _build_game_entry(
                        name=str(name or slug or install_dir.name),
                        source="Lutris",
                        install_dir=install_dir,
                        store_app_id=str(game_db_id),
                        store_metadata={"lutris_yaml": str(yaml_path) if yaml_path else ""},
                    )
                )
            conn.close()
        except sqlite3.Error:
            pass
    return games


def scan_custom_folder(folder: Path, max_depth: int = 3) -> list[GameEntry]:
    """Recursively scan a user-selected directory for games with upscaler DLLs or executables."""
    if not folder.exists() or not folder.is_dir():
        return []

    found_games: list[GameEntry] = []
    # Check if the folder itself is a game directory
    direct_dlls = find_upscaler_dlls(folder, max_depth=2)
    direct_exe = find_primary_executable(folder, max_depth=1)
    if direct_dlls or direct_exe:
        found_games.append(
            _build_game_entry(
                name=folder.name,
                source="Pasta Custom",
                install_dir=folder,
                executable=direct_exe,
            )
        )
        return found_games

    # Otherwise inspect immediate child directories as individual games
    for child in sorted(folder.iterdir()):
        if not child.is_dir():
            continue
        dlls = find_upscaler_dlls(child, max_depth=max_depth)
        exe = find_primary_executable(child, max_depth=max_depth)
        if dlls or exe:
            found_games.append(
                _build_game_entry(
                    name=child.name,
                    source="Pasta Custom",
                    install_dir=child,
                    executable=exe,
                )
            )
    return found_games


def scan_single_executable(exe_path: Path) -> GameEntry | None:
    """Create a GameEntry from a user-selected standalone executable."""
    if not exe_path.exists() or not exe_path.is_file():
        return None
    install_dir = exe_path.parent
    return _build_game_entry(
        name=exe_path.stem,
        source="Executável Avulso",
        install_dir=install_dir,
        executable=exe_path,
    )


def _build_game_entry(
    name: str,
    source: str,
    install_dir: Path,
    executable: Path | None = None,
    store_app_id: str | None = None,
    store_metadata: dict[str, Any] | None = None,
) -> GameEntry:
    resolved_dir = install_dir.resolve()
    exe = executable or find_primary_executable(resolved_dir)
    dlls = find_upscaler_dlls(resolved_dir)
    ac_report = scan_anti_cheat(resolved_dir)
    return GameEntry(
        game_id=make_game_id(source, resolved_dir),
        name=name,
        source=source,
        install_dir=resolved_dir,
        executable=exe,
        upscaler_dlls=dlls,
        anti_cheat=ac_report,
        store_app_id=store_app_id,
        store_metadata=store_metadata or {},
    )


class UserConfigManager:
    """Persists custom folders, standalone executables, and applied profiles in config.json."""

    def __init__(self, config_file: Path) -> None:
        self.config_file = config_file
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.config_file.exists():
            try:
                loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, json.JSONDecodeError):
                pass
        return {
            "custom_folders": [],
            "custom_executables": [],
            "applied_profiles": {},
            "dry_run": False,
        }

    def save(self) -> None:
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.config_file)

    @property
    def custom_folders(self) -> list[str]:
        return list(self.data.get("custom_folders", []))

    def add_custom_folder(self, folder: Path) -> bool:
        norm = str(folder.resolve())
        folders = self.custom_folders
        if norm not in folders:
            folders.append(norm)
            self.data["custom_folders"] = folders
            self.save()
            return True
        return False

    @property
    def custom_executables(self) -> list[str]:
        return list(self.data.get("custom_executables", []))

    def add_custom_executable(self, exe_path: Path) -> bool:
        norm = str(exe_path.resolve())
        exes = self.custom_executables
        if norm not in exes:
            exes.append(norm)
            self.data["custom_executables"] = exes
            self.save()
            return True
        return False

    def get_applied_profile(self, game_id: str) -> dict[str, str] | None:
        profiles = self.data.get("applied_profiles", {})
        val = profiles.get(game_id)
        return dict(val) if isinstance(val, dict) else None

    def set_applied_profile(self, game_id: str, profile: dict[str, str] | None) -> None:
        profiles = self.data.setdefault("applied_profiles", {})
        if profile is None:
            profiles.pop(game_id, None)
        else:
            profiles[game_id] = profile
        self.save()


class GameLibraryScanner:
    """Orchestrates multi-store and custom-folder scanning across Windows and Linux."""

    def __init__(self, paths: AppPaths, config_manager: UserConfigManager | None = None) -> None:
        self.paths = paths
        self.config = config_manager or UserConfigManager(paths.config_file)

    def scan_all(self, platform_override: str | None = None) -> list[GameEntry]:
        plat = (platform_override or sys.platform).lower()
        raw_games: list[GameEntry] = []

        if plat.startswith("win"):
            raw_games.extend(scan_steam_libraries(self._windows_steam_roots()))
            epic_dir = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
            raw_games.extend(scan_epic_manifests(epic_dir))
            raw_games.extend(scan_gog_windows_registry())
            raw_games.extend(scan_xbox_gamepass_windows())
        else:
            home = Path.home()
            raw_games.extend(
                scan_steam_libraries([home / ".local" / "share" / "Steam", home / ".steam" / "steam"])
            )
            raw_games.extend(scan_heroic_linux(home / ".config" / "heroic"))
            raw_games.extend(
                scan_lutris_linux(
                    home / ".local" / "share" / "lutris",
                    home / ".config" / "lutris",
                )
            )

        for folder_str in self.config.custom_folders:
            raw_games.extend(scan_custom_folder(Path(folder_str)))

        for exe_str in self.config.custom_executables:
            entry = scan_single_executable(Path(exe_str))
            if entry is not None:
                raw_games.append(entry)

        # Deduplicate by resolved install_dir and attach persisted profiles
        deduped: dict[Path, GameEntry] = {}
        for game in raw_games:
            if game.install_dir not in deduped:
                game.applied_profile = self.config.get_applied_profile(game.game_id)
                deduped[game.install_dir] = game

        return sorted(deduped.values(), key=lambda g: g.name.lower())

    @staticmethod
    def _windows_steam_roots() -> list[Path]:
        roots: list[Path] = []
        try:
            import winreg  # type: ignore[import-not-found]

            for key_path in (r"SOFTWARE\WOW6432Node\Valve\Steam", r"SOFTWARE\Valve\Steam"):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                        val, _ = winreg.QueryValueEx(key, "InstallPath")
                        roots.append(Path(str(val)))
                except OSError:
                    continue
        except ImportError:
            pass
        default_root = Path(r"C:\Program Files (x86)\Steam")
        if default_root.exists() and default_root not in roots:
            roots.append(default_root)
        return roots
