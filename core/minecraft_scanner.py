"""Minecraft Java instance discovery (CurseForge, Prism Launcher and custom folders).

Reads launcher metadata, the mods' own metadata (`mods.toml` / `fabric.mod.json`) and
the shader packs, without changing anything on disk.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import sys
import threading
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: fall back to the line parser below
    tomllib = None  # type: ignore[assignment]

LAUNCHER_CURSEFORGE = "CurseForge"
LAUNCHER_PRISM = "Prism Launcher"
LAUNCHER_CUSTOM = "Pasta Custom"

# CurseForge `baseModLoader.type`
_CURSEFORGE_LOADER_TYPES = {1: "forge", 4: "fabric", 5: "quilt", 6: "neoforge"}
# Prism / MultiMC `mmc-pack.json` component uids
_PRISM_LOADER_UIDS = {
    "net.minecraftforge": "forge",
    "net.neoforged": "neoforge",
    "net.fabricmc.fabric-loader": "fabric",
    "org.quiltmc.quilt-loader": "quilt",
}
_SHADER_INTERFACE = re.compile(r"(?:^|/)shaders/(superresolution[^/]*\.json)$", re.IGNORECASE)
_TOML_KEY = re.compile(r"""^\s*([A-Za-z_]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


@dataclass(frozen=True, slots=True)
class ModInfo:
    """A mod file found in the instance `mods` folder."""

    mod_id: str
    version: str
    display_name: str
    file_name: str
    path: Path
    extra_ids: tuple[str, ...] = ()

    @property
    def ids(self) -> tuple[str, ...]:
        return (self.mod_id, *self.extra_ids)


@dataclass(frozen=True, slots=True)
class ShaderPackInfo:
    """A shader pack (zip or folder) and whether it implements the Super Resolution interface."""

    name: str
    path: Path
    sr_interface: str | None = None

    @property
    def sr_adapted(self) -> bool:
        return self.sr_interface is not None


@dataclass(slots=True)
class MinecraftInstance:
    """A Minecraft Java instance and the parts relevant to upscaling."""

    instance_id: str
    name: str
    launcher: str
    instance_dir: Path
    game_dir: Path
    minecraft_version: str | None = None
    loader: str | None = None
    loader_version: str | None = None
    java_args: str = ""
    mods: list[ModInfo] = field(default_factory=list)
    disabled_mods: list[ModInfo] = field(default_factory=list)
    shaderpacks: list[ShaderPackInfo] = field(default_factory=list)
    active_shader: str | None = None
    shaders_enabled: bool | None = None
    applied_profile: dict[str, str] | None = None

    def find_mods(self, *mod_ids: str, disabled: bool = False) -> list[ModInfo]:
        """Every enabled (or, with `disabled=True`, launcher-disabled) jar declaring one of the ids."""
        wanted = {mod_id.casefold() for mod_id in mod_ids}
        pool = self.disabled_mods if disabled else self.mods
        return [mod for mod in pool if any(i.casefold() in wanted for i in mod.ids)]

    def find_mod(self, *mod_ids: str) -> ModInfo | None:
        found = self.find_mods(*mod_ids)
        return found[0] if found else None

    def find_shaderpack(self, name: str) -> ShaderPackInfo | None:
        return next((p for p in self.shaderpacks if p.name.casefold() == name.casefold()), None)

    @property
    def loader_label(self) -> str:
        if not self.loader:
            return "Desconhecido"
        names = {"forge": "Forge", "neoforge": "NeoForge", "fabric": "Fabric", "quilt": "Quilt"}
        label = names.get(self.loader, self.loader)
        return f"{label} {self.loader_version}" if self.loader_version else label

    @property
    def has_fg_unlock_agent(self) -> bool:
        return bool(re.search(r"-agentpath:[^\s\"]*fgunlock[^\s\"]*\.dll", self.java_args, re.IGNORECASE))


def _forge_mods(text: str) -> list[dict[str, str]]:
    """Return the `[[mods]]` tables of a Forge/NeoForge `mods.toml` as flat string dicts."""
    text = text.lstrip("\ufeff")
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            data = None
        if isinstance(data, dict):
            mods = data.get("mods", [])
            mods = [mods] if isinstance(mods, dict) else mods
            if isinstance(mods, list):
                return [
                    {k: str(v) for k, v in m.items() if isinstance(v, str | int | float)}
                    for m in mods if isinstance(m, dict)
                ]
    return _toml_mods(text)


def _toml_mods(text: str) -> list[dict[str, str]]:
    """Line-based fallback for `[[mods]]` tables (only flat string keys)."""
    mods: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip() if '"' not in line else line.strip()
        if stripped.startswith("["):
            current = {} if stripped.replace(" ", "") == "[[mods]]" else None
            if current is not None:
                mods.append(current)
            continue
        if current is None:
            continue
        match = _TOML_KEY.match(stripped)
        if match:
            current[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    return mods


def _manifest_version(archive: zipfile.ZipFile) -> str:
    try:
        manifest = archive.read("META-INF/MANIFEST.MF").decode("utf-8", "replace")
    except KeyError:
        return ""
    match = re.search(r"^Implementation-Version:\s*(\S+)", manifest, re.MULTILINE)
    return match.group(1) if match else ""


def read_mod_info(jar: Path) -> ModInfo | None:
    """Read the mod id and version from a Forge, NeoForge, Fabric or Quilt jar."""
    try:
        with zipfile.ZipFile(jar) as archive:
            names = set(archive.namelist())
            for toml_name in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                if toml_name not in names:
                    continue
                mods = [m for m in _forge_mods(archive.read(toml_name).decode("utf-8", "replace")) if m.get("modId")]
                if not mods:
                    continue
                first = mods[0]
                version = first.get("version", "")
                if not version or "${" in version:
                    version = _manifest_version(archive) or version
                return ModInfo(
                    mod_id=first["modId"],
                    version=version,
                    display_name=first.get("displayName") or first["modId"],
                    file_name=jar.name,
                    path=jar,
                    extra_ids=tuple(m["modId"] for m in mods[1:]),
                )
            for json_name in ("fabric.mod.json", "quilt.mod.json"):
                if json_name not in names:
                    continue
                data = json.loads(archive.read(json_name).decode("utf-8-sig", "replace"), strict=False)
                if json_name == "quilt.mod.json":
                    data = data.get("quilt_loader", {}) | data.get("quilt_loader", {}).get("metadata", {})
                mod_id = str(data.get("id") or "")
                if mod_id:
                    return ModInfo(
                        mod_id=mod_id,
                        version=str(data.get("version") or ""),
                        display_name=str(data.get("name") or mod_id),
                        file_name=jar.name,
                        path=jar,
                    )
            if "optifine/Installer.class" in names or "net/optifine/Config.class" in names:
                return ModInfo("optifine", "", "OptiFine", jar.name, jar)
    except Exception:  # noqa: BLE001 - one damaged jar (zlib.error, EOFError...) must not stop the scan
        pass
    if "optifine" in jar.name.casefold():
        return ModInfo("optifine", "", "OptiFine", jar.name, jar)
    return None


_MOD_CACHE: dict[tuple[str, int, int], ModInfo] = {}
_MOD_CACHE_LOCK = threading.Lock()


def scan_mods(mods_dir: Path, disabled: bool = False) -> list[ModInfo]:
    """Read every enabled `.jar` in a `mods` folder, or with `disabled=True` the jars a
    launcher disabled by renaming them to `.jar.disabled`.

    Results are cached in memory by path, size and modification time, so rescans only
    open jars that changed.
    """
    suffix = ".jar.disabled" if disabled else ".jar"
    try:
        jars = sorted(p for p in mods_dir.iterdir() if p.is_file() and p.name.casefold().endswith(suffix))
    except OSError:
        return []
    found = []
    for jar in jars:
        try:
            stat = jar.stat()
        except OSError:
            continue
        key = (str(jar), stat.st_size, stat.st_mtime_ns)
        with _MOD_CACHE_LOCK:
            info = _MOD_CACHE.get(key)
        if info is None:
            info = read_mod_info(jar) or ModInfo(jar.stem, "", jar.stem, jar.name, jar)
            with _MOD_CACHE_LOCK:
                _MOD_CACHE[key] = info
        found.append(info)
    return found


def read_shaderpack(path: Path) -> ShaderPackInfo | None:
    """Inspect a shader pack zip or folder for the Super Resolution interface file."""
    try:
        if path.is_file() and path.suffix.casefold() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if not any(n.startswith("shaders/") or "/shaders/" in n for n in names):
                    return None
                interface = next(
                    (m.group(1) for n in names if (m := _SHADER_INTERFACE.search(n))), None
                )
            return ShaderPackInfo(path.name, path, interface)
        if path.is_dir() and (path / "shaders").is_dir():
            interface = next(
                (p.name for p in sorted((path / "shaders").glob("superresolution*.json"))), None
            )
            return ShaderPackInfo(path.name, path, interface)
    except (OSError, zipfile.BadZipFile):
        return None
    return None


def scan_shaderpacks(shaderpacks_dir: Path) -> list[ShaderPackInfo]:
    try:
        entries = sorted(shaderpacks_dir.iterdir())
    except OSError:
        return []
    return [info for entry in entries if (info := read_shaderpack(entry)) is not None]


def _read_properties(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    values = {}
    for line in lines:
        if line.lstrip().startswith(("#", "!")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().replace("\\:", ":").replace("\\\\", "\\")
    return values


def read_active_shader(game_dir: Path) -> tuple[str | None, bool | None]:
    """Return the shader pack selected in Oculus or Iris and whether shaders are enabled."""
    for name in ("oculus.properties", "iris.properties"):
        props = _read_properties(game_dir / "config" / name)
        if props:
            enabled = props.get("enableShaders")
            pack = props.get("shaderPack") or None
            return pack, (enabled.casefold() == "true") if enabled is not None else None
    return None, None


def refresh_contents(instance: MinecraftInstance) -> MinecraftInstance:
    """Re-read the mods, shader packs and active shader of an instance."""
    instance.mods = scan_mods(instance.game_dir / "mods")
    instance.disabled_mods = scan_mods(instance.game_dir / "mods", disabled=True)
    instance.shaderpacks = scan_shaderpacks(instance.game_dir / "shaderpacks")
    instance.active_shader, instance.shaders_enabled = read_active_shader(instance.game_dir)
    return instance


def make_instance_id(launcher: str, game_dir: Path) -> str:
    """Deterministic id; case-insensitive only where the file system is (Windows)."""
    norm = str(game_dir)
    if os.name == "nt":
        norm = norm.lower()
    digest = hashlib.sha1(f"Minecraft:{launcher}:{norm}".encode()).hexdigest()[:12]
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", game_dir.name).strip("_").lower()[:24] or "minecraft"
    return f"mc_{slug}_{digest}"


def _new_instance(
    name: str, launcher: str, instance_dir: Path, game_dir: Path, **kwargs: object
) -> MinecraftInstance:
    game_dir = game_dir.resolve()
    return MinecraftInstance(
        instance_id=make_instance_id(launcher, game_dir),
        name=name,
        launcher=launcher,
        instance_dir=instance_dir.resolve(),
        game_dir=game_dir,
        **kwargs,  # type: ignore[arg-type]
    )


def read_curseforge_instance(instance_dir: Path) -> MinecraftInstance | None:
    """Read a CurseForge `minecraftinstance.json`."""
    try:
        data = json.loads((instance_dir / "minecraftinstance.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    loader_info = data.get("baseModLoader") if isinstance(data.get("baseModLoader"), dict) else {}
    loader = _CURSEFORGE_LOADER_TYPES.get(loader_info.get("type"))
    loader_name = str(loader_info.get("name") or "")
    if loader is None and loader_name:
        loader = next((key for key in ("neoforge", "forge", "fabric", "quilt") if loader_name.startswith(key)), None)
    loader_version = str(loader_info.get("forgeVersion") or "") or None
    if loader_version is None and loader_name and "-" in loader_name:
        loader_version = loader_name.split("-", 2)[1]
    minecraft_version = str(data.get("gameVersion") or loader_info.get("minecraftVersion") or "") or None
    return _new_instance(
        str(data.get("name") or instance_dir.name),
        LAUNCHER_CURSEFORGE,
        instance_dir,
        instance_dir,
        minecraft_version=minecraft_version,
        loader=loader,
        loader_version=loader_version,
        java_args=str(data.get("javaArgsOverride") or ""),
    )


def read_prism_instance(instance_dir: Path) -> MinecraftInstance | None:
    """Read a Prism Launcher / MultiMC instance (`instance.cfg` + `mmc-pack.json`)."""
    try:
        pack = json.loads((instance_dir / "mmc-pack.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    components = pack.get("components", []) if isinstance(pack, dict) else []
    minecraft_version = loader = loader_version = None
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, dict):
            continue
        uid = component.get("uid")
        version = str(component.get("version") or component.get("cachedVersion") or "") or None
        if uid == "net.minecraft":
            minecraft_version = version
        elif uid in _PRISM_LOADER_UIDS and loader is None:
            loader, loader_version = _PRISM_LOADER_UIDS[uid], version

    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        text = (instance_dir / "instance.cfg").read_text(encoding="utf-8", errors="replace")
        cfg.read_string(text if text.lstrip().startswith("[") else "[General]\n" + text)
    except (OSError, configparser.Error):
        pass
    general = cfg["General"] if cfg.has_section("General") else {}
    game_dir = next(
        (d for d in (instance_dir / "minecraft", instance_dir / ".minecraft") if d.is_dir()),
        instance_dir / ".minecraft",
    )
    return _new_instance(
        str(general.get("name") or instance_dir.name),
        LAUNCHER_PRISM,
        instance_dir,
        game_dir,
        minecraft_version=minecraft_version,
        loader=loader,
        loader_version=loader_version,
        java_args=str(general.get("JvmArgs") or ""),
    )


def read_custom_instance(folder: Path) -> MinecraftInstance | None:
    """Read a folder chosen by the user: an instance folder or its game directory."""
    if not folder.is_dir():
        return None
    for candidate in (folder, folder.parent):
        if (candidate / "minecraftinstance.json").is_file():
            return read_curseforge_instance(candidate)
        if (candidate / "mmc-pack.json").is_file():
            return read_prism_instance(candidate)
    if not (folder / "mods").is_dir():
        return None
    return _new_instance(folder.name, LAUNCHER_CUSTOM, folder, folder)


def _iter_children(root: Path) -> Iterable[Path]:
    try:
        return sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return []


def default_instance_roots(
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> list[tuple[str, Path]]:
    """Return (launcher, instances folder) pairs where launchers keep instances by default."""
    plat = (platform or sys.platform).lower()
    env = os.environ if env is None else env
    home = home or Path.home()
    roots = [(LAUNCHER_CURSEFORGE, home / "curseforge" / "minecraft" / "Instances")]
    if plat.startswith("win"):
        appdata = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        roots.append((LAUNCHER_PRISM, appdata / "PrismLauncher" / "instances"))
    else:
        data_home = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
        roots += [
            (LAUNCHER_PRISM, data_home / "PrismLauncher" / "instances"),
            (LAUNCHER_PRISM, home / ".var" / "app" / "org.prismlauncher.PrismLauncher" / "data" / "PrismLauncher" / "instances"),
        ]
    return roots


def scan_instances(
    roots: Iterable[tuple[str, Path]],
    custom_folders: Iterable[Path] = (),
) -> list[MinecraftInstance]:
    """Find instances under the launcher roots and the custom folders, with their contents."""
    found: dict[Path, MinecraftInstance] = {}

    def add(reader, folder: Path) -> None:
        try:
            instance = reader(folder)
        except Exception:  # noqa: BLE001 - one unreadable instance must not hide the others
            return
        if instance is not None:
            found.setdefault(instance.game_dir, instance)

    for launcher, root in roots:
        reader = read_curseforge_instance if launcher == LAUNCHER_CURSEFORGE else read_prism_instance
        for child in _iter_children(root):
            add(reader, child)
    for folder in custom_folders:
        add(read_custom_instance, Path(folder))
    instances = []
    for instance in found.values():
        try:
            instances.append(refresh_contents(instance))
        except Exception:  # noqa: BLE001
            instances.append(instance)
    return sorted(instances, key=lambda i: i.name.casefold())


def glibc_version() -> tuple[int, int] | None:
    """Return the running glibc version on Linux, or None elsewhere / when unknown."""
    try:
        text = os.confstr("CS_GNU_LIBC_VERSION")  # e.g. "glibc 2.39"
    except (AttributeError, ValueError, OSError):
        return None
    match = re.search(r"(\d+)\.(\d+)", text or "")
    return (int(match.group(1)), int(match.group(2))) if match else None
