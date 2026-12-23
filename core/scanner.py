"""Multi-store and custom folder game library scanner with PE DLL version inspection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import struct
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.backup import atomic_write
from core.paths import AppPaths
from core.security import (
    AntiCheatReport,
    is_redirect,
    merge_reports,
    scan_anti_cheat,
    store_anti_cheat,
)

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
    "installer",
    "setup",
    "vconsole",
    "webview",
    "anticheat",
    "ace-service",
    "ace-setup",
    "sguard",
    "tqmcenter",
)


def _name_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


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

    # VS_FIXEDFILEINFO: signature 0xFEEF04BD (BD 04 EF FE) followed by dwStrucVersion
    # 0x00010000; checking both skips the same 4 bytes appearing inside code.
    sig_offset = data.find(b"\xbd\x04\xef\xfe\x00\x00\x01\x00")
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


def find_upscaler_dlls(game_dir: Path, max_depth: int = 8) -> list[UpscalerDLL]:
    """Recursively locate known upscaler DLLs inside a game folder."""
    if not game_dir.exists() or not game_dir.is_dir():
        return []

    found: list[UpscalerDLL] = []
    seen_names: set[str] = set()
    for root, dirs, files in os.walk(game_dir):
        root_path = Path(root)
        if len(root_path.relative_to(game_dir).parts) >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not is_redirect(root_path / d)]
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
    folder_key = _name_key(game_dir.name)
    for root, dirs, files in os.walk(game_dir):
        root_path = Path(root)
        depth = len(root_path.relative_to(game_dir).parts)
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if not is_redirect(root_path / d)]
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
            # Unreal Engine runs the "-Shipping" binary; the root exe is only a bootstrapper
            if "-shipping" in low:
                score += 1000
            stem = _name_key(Path(fname).stem)
            if len(stem) >= 3 and (stem in folder_key or folder_key.startswith(stem)):
                score += 50
            candidates.append((score, full))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: (-pair[0], str(pair[1]).casefold()))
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
            install_name = Path(installdir_name)
            if install_name.anchor or len(install_name.parts) != 1 or install_name.name == "..":
                continue
            if name.casefold().startswith(("steamworks common redistributables", "proton ", "steam linux runtime")):
                continue
            install_dir = steamapps / "common" / installdir_name
            if not install_dir.is_dir():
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
        if not isinstance(data, dict):
            continue
        name = str(data.get("DisplayName") or "").strip()
        install_loc = str(data.get("InstallLocation") or "").strip()
        if not name or not install_loc:
            continue
        install_dir = Path(install_loc)
        if not install_dir.is_dir():
            continue
        launch_exe = str(data.get("LaunchExecutable") or "").strip()
        exe_path = (install_dir / launch_exe) if launch_exe else None
        if exe_path and (not exe_path.is_file() or not exe_path.resolve().is_relative_to(install_dir.resolve())):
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
        try:
            entries = list(xbox_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            # Every installed Game Pass title has a Content folder; GameSave and other
            # service folders do not.
            content_dir = entry / "Content"
            if not content_dir.is_dir():
                continue
            games.append(_build_game_entry(name=entry.name, source="Xbox", install_dir=content_dir))
    return games


def scan_heroic_linux(heroic_config_dir: Path) -> list[GameEntry]:
    """Scan Heroic Games Launcher installations from Legendary, GOG and Sideload."""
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
                    location = info.get("install_path")
                    if not isinstance(location, str) or not location:
                        continue
                    install_path = Path(location)
                    title = str(info.get("title") or "").strip()
                    if title and install_path.is_absolute() and install_path.is_dir():
                        launch_path = info.get("executable")
                        exe = install_path / launch_path if isinstance(launch_path, str) else None
                        games.append(
                            _build_game_entry(
                                name=title,
                                source="Heroic",
                                install_dir=install_path,
                                executable=exe if exe is not None and exe.is_file() else None,
                                store_app_id=str(app_id),
                                store_metadata={
                                    "heroic_config_dir": str(heroic_config_dir),
                                    "runner": "legendary",
                                },
                            )
                        )
        except (OSError, json.JSONDecodeError):
            pass

    # 2. GOG Store via Heroic (installed.json has only the numeric product id; titles live in library.json)
    gog_installed = heroic_config_dir / "gog_store" / "installed.json"
    gog_titles: dict[str, str] = {}
    try:
        library = json.loads((heroic_config_dir / "gog_store" / "library.json").read_text(encoding="utf-8", errors="ignore"))
        for item in library.get("games", []) if isinstance(library, dict) else []:
            if isinstance(item, dict) and item.get("app_name") and item.get("title"):
                gog_titles[str(item["app_name"])] = str(item["title"])
    except (OSError, ValueError):
        pass
    if gog_installed.exists():
        try:
            data = json.loads(gog_installed.read_text(encoding="utf-8", errors="ignore"))
            items = data.get("installed", []) if isinstance(data, dict) else []
            for info in items:
                if not isinstance(info, dict) or info.get("is_dlc") is True:
                    continue
                location = info.get("install_path")
                if not isinstance(location, str) or not location:
                    continue
                install_path = Path(location)
                title = gog_titles.get(str(info.get("appName") or "")) or install_path.name
                if install_path.is_absolute() and install_path.is_dir():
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

    sideload_file = heroic_config_dir / "sideload_apps" / "library.json"
    try:
        sideload_data = json.loads(sideload_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sideload_data = {}
    for info in sideload_data.get("games", []) if isinstance(sideload_data, dict) else []:
        if not isinstance(info, dict) or info.get("is_installed") is False:
            continue
        install = info.get("install")
        if not isinstance(install, dict):
            continue
        launch_path = Path(str(install.get("executable") or ""))
        install_path = Path(str(install.get("install_path") or launch_path.parent))
        if not install_path.is_absolute() or not install_path.is_dir():
            continue
        exe = install_path / launch_path
        games.append(_build_game_entry(
            name=str(info.get("title") or install_path.name),
            source="Heroic",
            install_dir=install_path,
            executable=exe if exe.is_file() else None,
            store_app_id=str(info.get("app_name") or "") or None,
            store_metadata={"heroic_config_dir": str(heroic_config_dir), "runner": "sideload"},
        ))

    return games


def scan_lutris_linux(lutris_data_dir: Path, lutris_config_dir: Path) -> list[GameEntry]:
    """Scan Lutris `pga.db` SQLite database and game YAML configs on Linux."""
    games: list[GameEntry] = []
    pga_db = lutris_data_dir / "pga.db"
    if pga_db.exists():
        try:
            with closing(sqlite3.connect(f"{pga_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                rows = conn.execute(
                    "SELECT id, name, slug, directory, configpath FROM games WHERE installed = 1"
                ).fetchall()
            for row in rows:
                game_db_id, name, slug, directory, configpath = row
                if not directory:
                    continue
                install_dir = Path(str(directory))
                if not install_dir.is_absolute() or not install_dir.is_dir():
                    continue
                config_name = Path(str(configpath or ""))
                yaml_path = None
                if not config_name.anchor and len(config_name.parts) == 1 and config_name.name != "..":
                    yaml_path = lutris_config_dir / "games" / f"{config_name.name}.yml"
                games.append(
                    _build_game_entry(
                        name=str(name or slug or install_dir.name),
                        source="Lutris",
                        install_dir=install_dir,
                        store_app_id=str(game_db_id),
                        store_metadata={"lutris_yaml": str(yaml_path) if yaml_path else ""},
                    )
                )
        except sqlite3.Error:
            pass
    return games


def scan_custom_folder(folder: Path, max_depth: int = 3) -> list[GameEntry]:
    """Recursively scan a user-selected directory for games with upscaler DLLs or executables."""
    if not folder.exists() or not folder.is_dir():
        return []

    found_games: list[GameEntry] = []
    containers = {"bin", "binaries", "win64", "win32", "x64", "plugins", "engine"}
    for directory, dirs, _ in os.walk(folder):
        root = Path(directory)
        depth = len(root.relative_to(folder).parts)
        dirs[:] = [d for d in dirs if not is_redirect(root / d)]
        direct_exe = find_primary_executable(root, max_depth=0)
        has_game_files = direct_exe is not None or bool(find_upscaler_dlls(root, max_depth=0))
        if not has_game_files:
            has_game_files = any(
                find_primary_executable(root / child) or find_upscaler_dlls(root / child)
                for child in dirs if child.casefold() in containers and not (root / child).is_symlink()
            )
        if has_game_files:
            found_games.append(_build_game_entry(root.name, "Pasta Custom", root))
            dirs.clear()
        elif depth >= max_depth:
            dirs.clear()
    return found_games


def unreal_shipping_executable(exe: Path) -> Path | None:
    """For an Unreal Engine root exe (a bootstrapper beside Engine\\), return the binary that renders.

    UE games ship `<Project>\\Binaries\\Win64\\<Project>-Win64-Shipping.exe`; the exe at the root only
    starts it, so DLL proxies and NVIDIA profiles placed next to it never take effect.
    """
    root = exe.parent
    if exe.name.casefold().endswith("-shipping.exe") or not (root / "Engine").is_dir():
        return None
    try:
        candidates = [
            path for path in root.glob("*/Binaries/Win64/*-Shipping.exe")
            if path.parts[-4].casefold() != "engine" and path.is_file()
        ]
    except OSError:
        return None
    return max(candidates, key=lambda path: (path.stat().st_size, str(path).casefold()), default=None)


def scan_single_executable(exe_path: Path) -> GameEntry | None:
    """Create a GameEntry from a user-selected standalone executable."""
    if exe_path.suffix.casefold() != ".exe" or not exe_path.is_file():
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
    exe = executable.resolve() if executable else None
    if exe is None or not exe.is_relative_to(resolved_dir):
        exe = find_primary_executable(resolved_dir)
    if exe is not None:
        shipping = unreal_shipping_executable(exe)
        if shipping is not None and shipping.resolve().is_relative_to(resolved_dir):
            exe = shipping.resolve()
    dlls = find_upscaler_dlls(resolved_dir)
    ac_report = merge_reports(scan_anti_cheat(resolved_dir), store_anti_cheat(source, store_app_id))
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


_LIST_KEYS = ("custom_folders", "custom_executables", "minecraft_instance_dirs", "offline_games")


class UserConfigManager:
    """Persists custom folders, standalone executables, and applied profiles in config.json."""

    def __init__(self, config_file: Path) -> None:
        self.config_file = config_file
        self.load_warning: str | None = None
        self.data: dict[str, Any] = self._load()

    @staticmethod
    def _defaults() -> dict[str, Any]:
        return {
            "custom_folders": [],
            "custom_executables": [],
            "minecraft_instance_dirs": [],
            "offline_games": [],
            "applied_profiles": {},
            "dry_run": False,
        }

    def _load(self) -> dict[str, Any]:
        if not self.config_file.exists():
            return self._defaults()
        try:
            loaded = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError("o conteúdo não é um objeto JSON")
        except OSError as exc:
            self.load_warning = f"Não foi possível ler {self.config_file} ({exc}). Usando a configuração padrão."
            return self._defaults()
        except ValueError as exc:  # invalid JSON or text encoding
            kept = self.config_file.with_name(
                f"{self.config_file.name}.corrupt-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
            try:
                os.replace(self.config_file, kept)
                where = f"O arquivo original foi guardado em {kept}."
            except OSError:
                where = "Não foi possível guardar uma cópia do arquivo original."
            self.load_warning = f"config.json ilegível ({exc}). {where} Usando a configuração padrão."
            return self._defaults()
        data = self._defaults() | loaded
        for key in _LIST_KEYS:
            value = data.get(key)
            data[key] = [str(v) for v in value if isinstance(v, str)] if isinstance(value, list) else []
        profiles = data.get("applied_profiles")
        data["applied_profiles"] = (
            {str(k): v for k, v in profiles.items() if isinstance(v, dict)} if isinstance(profiles, dict) else {}
        )
        return data

    def save(self) -> None:
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.data, indent=2, ensure_ascii=False)
        atomic_write(self.config_file, lambda tmp: tmp.write_text(payload, encoding="utf-8"))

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

    @property
    def minecraft_instance_dirs(self) -> list[str]:
        return list(self.data.get("minecraft_instance_dirs", []))

    def add_minecraft_instance_dir(self, folder: Path) -> bool:
        norm = str(folder.resolve())
        folders = self.minecraft_instance_dirs
        if norm in folders:
            return False
        folders.append(norm)
        self.data["minecraft_instance_dirs"] = folders
        self.save()
        return True

    def is_offline_game(self, game_id: str) -> bool:
        """The user released this anti-cheat game for offline use with mods."""
        return game_id in self.data.get("offline_games", [])

    def set_offline_game(self, game_id: str, offline: bool) -> None:
        games = [g for g in self.data.get("offline_games", []) if g != game_id]
        if offline:
            games.append(game_id)
        before = self.data.get("offline_games", [])
        self.data["offline_games"] = games
        try:
            self.save()
        except OSError:
            self.data["offline_games"] = before
            raise

    def get_applied_profile(self, game_id: str) -> dict[str, str] | None:
        profiles = self.data.get("applied_profiles", {})
        val = profiles.get(game_id)
        return dict(val) if isinstance(val, dict) else None

    def set_applied_profile(self, game_id: str, profile: dict[str, str] | None) -> None:
        profiles = self.data.setdefault("applied_profiles", {})
        before = profiles.copy()
        if profile is None:
            profiles.pop(game_id, None)
        else:
            profiles[game_id] = profile
        try:
            self.save()
        except OSError:
            self.data["applied_profiles"] = before
            raise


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
            data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
            config_home = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
            flatpak = home / ".var" / "app"
            raw_games.extend(
                scan_steam_libraries([
                    data_home / "Steam", home / ".steam" / "steam",
                    flatpak / "com.valvesoftware.Steam" / "data" / "Steam",
                ])
            )
            raw_games.extend(scan_heroic_linux(config_home / "heroic"))
            raw_games.extend(scan_heroic_linux(flatpak / "com.heroicgameslauncher.hgl" / "config" / "heroic"))
            raw_games.extend(
                scan_lutris_linux(
                    data_home / "lutris",
                    config_home / "lutris",
                )
            )
            lutris_flatpak = flatpak / "net.lutris.Lutris"
            raw_games.extend(scan_lutris_linux(
                lutris_flatpak / "data" / "lutris", lutris_flatpak / "config" / "lutris",
            ))

        for folder_str in self.config.custom_folders:
            raw_games.extend(scan_custom_folder(Path(folder_str)))

        # Deduplicate by resolved install_dir and attach persisted profiles
        deduped: dict[Path, GameEntry] = {}
        for game in raw_games:
            if game.install_dir not in deduped:
                game.applied_profile = self.config.get_applied_profile(game.game_id)
                deduped[game.install_dir] = game

        for exe_str in self.config.custom_executables:
            entry = scan_single_executable(Path(exe_str))
            if entry is None:
                continue
            containing_games = (
                game for root, game in deduped.items() if entry.install_dir.is_relative_to(root)
            )
            existing = max(containing_games, key=lambda game: len(game.install_dir.parts), default=None)
            if existing is not None:
                existing.executable = entry.executable
            else:
                entry.applied_profile = self.config.get_applied_profile(entry.game_id)
                deduped[entry.install_dir] = entry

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
