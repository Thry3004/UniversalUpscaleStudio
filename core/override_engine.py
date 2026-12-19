"""Override execution engine for Windows (DRS/NVAPI + DLLs) and Linux (Proton/OptiScaler).

Windows profiles use NVIDIA NVAPI. Proton variables use DXVK-NVAPI.
"""

from __future__ import annotations

import json
import shutil
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML, YAMLError

from core.backup import BackupManager, atomic_write, local_file, remove_file
from core.gpu_detector import GPUInfo, GPUTier, detect_system_graphics_status
from core.mod_diagnostics import MOD_LOG_FILES, ModDiagnosis, diagnose
from core.nvidia_drs import NvidiaDrsSession
from core.paths import AppPaths, get_bundled_mods_repo_dir
from core.presets_catalog import PresetItem, get_preset
from core.scanner import GameEntry, UserConfigManager
from core.security import scan_anti_cheat

# NVIDIA DRS setting IDs (NvApiDriverSettings.h)
DRS_DLSS_SR_DLL_OVERRIDE = 0x10E41E01  # "DLSS - Enable DLL Override"
DRS_DLSS_RR_DLL_OVERRIDE = 0x10E41E02  # "DLSS-RR - Enable DLL Override"
DRS_DLSS_FG_DLL_OVERRIDE = 0x10E41E03  # "DLSS-FG - Enable DLL Override"
DRS_DLSS_SR_PRESET_LETTER = 0x10E41DF3  # "DLSS - Forced Preset Letter"
DRS_DLSS_RR_PRESET_LETTER = 0x10E41DF7  # "DLSS-RR - Forced Preset Letter"
# "Enable Streamline override": makes Streamline read SL_DLSS_OVERRIDE=1 and load its
# over-the-air plugins from ProgramData instead of the game's sl.*.dll (NVIDIA App sets it).
DRS_STREAMLINE_OVERRIDE = 0x10E41E06
_DRS_MANAGED_IDS = {
    DRS_DLSS_SR_DLL_OVERRIDE, DRS_DLSS_RR_DLL_OVERRIDE, DRS_DLSS_FG_DLL_OVERRIDE,
    DRS_DLSS_SR_PRESET_LETTER, DRS_DLSS_RR_PRESET_LETTER, DRS_STREAMLINE_OVERRIDE,
}

OPTISCALER_DLL = "OptiScaler.dll"
OPTISCALER_INI = "OptiScaler.ini"
OPTISCALER_SUBDIR = "OptiScaler"
OPTISCALER_PROXY_NAMES = (
    "dxgi.dll",
    "winmm.dll",
    "d3d12.dll",
    "dbghelp.dll",
    "version.dll",
    "wininet.dll",
    "winhttp.dll",
)
DEFAULT_OPTISCALER_PROXY = "dxgi.dll"

NUKEM_DLL = "dlssg_to_fsr3_amd_is_better.dll"
NUKEM_SUBDIR = "dlssg-to-fsr3"
NUKEM_PROXY_NAMES = ("version.dll", "winhttp.dll", "dbghelp.dll")

# Files inside a mod release folder that must never be copied into a game directory
_MOD_SKIP_SUFFIXES = (".bat", ".sh", ".txt", ".md", ".reg", ".log", ".pdf", ".url")

_DLSS_QUALITY_KEYS = (
    "RenderPresetForAll",
    "RenderPresetDLAA",
    "RenderPresetUltraQuality",
    "RenderPresetQuality",
    "RenderPresetBalanced",
    "RenderPresetPerformance",
    "RenderPresetUltraPerformance",
)


@dataclass(frozen=True, slots=True)
class OverrideSelection:
    """User-selected preset triplet for a game."""

    dlss_sr_preset: str = "default"
    frame_gen_mode: str = "none"
    ray_recon_preset: str = "default"

    def to_dict(self) -> dict[str, str]:
        return {
            "dlss_sr": self.dlss_sr_preset,
            "frame_gen": self.frame_gen_mode,
            "ray_recon": self.ray_recon_preset,
        }


@dataclass(slots=True)
class EngineResult:
    """Detailed outcome of applying or restoring overrides."""

    success: bool
    dry_run: bool
    actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    proton_launch_command: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class ModFile:
    """A file to deploy into the game directory (source in mods_repo, destination name)."""

    source: Path
    dest_rel: str


def preset_number(preset: PresetItem) -> int | None:
    """Return the NVIDIA preset number (1 = A ... 15 = O) or None for 'default'."""
    if not preset.drs_value:
        return None
    return int(preset.drs_value, 16)


def preset_letter(preset: PresetItem) -> str | None:
    num = preset_number(preset)
    return chr(ord("A") + num - 1) if num else None


def _dll_stem(dll_name: str) -> str:
    return dll_name[:-4] if dll_name.lower().endswith(".dll") else dll_name


def patch_ini(text: str, updates: dict[str, dict[str, str]]) -> str:
    """Set `key=value` pairs inside INI sections, keeping every other line and comment.

    Missing keys are appended at the end of their section; missing sections are appended
    at the end of the file.
    """
    pending = {sec.lower(): dict(keys) for sec, keys in updates.items()}
    lookup = {sec: {key.lower(): (key, value) for key, value in keys.items()} for sec, keys in pending.items()}
    section_titles = {sec.lower(): sec for sec in updates}
    out: list[str] = []
    current: str | None = None

    def flush(section: str | None) -> None:
        if section is None or section not in pending:
            return
        remaining = pending.pop(section)
        if not remaining:
            return
        # Insert before trailing blank lines of the section
        insert_at = len(out)
        while insert_at > 0 and not out[insert_at - 1].strip():
            insert_at -= 1
        out[insert_at:insert_at] = [f"{k}={v}" for k, v in remaining.items()]

    for line in text.splitlines():
        stripped = line.strip()
        header = stripped.split(";", 1)[0].strip()
        if header.startswith("[") and header.endswith("]"):
            flush(current)
            current = header[1:-1].strip().lower()
            out.append(line)
            continue
        if current in lookup and "=" in stripped and not stripped.startswith((";", "#")):
            key = stripped.split("=", 1)[0].strip()
            match = lookup[current].get(key.lower())
            if match is not None:
                canonical, value = match
                pending.get(current, {}).pop(canonical, None)
                out.append(f"{key}={value}")
                continue
        out.append(line)
    flush(current)

    for sec_lower, remaining in pending.items():
        if out and out[-1].strip():
            out.append("")
        out.append(f"[{section_titles[sec_lower]}]")
        out.extend(f"{k}={v}" for k, v in remaining.items())

    return "\n".join(out) + "\n"


def optiscaler_ini_updates(
    selection: OverrideSelection,
    gpu: GPUInfo,
    game_has_native_dlssg: bool = False,
    game_uses_streamline: bool = False,
) -> dict[str, dict[str, str]]:
    """Return the OptiScaler.ini keys (OptiScaler 0.9.x) that implement the chosen presets.

    FGInput: `dlssg` reuses the game's own DLSS-G calls (Streamline games), `nukems` is the
    bundled dlssg-to-fsr3 path (needs DLSS-G in the game) and `upscaler` derives FG from the
    upscaler inputs. FGOutput: `fsrfg` (FSR 3.1 FG) or `nukems`.
    """
    sr = preset_number(get_preset("dlss_sr", selection.dlss_sr_preset))
    rr = preset_number(get_preset("ray_recon", selection.ray_recon_preset))
    is_nvidia = gpu.tier != GPUTier.AMD_INTEL_GENERIC
    fg_mode = selection.frame_gen_mode

    if is_nvidia:
        upscalers = {"Dx11Upscaler": "dlss", "Dx12Upscaler": "dlss", "VulkanUpscaler": "dlss"}
    elif fg_mode == "fsr31_optiscaler":
        upscalers = {"Dx11Upscaler": "fsr31", "Dx12Upscaler": "fsr31", "VulkanUpscaler": "fsr31"}
    else:
        # auto = FSR 4 on capable GPUs, XeSS otherwise (DX12); FSR 2.2 on DX11/Vulkan
        upscalers = {"Dx11Upscaler": "auto", "Dx12Upscaler": "auto", "VulkanUpscaler": "auto"}

    if fg_mode == "fsr3_nukem" and game_has_native_dlssg:
        frame_gen = {"Enabled": "true", "FGInput": "nukems", "FGOutput": "nukems"}
    elif fg_mode in ("fsr31_optiscaler", "fsr3_nukem"):
        fg_input = "dlssg" if game_has_native_dlssg and game_uses_streamline else "upscaler"
        frame_gen = {"Enabled": "true", "FGInput": fg_input, "FGOutput": "fsrfg"}
    else:
        frame_gen = {"Enabled": "false", "FGInput": "nofg", "FGOutput": "nofg"}

    def preset_block(num: int | None) -> dict[str, str]:
        if not is_nvidia or num is None:
            return {"RenderPresetOverride": "false"}
        block = {"RenderPresetOverride": "true"}
        block.update({key: str(num) for key in _DLSS_QUALITY_KEYS})
        return block

    return {
        "Upscalers": upscalers,
        "FrameGen": frame_gen,
        "DLSS": preset_block(sr),
        "DLSSD": preset_block(rr),
        # Info-level file log: lets the app tell whether frame generation really started
        "Log": {"LogToFile": "true", "LogLevel": "2"},
    }


def generate_optiscaler_ini(
    selection: OverrideSelection,
    gpu: GPUInfo,
    template: str | None = None,
    game_has_native_dlssg: bool = False,
    game_uses_streamline: bool = False,
) -> str:
    """Generate `OptiScaler.ini`, patching the shipped template when one is available."""
    header = "; Generated by Universal Upscale & FrameGen Studio\n"
    base = template if template is not None else header
    return patch_ini(
        base, optiscaler_ini_updates(selection, gpu, game_has_native_dlssg, game_uses_streamline)
    )


def generate_proton_env_vars(
    selection: OverrideSelection,
    gpu: GPUInfo,
    optiscaler_proxy: str = DEFAULT_OPTISCALER_PROXY,
    nukem_proxy: str = NUKEM_PROXY_NAMES[0],
    use_optiscaler: bool | None = None,
) -> dict[str, str]:
    """Build Proton environment variables (dxvk-nvapi named DRS settings + DLL overrides)."""
    sr_letter = preset_letter(get_preset("dlss_sr", selection.dlss_sr_preset))
    rr_letter = preset_letter(get_preset("ray_recon", selection.ray_recon_preset))
    is_nvidia = gpu.tier != GPUTier.AMD_INTEL_GENERIC

    drs: list[str] = []
    if is_nvidia:
        if sr_letter:
            drs.append("NGX_DLSS_SR_OVERRIDE=on")
            drs.append(f"NGX_DLSS_SR_OVERRIDE_RENDER_PRESET_SELECTION=render_preset_{sr_letter.lower()}")
        if rr_letter:
            drs.append("NGX_DLSS_RR_OVERRIDE=on")
            drs.append(f"NGX_DLSS_RR_OVERRIDE_RENDER_PRESET_SELECTION=render_preset_{rr_letter.lower()}")
        if selection.frame_gen_mode == "native_dlss_fg" and gpu.supports_native_fg:
            drs.append("NGX_DLSS_FG_OVERRIDE=on")

    dll_overrides: list[str] = []
    if use_optiscaler is None:
        use_optiscaler = selection.frame_gen_mode == "fsr31_optiscaler" or not is_nvidia
    if use_optiscaler:
        dll_overrides.append(f"{_dll_stem(optiscaler_proxy)}=n,b")
    elif selection.frame_gen_mode == "fsr3_nukem":
        dll_overrides.append(f"{_dll_stem(nukem_proxy)}=n,b")

    env: dict[str, str] = {}
    if is_nvidia:
        env["PROTON_ENABLE_NVAPI"] = "1"
    if drs:
        # DRS overrides only pick up newer DLSS models when NGX can update its DLLs
        env["PROTON_ENABLE_NGX_UPDATER"] = "1"
        env["DXVK_NVAPI_DRS_SETTINGS"] = ",".join(drs)
    if dll_overrides:
        env["WINEDLLOVERRIDES"] = ";".join(dll_overrides)
    return env


def generate_proton_launch_command(
    selection: OverrideSelection,
    gpu: GPUInfo,
    optiscaler_proxy: str = DEFAULT_OPTISCALER_PROXY,
    nukem_proxy: str = NUKEM_PROXY_NAMES[0],
    use_optiscaler: bool | None = None,
) -> str:
    """Format the full Steam/Proton launch command string."""
    env = generate_proton_env_vars(selection, gpu, optiscaler_proxy, nukem_proxy, use_optiscaler)
    parts: list[str] = []
    for key, val in env.items():
        if key in ("DXVK_NVAPI_DRS_SETTINGS", "WINEDLLOVERRIDES"):
            parts.append(f'{key}="{val}"')
        else:
            parts.append(f"{key}={val}")
    parts.append("%command%")
    return " ".join(parts)


def drs_settings_for_selection(selection: OverrideSelection, gpu: GPUInfo) -> dict[int, int]:
    """Return the Windows DRS settings (ID -> DWORD value) for the chosen presets."""
    if gpu.tier == GPUTier.AMD_INTEL_GENERIC:
        return {}
    settings: dict[int, int] = {}
    sr = preset_number(get_preset("dlss_sr", selection.dlss_sr_preset))
    rr = preset_number(get_preset("ray_recon", selection.ray_recon_preset))
    if sr is not None:
        settings[DRS_DLSS_SR_DLL_OVERRIDE] = 1
        settings[DRS_DLSS_SR_PRESET_LETTER] = sr
    if rr is not None:
        settings[DRS_DLSS_RR_DLL_OVERRIDE] = 1
        settings[DRS_DLSS_RR_PRESET_LETTER] = rr
    if selection.frame_gen_mode == "native_dlss_fg" and gpu.supports_native_fg:
        settings[DRS_DLSS_FG_DLL_OVERRIDE] = 1
    return settings


def drs_settings_for_mod(gpu: GPUInfo) -> dict[int, int]:
    """Driver settings while a DLL mod (OptiScaler / dlssg-to-fsr3) is installed on NVIDIA.

    The NVIDIA App's DLSS overrides set the DLL overrides and "Enable Streamline override"
    in the game profile. Streamline then loads its own over-the-air plugins from ProgramData
    instead of the game's sl.*.dll, which the mods cannot hook (OptiScaler logs "Failed to unhook DLSSG"
    and frame generation never starts). Turning those overrides off for this game keeps
    the game's plugins; restore puts the previous values back.
    """
    if gpu.tier == GPUTier.AMD_INTEL_GENERIC:
        return {}
    return {
        DRS_DLSS_SR_DLL_OVERRIDE: 0,
        DRS_DLSS_RR_DLL_OVERRIDE: 0,
        DRS_DLSS_FG_DLL_OVERRIDE: 0,
        DRS_STREAMLINE_OVERRIDE: 0,
    }


def _heroic_payload(path: Path, app_id: str, env_vars: dict[str, str]) -> bytes:
    data = json.loads(path.read_text(encoding="utf-8"))
    app_block = data.setdefault(app_id, {})
    options = app_block.setdefault("enviromentOptions", [])
    existing = {item.get("key"): item for item in options}
    for key, value in env_vars.items():
        if key in existing:
            existing[key]["value"] = _merge_env(key, existing[key].get("value"), value)
        else:
            options.append({"key": key, "value": value})
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _merge_env(key: str, previous: object, value: str) -> str:
    separators = {"WINEDLLOVERRIDES": ";", "DXVK_NVAPI_DRS_SETTINGS": ","}
    separator = separators.get(key)
    if not separator or not isinstance(previous, str) or not previous.strip():
        return value
    new_items = value.split(separator)
    changed = {item.partition("=")[0].strip().casefold() for item in new_items}
    old_items = []
    for item in previous.split(separator):
        names, equals, setting = item.partition("=")
        aliases = names.split(",") if key == "WINEDLLOVERRIDES" else [names]
        kept = [alias for alias in aliases if alias.strip() and alias.strip().casefold() not in changed]
        if kept:
            old_items.append(",".join(kept) + equals + setting)
    return separator.join([*old_items, *new_items])


def _lutris_payload(path: Path, env_vars: dict[str, str]) -> bytes:
    yaml = YAML()
    yaml.preserve_quotes = True
    data = yaml.load(path.read_text(encoding="utf-8"))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("A configuração do Lutris deve ser um mapa YAML.")
    if data.get("system") is None:
        data["system"] = {}
    system = data["system"]
    if not isinstance(system, dict):
        raise ValueError("A seção system do Lutris deve ser um mapa YAML.")
    if system.get("env") is None:
        system["env"] = {}
    env = system["env"]
    if not isinstance(env, dict):
        raise ValueError("A seção system.env do Lutris deve ser um mapa YAML.")
    for key, value in env_vars.items():
        env[key] = _merge_env(key, env.get(key), value)
    output = StringIO()
    yaml.dump(data, output)
    return output.getvalue().encode("utf-8")


def apply_to_heroic_config(
    heroic_config_dir: Path,
    app_id: str,
    env_vars: dict[str, str],
    dry_run: bool = False,
) -> Path | None:
    target = local_file(heroic_config_dir / "GamesConfig", f"{app_id}.json")
    if not target.is_file():
        return None
    content = _heroic_payload(target, app_id, env_vars)
    if not dry_run:
        atomic_write(target, lambda tmp: tmp.write_bytes(content))
    return target


def apply_to_lutris_config(
    lutris_yaml_path: Path,
    env_vars: dict[str, str],
    dry_run: bool = False,
) -> Path | None:
    if not lutris_yaml_path.is_file():
        return None
    content = _lutris_payload(lutris_yaml_path, env_vars)
    if not dry_run:
        atomic_write(lutris_yaml_path, lambda tmp: tmp.write_bytes(content))
    return lutris_yaml_path


class OverrideEngine:
    """Executes safe, transactional upscaling and frame generation overrides."""

    def __init__(
        self,
        paths: AppPaths,
        backup_manager: BackupManager,
        config_manager: UserConfigManager,
        platform_override: str | None = None,
        drs_session_factory=NvidiaDrsSession,
    ) -> None:
        self.paths = paths
        self.backup = backup_manager
        self.config = config_manager
        self.platform = (platform_override or sys.platform).lower()
        self.drs_session_factory = drs_session_factory

    @property
    def is_windows(self) -> bool:
        return self.platform.startswith("win")

    @property
    def optiscaler_proxy(self) -> str:
        name = str(self.config.data.get("optiscaler_proxy") or DEFAULT_OPTISCALER_PROXY).lower()
        return name if name in OPTISCALER_PROXY_NAMES else DEFAULT_OPTISCALER_PROXY

    def _mod_search_dirs(self) -> list[Path]:
        dirs = [self.paths.mods_repo_dir]
        bundled = get_bundled_mods_repo_dir()
        if bundled != self.paths.mods_repo_dir:
            dirs.append(bundled)
        return dirs

    def _check_game(self, game: GameEntry) -> None:
        if not game.install_dir.is_dir():
            raise ValueError("O diretório de instalação do jogo está indisponível.")
        report = game.anti_cheat
        if not report.detected:
            report = scan_anti_cheat(game.install_dir)
        if report.detected:
            raise ValueError(f"Operação bloqueada pelo Escudo Anti-Cheat ({', '.join(report.systems)}).")

    def _nukem_proxy(self) -> str:
        return next(
            (file.dest_rel for file in self._resolve_nukem() if file.dest_rel in NUKEM_PROXY_NAMES),
            NUKEM_PROXY_NAMES[0],
        )

    def _optiscaler_bundles_nukem(self) -> bool:
        return any(
            (base / OPTISCALER_SUBDIR / NUKEM_DLL).is_file() for base in self._mod_search_dirs()
        )

    def _nukem_through_optiscaler(self, selection: OverrideSelection) -> bool:
        """dlssg-to-fsr3 without its standalone release: use the copy bundled with OptiScaler 0.9+."""
        return (
            selection.frame_gen_mode == "fsr3_nukem"
            and not self._resolve_nukem()
            and self._optiscaler_bundles_nukem()
        )

    def preview_proton(self, selection: OverrideSelection, gpu: GPUInfo) -> str:
        via_opti = None
        if self._nukem_through_optiscaler(selection):
            via_opti = True
        return generate_proton_launch_command(
            selection, gpu, optiscaler_proxy=self.optiscaler_proxy, nukem_proxy=self._nukem_proxy(),
            use_optiscaler=via_opti,
        )

    @staticmethod
    def launcher_path(game: GameEntry) -> Path | None:
        if game.source == "Heroic" and game.store_app_id:
            config_dir = game.store_metadata.get("heroic_config_dir")
            if config_dir:
                if Path(game.store_app_id).name != game.store_app_id or game.store_app_id == "..":
                    raise ValueError("Identificador de jogo do Heroic inválido.")
                return local_file(Path(config_dir).resolve() / "GamesConfig", f"{game.store_app_id}.json")
        if game.source == "Lutris" and game.store_metadata.get("lutris_yaml"):
            path = Path(game.store_metadata["lutris_yaml"])
            return local_file(path.parent.resolve(), path.name)
        return None

    def apply_override(
        self,
        game: GameEntry,
        selection: OverrideSelection,
        gpu: GPUInfo,
        dry_run: bool = False,
        *,
        apply_launcher: bool = False,
    ) -> EngineResult:
        try:
            self._check_game(game)
            return self._apply_override(game, selection, gpu, dry_run, apply_launcher)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, YAMLError) as exc:
            return EngineResult(success=False, dry_run=dry_run, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - never let a bug escape into the Qt slot
            return EngineResult(success=False, dry_run=dry_run, error=f"Erro inesperado: {exc!r}")

    def _apply_override(
        self, game: GameEntry, selection: OverrideSelection, gpu: GPUInfo,
        dry_run: bool, apply_launcher: bool,
    ) -> EngineResult:
        sr_preset = get_preset("dlss_sr", selection.dlss_sr_preset)
        rr_preset = get_preset("ray_recon", selection.ray_recon_preset)
        fg_preset = get_preset("frame_gen", selection.frame_gen_mode)

        if gpu.tier == GPUTier.AMD_INTEL_GENERIC:
            if fg_preset.requires_native_fg:
                return EngineResult(
                    success=False,
                    dry_run=dry_run,
                    error="DLSS Frame Generation nativo é exclusivo de GPUs NVIDIA RTX 40/50. Selecione FSR 3.1 Universal (OptiScaler).",
                )
            if sr_preset.requires_nvidia or rr_preset.requires_nvidia:
                return EngineResult(
                    success=False,
                    dry_run=dry_run,
                    error="Presets exclusivos NVIDIA DLSS estão bloqueados em GPUs AMD/Intel. Use 'Padrão' com OptiScaler.",
                )

        if gpu.tier == GPUTier.NVIDIA_TURING_AMPERE and fg_preset.requires_native_fg:
            return EngineResult(
                success=False,
                dry_run=dry_run,
                error="DLSS FG/MFG nativo não é suportado em GPUs RTX 20/30. Use FSR 3 (dlssg-to-fsr3) ou FSR 3.1 (OptiScaler).",
            )

        actions: list[str] = []
        warnings: list[str] = []
        prefix = "[DRY-RUN] " if dry_run else ""

        if gpu.tier == GPUTier.NVIDIA_TURING_AMPERE and selection.dlss_sr_preset in ("M", "L"):
            warnings.append(
                f"Preset {selection.dlss_sr_preset} usa Transformer 2ª geração (sem FP8 nativo na série RTX 20/30); pode haver custo extra de FPS."
            )

        game_has_dlssg = any(d.name.lower() == "nvngx_dlssg.dll" for d in game.upscaler_dlls)
        exe_dir = game.executable.parent if game.executable is not None else game.install_dir
        game_uses_streamline = (exe_dir / "sl.interposer.dll").is_file()
        needs_optiscaler = (
            selection.frame_gen_mode == "fsr31_optiscaler" or gpu.tier == GPUTier.AMD_INTEL_GENERIC
        )
        if not needs_optiscaler and self._nukem_through_optiscaler(selection):
            needs_optiscaler = True
            warnings.append(
                "dlssg-to-fsr3 avulso não encontrado: usando a cópia incluída no OptiScaler "
                "(entrada e saída de FG 'nukems')."
            )
        needs_nukem = selection.frame_gen_mode == "fsr3_nukem" and not needs_optiscaler

        if selection.frame_gen_mode == "fsr3_nukem" and gpu.tier == GPUTier.AMD_INTEL_GENERIC and not game_has_dlssg:
            warnings.append(
                "Sem DLSS Frame Generation no jogo, o dlssg-to-fsr3 é substituído pelo FSR 3.1 FG do OptiScaler."
            )
        elif selection.frame_gen_mode == "fsr3_nukem" and not game_has_dlssg:
            warnings.append(
                "dlssg-to-fsr3 só funciona em jogos com DLSS Frame Generation nativo "
                "(nvngx_dlssg.dll não foi encontrada neste jogo)."
            )
        if selection.frame_gen_mode == "native_dlss_fg":
            warnings.append(
                "O override apenas força a DLL/modelo mais recente de DLSS FG: ative Frame "
                "Generation no menu gráfico do jogo."
            )

        # Resolve mod files
        mod_files: list[ModFile] = []
        generated_files: dict[str, str] = {}
        nukem_proxy = NUKEM_PROXY_NAMES[0]

        if needs_optiscaler:
            files, template = self._resolve_optiscaler(self.optiscaler_proxy)
            if not files:
                msg = (
                    f"OptiScaler não encontrado em '{self.paths.mods_repo_dir}'. Extraia a release "
                    f"oficial em '{self.paths.mods_repo_dir / OPTISCALER_SUBDIR}' (precisa conter {OPTISCALER_DLL})."
                )
                if not dry_run:
                    return EngineResult(success=False, dry_run=dry_run, error=msg)
                warnings.append(msg)
            mod_files.extend(files)
            generated_files[OPTISCALER_INI] = generate_optiscaler_ini(
                selection, gpu, template=template, game_has_native_dlssg=game_has_dlssg,
                game_uses_streamline=game_uses_streamline,
            )
        elif needs_nukem:
            files = self._resolve_nukem()
            if not files:
                msg = (
                    f"dlssg-to-fsr3 não encontrado em '{self.paths.mods_repo_dir}'. Extraia a release "
                    f"oficial em '{self.paths.mods_repo_dir / NUKEM_SUBDIR}' (precisa de {NUKEM_DLL} "
                    f"e de {' / '.join(NUKEM_PROXY_NAMES)})."
                )
                if not dry_run:
                    return EngineResult(success=False, dry_run=dry_run, error=msg)
                warnings.append(msg)
            mod_files.extend(files)
            proxy = next((f.dest_rel for f in files if f.dest_rel in NUKEM_PROXY_NAMES), None)
            nukem_proxy = proxy or nukem_proxy

        if not self.is_windows:
            drs_settings = {}
        elif (needs_optiscaler or needs_nukem) and game_uses_streamline:
            drs_settings = drs_settings_for_mod(gpu)
            if drs_settings:
                warnings.append(
                    "Os overrides de DLL do DLSS (NVIDIA App) ficam desligados no perfil deste jogo "
                    "enquanto o mod estiver aplicado: com eles o Streamline ignora as DLLs do jogo e o "
                    "mod não consegue ativar o Frame Generation. A restauração os religa."
                )
        elif needs_optiscaler:
            drs_settings = {}
        else:
            drs_settings = drs_settings_for_selection(selection, gpu)
        executable = game.executable.resolve() if game.executable is not None else None
        game_dir = game.install_dir.resolve()
        if drs_settings and (
            executable is None or not executable.is_file() or not executable.is_relative_to(game_dir)
        ):
            raise ValueError("Selecione o executável do jogo para aplicar o perfil NVIDIA.")
        deploy_dir = executable.parent if executable is not None else game_dir
        if not deploy_dir.is_relative_to(game_dir):
            raise ValueError("O executável está fora do diretório do jogo.")

        names = [file.dest_rel for file in mod_files] + list(generated_files)
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("A release do mod contém arquivos com destinos duplicados.")
        destinations = {name: local_file(deploy_dir, name) for name in names}
        for path in destinations.values():
            local_file(game_dir, path.relative_to(game_dir).as_posix())

        proton_cmd = ""
        launcher = None
        manifest = self.backup.get_manifest(game.game_id)
        if self.is_windows:
            if apply_launcher:
                raise ValueError("A integração Heroic/Lutris está disponível no Linux.")
            status = detect_system_graphics_status(platform_override="win32", gpu=gpu)
            if status.hags_enabled is False and selection.frame_gen_mode != "none":
                warnings.append("HAGS está desativado no Windows. Alguns modos de Frame Generation o exigem.")
        else:
            env_vars = generate_proton_env_vars(
                selection, gpu, self.optiscaler_proxy, nukem_proxy, use_optiscaler=needs_optiscaler
            )
            proton_cmd = generate_proton_launch_command(
                selection, gpu, self.optiscaler_proxy, nukem_proxy, use_optiscaler=needs_optiscaler
            )
            actions.append(f"{prefix}Comando Proton: {proton_cmd}")
            previously_managed = bool(manifest and manifest.extra_metadata.get("launcher"))
            if apply_launcher or previously_managed:
                path = self.launcher_path(game)
                if path is None or (not path.is_file() and not previously_managed):
                    raise ValueError("Arquivo de configuração do launcher indisponível para este jogo.")
                source = (
                    self.backup.game_backup_dir(game.game_id) / "launcher.original"
                    if previously_managed else path
                )
                if game.source == "Heroic":
                    content = _heroic_payload(source, str(game.store_app_id), env_vars)
                else:
                    content = _lutris_payload(source, env_vars)
                launcher = (path, content)
                actions.append(f"{prefix}Configuração de {game.source}: {path}")

        if self.backup.has_backup(game.game_id):
            previous = self.restore_game(game, dry_run=dry_run)
            if not previous.success:
                raise ValueError(f"Não foi possível reverter a configuração anterior: {previous.error}")
            actions.extend(previous.actions)
            warnings.extend(previous.warnings)

        if drs_settings:
            actions.append(f"{prefix}Perfil do driver NVIDIA para {executable.name}.")
        actions.extend(f"{prefix}Copiado: {mod.source.name} -> {destinations[mod.dest_rel]}" for mod in mod_files)
        actions.extend(f"{prefix}Gerado: {destinations[name]}" for name in generated_files)

        has_changes = bool(destinations or drs_settings or launcher)
        if not has_changes and not actions:
            actions.append(f"{prefix}Nenhuma alteração necessária para esta seleção.")
        if dry_run:
            return EngineResult(True, True, actions, warnings, proton_cmd)
        if not has_changes:
            if game.applied_profile is not None:
                self.config.set_applied_profile(game.game_id, None)
                game.applied_profile = None
            return EngineResult(True, False, actions, warnings, proton_cmd)

        existing_files = []
        added_files = []
        for dest in destinations.values():
            (existing_files if dest.exists() else added_files).append(dest.relative_to(game_dir).as_posix())

        backup_written = False
        driver_save_attempted = False
        try:
            with ExitStack() as stack:
                metadata: dict[str, Any] = {"selection": selection.to_dict()}
                drs = None
                if drs_settings:
                    drs = stack.enter_context(self.drs_session_factory())
                    metadata["drs_baseline"] = drs.stage(
                        executable, f"Universal Upscale Studio ({game.game_id})", drs_settings
                    )
                self.backup.create_snapshot(
                    game.game_id, game.name, game_dir, existing_files, added_files, metadata, launcher
                )
                backup_written = True
                for mod in mod_files:
                    atomic_write(destinations[mod.dest_rel], lambda tmp, src=mod.source: shutil.copyfile(src, tmp))
                for name, content in generated_files.items():
                    atomic_write(
                        destinations[name], lambda tmp, text=content: tmp.write_text(text, encoding="utf-8")
                    )
                if launcher:
                    path, data = launcher
                    atomic_write(path, lambda tmp: tmp.write_bytes(data))
                self.backup.record_deployed(
                    game.game_id, game_dir, [dest.relative_to(game_dir).as_posix() for dest in destinations.values()]
                )
                if drs:
                    driver_save_attempted = True
                    drs.save()
                self.config.set_applied_profile(game.game_id, selection.to_dict())
                game.applied_profile = selection.to_dict()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            if backup_written:
                rollback = self._restore_game(game, False, restore_driver=driver_save_attempted)
                if not rollback.success:
                    return EngineResult(
                        False, False, error=f"{exc}. Reversão pendente: {rollback.error}"
                    )
                return EngineResult(False, False, error=f"{exc}. Arquivos revertidos ao estado original.")
            raise

        return EngineResult(True, False, actions, warnings, proton_cmd)

    def restore_game(self, game: GameEntry, dry_run: bool = False) -> EngineResult:
        # No anti-cheat check here: removing injected files is exactly what a game that
        # gained anti-cheat after an update needs.
        try:
            return self._restore_game(game, dry_run)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return EngineResult(False, dry_run, error=str(exc))

    def _restore_game(
        self, game: GameEntry, dry_run: bool, *, restore_driver: bool = True
    ) -> EngineResult:
        """Restore files and launcher first, then the driver profile.

        A driver failure (no NVIDIA driver anymore, profile deleted by the user, backup
        opened on Linux) becomes a warning, so it never leaves mod files in the game.
        """
        manifest = self.backup.get_manifest(game.game_id)
        metadata = manifest.extra_metadata if manifest else {}
        baseline = metadata.get("drs_baseline")
        warnings: list[str] = []
        if self.is_windows and metadata.get("drs_profile") and not baseline:
            warnings.append(
                "O backup antigo não inclui os valores anteriores do perfil NVIDIA. "
                "Confira o perfil no driver para restaurar esses valores manualmente."
            )
        try:
            launcher_path = self.launcher_path(game) if metadata.get("launcher") else None
        except ValueError as exc:
            launcher_path = None
            warnings.append(f"Configuração do launcher não restaurada: {exc}")
        result = self.backup.restore_original(
            game.game_id, dry_run, expected_game_dir=game.install_dir,
            launcher_path=launcher_path, discard=False,
        )
        if not result.success and metadata.get("launcher") and launcher_path is None:
            result = self._restore_without_launcher(game, dry_run)
        if not result.success:
            return EngineResult(False, dry_run, warnings=warnings, error=result.message)
        warnings.extend(result.warnings)

        if baseline and restore_driver:
            try:
                if not self.is_windows:
                    raise ValueError("o backup foi feito no Windows")
                executable = Path(baseline["executable"]).resolve()
                if not executable.is_relative_to(game.install_dir.resolve()) or not all(
                    int(setting) in _DRS_MANAGED_IDS for setting in baseline["values"]
                ):
                    raise ValueError("o backup inclui opções ou caminhos inesperados")
                if not dry_run:
                    with self.drs_session_factory() as drs:
                        drs.stage_restore(baseline)
                        drs.save()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                values = ", ".join(
                    f"0x{int(k):08X}={'padrão' if v is None else v}"
                    for k, v in dict(baseline.get("values", {})).items()
                )
                warnings.append(
                    f"O perfil NVIDIA não foi restaurado ({exc}). Confira no NVIDIA Profile Inspector "
                    f"o perfil '{baseline.get('profile')}' de {baseline.get('executable')}; "
                    f"valores anteriores: {values}."
                )
        if not dry_run:
            self.config.set_applied_profile(game.game_id, None)
            game.applied_profile = None
            self.backup.discard(game.game_id)
            self._remove_mod_logs(game, manifest)
        return EngineResult(True, dry_run, actions=[result.message], warnings=warnings)

    @staticmethod
    def _deploy_dir(game: GameEntry) -> Path:
        return game.executable.parent if game.executable is not None else game.install_dir

    def _remove_mod_logs(self, game: GameEntry, manifest) -> None:
        """Delete the logs OptiScaler / dlssg-to-fsr3 wrote, once their DLLs are gone."""
        added = {Path(rel).name.casefold() for rel in (manifest.added_files if manifest else [])}
        if not added & {name.casefold() for name in (*OPTISCALER_PROXY_NAMES, NUKEM_DLL)}:
            return
        game_dir = game.install_dir.resolve()
        for name in MOD_LOG_FILES:
            try:
                path = local_file(game_dir, (self._deploy_dir(game).resolve() / name).relative_to(game_dir).as_posix())
                if path.is_file():
                    remove_file(path)
            except (OSError, ValueError):
                continue

    def diagnose(self, game: GameEntry) -> ModDiagnosis | None:
        """Read the mod logs of a game that has a DLL mod applied by this app."""
        manifest = self.backup.get_manifest(game.game_id)
        if manifest is None:
            return None
        added = {Path(rel).name.casefold() for rel in manifest.added_files}
        if not added & {name.casefold() for name in (*OPTISCALER_PROXY_NAMES, NUKEM_DLL)}:
            return None
        try:
            applied_at = datetime.fromisoformat(manifest.created_at).astimezone().replace(tzinfo=None)
        except ValueError:
            applied_at = None
        return diagnose(self._deploy_dir(game), applied_at)

    def _restore_without_launcher(self, game: GameEntry, dry_run: bool):
        """Restore game files when the launcher file of the backup can no longer be located."""
        manifest = self.backup.get_manifest(game.game_id)
        launcher = manifest.extra_metadata.get("launcher") if manifest else None
        path = Path(launcher["path"]) if isinstance(launcher, dict) and launcher.get("path") else None
        return self.backup.restore_original(
            game.game_id, dry_run, expected_game_dir=game.install_dir, launcher_path=path, discard=False,
        )

    def _resolve_optiscaler(self, proxy_name: str) -> tuple[list[ModFile], str | None]:
        """Locate an OptiScaler release; `OptiScaler.dll` is deployed renamed to `proxy_name`.

        Preferred layout: `mods_repo/OptiScaler/` with the full extracted release (all of
        its files are copied next to the game exe, as the OptiScaler wiki instructs).
        Legacy layout: a bare `mods_repo/OptiScaler.dll` (+ optional `OptiScaler.ini`).
        """
        for base in self._mod_search_dirs():
            release_dir = base / OPTISCALER_SUBDIR
            if (release_dir / OPTISCALER_DLL).is_file():
                files: list[ModFile] = []
                for src in sorted(release_dir.rglob("*")):
                    if not src.is_file() or src.suffix.lower() in _MOD_SKIP_SUFFIXES:
                        continue
                    rel = src.relative_to(release_dir).as_posix()
                    if rel.lower() == OPTISCALER_INI.lower():
                        continue  # generated from the template below
                    if rel.lower() == OPTISCALER_DLL.lower():
                        rel = proxy_name
                    files.append(ModFile(src, rel))
                return files, self._read_template(release_dir / OPTISCALER_INI)
            if (base / OPTISCALER_DLL).is_file():
                return [ModFile(base / OPTISCALER_DLL, proxy_name)], self._read_template(
                    base / OPTISCALER_INI
                )
        return [], None

    def _resolve_nukem(self) -> list[ModFile]:
        """Locate dlssg-to-fsr3 ("Universal" install: main DLL + one generic proxy DLL)."""
        for base in self._mod_search_dirs():
            release = base / NUKEM_SUBDIR
            variants = [f"dll_{_dll_stem(name)}" for name in NUKEM_PROXY_NAMES]
            for folder in (release, *(release / variant for variant in variants), base):
                main_dll = folder / NUKEM_DLL
                if not main_dll.is_file():
                    continue
                proxy = next((folder / n for n in NUKEM_PROXY_NAMES if (folder / n).is_file()), None)
                if proxy is None:
                    continue
                return [ModFile(main_dll, NUKEM_DLL), ModFile(proxy, proxy.name)]
        return []

    @staticmethod
    def _read_template(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8-sig", errors="ignore") if path.is_file() else None
        except OSError:
            return None
