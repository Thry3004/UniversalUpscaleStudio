"""Override execution engine for Windows (DRS/NVAPI + DLLs) and Linux (Proton/OptiScaler).

References used for the formats generated here:
- NVIDIA DRS setting IDs: NVIDIA Profile Inspector `CustomSettingNames.xml`.
- Proton/Linux DRS overrides: dxvk-nvapi wiki "Passing driver settings"
  (`DXVK_NVAPI_DRS_SETTINGS=name=value,...`, names and values case-insensitive).
- OptiScaler: wiki "Manual Installation" and the shipped `OptiScaler.ini`
  (`OptiScaler.dll` renamed to a proxy such as `dxgi.dll`; `[FrameGen] FGInput/FGOutput`;
  `[DLSS]`/`[DLSSD] RenderPreset*` numeric presets, 1 = A ... 15 = O).
- dlssg-to-fsr3: README "Universal" install (`dlssg_to_fsr3_amd_is_better.dll` plus one of
  `version.dll`, `winhttp.dll` or `dbghelp.dll`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from core.backup import BackupManager
from core.gpu_detector import GPUInfo, GPUTier, detect_system_graphics_status
from core.paths import AppPaths, get_bundled_mods_repo_dir
from core.presets_catalog import PresetItem, get_preset
from core.scanner import GameEntry, UserConfigManager

# NVIDIA DRS setting IDs (NVIDIA Profile Inspector CustomSettingNames.xml)
DRS_DLSS_SR_DLL_OVERRIDE = 0x10E41E01  # "DLSS - Enable DLL Override"
DRS_DLSS_RR_DLL_OVERRIDE = 0x10E41E02  # "DLSS-RR - Enable DLL Override"
DRS_DLSS_FG_DLL_OVERRIDE = 0x10E41E03  # "DLSS-FG - Enable DLL Override"
DRS_DLSS_SR_PRESET_LETTER = 0x10E41DF3  # "DLSS - Forced Preset Letter"
DRS_DLSS_RR_PRESET_LETTER = 0x10E41DF7  # "DLSS-RR - Forced Preset Letter"

_DRS_SETTING_NAMES: dict[int, str] = {
    DRS_DLSS_SR_DLL_OVERRIDE: "DLSS - Enable DLL Override",
    DRS_DLSS_RR_DLL_OVERRIDE: "DLSS-RR - Enable DLL Override",
    DRS_DLSS_FG_DLL_OVERRIDE: "DLSS-FG - Enable DLL Override",
    DRS_DLSS_SR_PRESET_LETTER: "DLSS - Forced Preset Letter",
    DRS_DLSS_RR_PRESET_LETTER: "DLSS-RR - Forced Preset Letter",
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

PROFILE_INSPECTOR_EXE = "nvidiaProfileInspector.exe"
PROFILE_INSPECTOR_SUBDIR = "nvidiaProfileInspector"

# Files inside a mod release folder that must never be copied into a game directory
_MOD_SKIP_SUFFIXES = (".bat", ".sh", ".txt", ".md", ".reg", ".log", ".pdf", ".url")

_DLSS_QUALITY_KEYS = (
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
        if stripped.startswith("[") and stripped.endswith("]"):
            flush(current)
            current = stripped[1:-1].strip().lower()
            out.append(line)
            continue
        if current in pending and "=" in stripped and not stripped.startswith((";", "#")):
            key = stripped.split("=", 1)[0].strip()
            match = next((k for k in pending[current] if k.lower() == key.lower()), None)
            if match is not None:
                out.append(f"{key}={pending[current].pop(match)}")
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
) -> dict[str, dict[str, str]]:
    """Return the OptiScaler.ini keys that implement the chosen presets."""
    sr = preset_number(get_preset("dlss_sr", selection.dlss_sr_preset))
    rr = preset_number(get_preset("ray_recon", selection.ray_recon_preset))
    is_nvidia = gpu.tier != GPUTier.AMD_INTEL_GENERIC
    fg_mode = selection.frame_gen_mode

    if is_nvidia:
        upscalers = {"Dx11Upscaler": "dlss", "Dx12Upscaler": "dlss", "VulkanUpscaler": "dlss"}
    elif fg_mode == "fsr31_optiscaler":
        upscalers = {"Dx11Upscaler": "fsr31", "Dx12Upscaler": "ffx", "VulkanUpscaler": "ffx"}
    else:
        # auto = FSR 4 on capable GPUs, XeSS otherwise (DX12); FSR 2.2 on DX11/Vulkan
        upscalers = {"Dx11Upscaler": "auto", "Dx12Upscaler": "auto", "VulkanUpscaler": "auto"}

    fg_input = "dlssg" if game_has_native_dlssg else "upscaler"
    if fg_mode == "fsr31_optiscaler":
        frame_gen = {"Enabled": "true", "FGInput": fg_input, "FGOutput": "fsrfg"}
    elif fg_mode == "fsr3_nukem":
        frame_gen = {
            "Enabled": "true",
            "FGInput": fg_input,
            "FGOutput": "dlssg",
            "FGNvngxReplacement": "Nukems",
        }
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
    }


def generate_optiscaler_ini(
    selection: OverrideSelection,
    gpu: GPUInfo,
    template: str | None = None,
    game_has_native_dlssg: bool = False,
) -> str:
    """Generate `OptiScaler.ini`, patching the shipped template when one is available."""
    header = "; Generated by Universal Upscale & FrameGen Studio\n"
    base = template if template is not None else header
    return patch_ini(base, optiscaler_ini_updates(selection, gpu, game_has_native_dlssg))


def generate_proton_env_vars(
    selection: OverrideSelection,
    gpu: GPUInfo,
    optiscaler_proxy: str = DEFAULT_OPTISCALER_PROXY,
    nukem_proxy: str = NUKEM_PROXY_NAMES[0],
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
    if selection.frame_gen_mode == "fsr31_optiscaler" or not is_nvidia:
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
) -> str:
    """Format the full Steam/Proton launch command string."""
    env = generate_proton_env_vars(selection, gpu, optiscaler_proxy, nukem_proxy)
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


def generate_nvidia_nip_xml(game_name: str, exe_name: str, settings: dict[int, int]) -> str:
    """Generate an NVIDIA Profile Inspector (`.nip`) profile with the given DRS settings."""
    settings_xml = [
        "      <ProfileSetting>"
        f"<SettingNameInfo>{escape(_DRS_SETTING_NAMES.get(sid, ''))}</SettingNameInfo>"
        f"<SettingID>{sid}</SettingID>"
        f"<SettingValue>{val}</SettingValue>"
        "<ValueType>Dword</ValueType>"
        "</ProfileSetting>"
        for sid, val in settings.items()
    ]
    joined = "\n".join(settings_xml)
    return (
        '<?xml version="1.0" encoding="utf-16"?>\n'
        "<ArrayOfProfile>\n"
        "  <Profile>\n"
        f"    <ProfileName>{escape(game_name)}</ProfileName>\n"
        "    <Executeables>\n"
        f"      <string>{escape(exe_name.lower())}</string>\n"
        "    </Executeables>\n"
        "    <Settings>\n"
        f"{joined}\n"
        "    </Settings>\n"
        "  </Profile>\n"
        "</ArrayOfProfile>\n"
    )


def import_nip_with_profile_inspector(exe: Path, nip_path: Path) -> tuple[bool, str]:
    """Import a `.nip` into the NVIDIA driver via `nvidiaProfileInspector.exe -silentImport`."""
    try:
        proc = subprocess.run(
            [str(exe), "-silentImport", str(nip_path)],
            capture_output=True,
            timeout=60,
            check=False,
        )
        if proc.returncode == 0:
            return True, "perfil importado no driver"
        return False, f"Profile Inspector retornou código {proc.returncode}"
    except subprocess.TimeoutExpired:
        return False, "Profile Inspector não respondeu em 60 s"
    except OSError as exc:
        # ERROR_ELEVATION_REQUIRED: the exe asks for admin rights -> ask Windows (UAC)
        if getattr(exc, "winerror", None) == 740 and hasattr(os, "startfile"):
            os.startfile(str(exe), "runas", f'-silentImport "{nip_path}"')  # type: ignore[attr-defined]
            return True, "importação enviada com elevação (confirme o UAC)"
        return False, f"falha ao executar Profile Inspector: {exc}"


def apply_to_heroic_config(
    heroic_config_dir: Path,
    app_id: str,
    env_vars: dict[str, str],
    dry_run: bool = False,
) -> Path | None:
    """Inject Proton environment variables into a Heroic GamesConfig JSON file."""
    games_cfg_dir = heroic_config_dir / "GamesConfig"
    target = games_cfg_dir / f"{app_id}.json"
    if not target.exists():
        return None

    data: dict[str, Any] = json.loads(target.read_text(encoding="utf-8"))
    app_block = data.setdefault(app_id, {})
    env_list = app_block.setdefault("enviromentOptions", [])
    existing = {str(item.get("key")): item for item in env_list if isinstance(item, dict)}

    for k, v in env_vars.items():
        if k in existing:
            existing[k]["value"] = v
        else:
            env_list.append({"key": k, "value": v})

    if not dry_run:
        target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return target


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block_end(lines: list[str], start: int, parent_indent: int) -> int:
    """Index after the last line nested deeper than `parent_indent`, starting below `start`."""
    end = start + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line.lstrip().startswith("#") and _indent_of(line) <= parent_indent:
            break
        end += 1
    # Do not swallow trailing blank lines
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def apply_to_lutris_config(
    lutris_yaml_path: Path,
    env_vars: dict[str, str],
    dry_run: bool = False,
) -> Path | None:
    """Inject environment variables into `system: env:` of a Lutris game YAML (no YAML deps)."""
    if not lutris_yaml_path.exists():
        return None

    lines = lutris_yaml_path.read_text(encoding="utf-8").splitlines()
    new_entries = [f"    {k}: '{v}'" for k, v in env_vars.items()]

    system_idx = next((i for i, ln in enumerate(lines) if ln.rstrip() == "system:"), None)
    if system_idx is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["system:", "  env:", *new_entries])
    else:
        system_end = _block_end(lines, system_idx, 0)
        env_idx = next(
            (
                i
                for i in range(system_idx + 1, system_end)
                if lines[i].strip() == "env:" and _indent_of(lines[i]) == 2
            ),
            None,
        )
        if env_idx is None:
            lines[system_end:system_end] = ["  env:", *new_entries]
        else:
            env_end = _block_end(lines, env_idx, 2)
            kept = [
                ln
                for ln in lines[env_idx + 1 : env_end]
                if ln.strip().split(":", 1)[0].strip() not in env_vars
            ]
            lines[env_idx + 1 : env_end] = kept + new_entries

    if not dry_run:
        lutris_yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lutris_yaml_path


class OverrideEngine:
    """Executes safe, transactional upscaling and frame generation overrides."""

    def __init__(
        self,
        paths: AppPaths,
        backup_manager: BackupManager,
        config_manager: UserConfigManager,
        platform_override: str | None = None,
        nip_importer: Callable[[Path, Path], tuple[bool, str]] | None = None,
    ) -> None:
        self.paths = paths
        self.backup = backup_manager
        self.config = config_manager
        self.platform = (platform_override or sys.platform).lower()
        self.nip_importer = nip_importer or import_nip_with_profile_inspector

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

    def apply_override(
        self,
        game: GameEntry,
        selection: OverrideSelection,
        gpu: GPUInfo,
        dry_run: bool = False,
    ) -> EngineResult:
        """Validate safety/hardware rules and apply (or simulate) the selected presets."""
        if game.anti_cheat.detected:
            return EngineResult(
                success=False,
                dry_run=dry_run,
                error=(
                    f"Operação bloqueada pelo Escudo Anti-Cheat ({', '.join(game.anti_cheat.systems)}). "
                    "Nenhuma alteração foi feita."
                ),
            )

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
        needs_optiscaler = (
            selection.frame_gen_mode == "fsr31_optiscaler" or gpu.tier == GPUTier.AMD_INTEL_GENERIC
        )
        needs_nukem = selection.frame_gen_mode == "fsr3_nukem" and not needs_optiscaler

        if selection.frame_gen_mode == "fsr3_nukem" and not game_has_dlssg:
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
                selection, gpu, template=template, game_has_native_dlssg=game_has_dlssg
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

        drs_settings = drs_settings_for_selection(selection, gpu) if self.is_windows else {}

        # Revert a previous application first so switching modes never leaves stale files
        if self.backup.has_backup(game.game_id):
            if dry_run:
                actions.append(f"{prefix}A configuração aplicada anteriormente seria revertida antes.")
            else:
                previous = self.restore_game(
                    game, dry_run=False, keep_drs_ids=set(drs_settings)
                )
                if not previous.success:
                    return EngineResult(
                        success=False,
                        dry_run=dry_run,
                        error=f"Não foi possível reverter a configuração anterior: {previous.error}",
                    )
                actions.extend(previous.actions)

        deploy_dir = game.executable.parent if game.executable else game.install_dir
        if not deploy_dir.is_relative_to(game.install_dir):
            deploy_dir = game.install_dir

        dest_names = [f.dest_rel for f in mod_files] + list(generated_files)
        target_rel_paths: list[str] = []
        added_rel_paths: list[str] = []
        for name in dest_names:
            dest = deploy_dir / name
            rel = dest.relative_to(game.install_dir).as_posix()
            (target_rel_paths if dest.exists() else added_rel_paths).append(rel)

        exe_name = game.executable.name if game.executable else f"{game.name}.exe"
        metadata: dict[str, Any] = {"selection": selection.to_dict()}
        if drs_settings:
            metadata["drs_profile"] = {
                "game_name": game.name,
                "exe_name": exe_name,
                "settings": [f"0x{sid:08X}" for sid in drs_settings],
            }

        if dest_names or drs_settings:
            if not dry_run:
                self.backup.create_snapshot(
                    game_id=game.game_id,
                    game_name=game.name,
                    game_dir=game.install_dir,
                    target_rel_paths=target_rel_paths,
                    added_rel_paths=added_rel_paths,
                    extra_metadata=metadata,
                )
            actions.append(
                f"{prefix}Snapshot SHA-256 preparado ({len(target_rel_paths)} originais, {len(added_rel_paths)} novos)."
            )

        for mod in mod_files:
            dest_path = deploy_dir / mod.dest_rel
            if not dry_run:
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mod.source, dest_path)
            actions.append(f"{prefix}Copiado: {mod.source.name} -> {dest_path}")

        for fname, content in generated_files.items():
            dest_path = deploy_dir / fname
            if not dry_run:
                dest_path.write_text(content, encoding="utf-8")
            actions.append(f"{prefix}Gerado arquivo de configuração: {dest_path}")

        proton_cmd = ""
        if self.is_windows:
            sys_status = detect_system_graphics_status(platform_override="win32", gpu=gpu)
            if sys_status.hags_enabled is False and selection.frame_gen_mode != "none":
                warnings.append(
                    "HAGS (Agendamento de GPU Acelerado por Hardware) está desativado no Windows. "
                    "Ative-o em Configurações > Sistema > Tela > Elementos Gráficos para usar Frame Generation."
                )
            if drs_settings:
                self._apply_drs_profile(game, exe_name, drs_settings, dry_run, actions, warnings)
        else:
            proton_cmd = generate_proton_launch_command(
                selection, gpu, optiscaler_proxy=self.optiscaler_proxy, nukem_proxy=nukem_proxy
            )
            actions.append(f"{prefix}Comando Proton/DXVK-NVAPI gerado: {proton_cmd}")

        if not dry_run:
            self.config.set_applied_profile(game.game_id, selection.to_dict())
            game.applied_profile = selection.to_dict()

        return EngineResult(
            success=True,
            dry_run=dry_run,
            actions=actions,
            warnings=warnings,
            proton_launch_command=proton_cmd,
        )

    def restore_game(
        self,
        game: GameEntry,
        dry_run: bool = False,
        keep_drs_ids: set[int] | None = None,
    ) -> EngineResult:
        """Restore backed-up original DLLs, clean injected files and revert the driver profile.

        `keep_drs_ids` skips resetting driver settings that are about to be re-applied.
        """
        manifest = self.backup.get_manifest(game.game_id)
        res = self.backup.restore_original(game.game_id, dry_run=dry_run)
        if not res.success:
            return EngineResult(success=False, dry_run=dry_run, error=res.message)

        actions = [res.message]
        warnings: list[str] = []
        drs_info = manifest.extra_metadata.get("drs_profile") if manifest else None
        if self.is_windows and isinstance(drs_info, dict):
            keep = keep_drs_ids or set()
            reset = {
                int(sid, 16): 0
                for sid in drs_info.get("settings", [])
                if int(sid, 16) not in keep
            }
            if reset:
                self._apply_drs_profile(
                    game,
                    str(drs_info.get("exe_name") or f"{game.name}.exe"),
                    reset,
                    dry_run,
                    actions,
                    warnings,
                    reverting=True,
                )

        if not dry_run:
            self.config.set_applied_profile(game.game_id, None)
            game.applied_profile = None

        return EngineResult(success=True, dry_run=dry_run, actions=actions, warnings=warnings)

    def _apply_drs_profile(
        self,
        game: GameEntry,
        exe_name: str,
        settings: dict[int, int],
        dry_run: bool,
        actions: list[str],
        warnings: list[str],
        reverting: bool = False,
    ) -> None:
        prefix = "[DRY-RUN] " if dry_run else ""
        suffix = "_restore" if reverting else ""
        nip_path = self.paths.config_dir / "profiles" / f"{game.game_id}{suffix}.nip"
        if not dry_run:
            nip_path.parent.mkdir(parents=True, exist_ok=True)
            nip_path.write_text(
                generate_nvidia_nip_xml(game.name, exe_name, settings), encoding="utf-16"
            )
        verb = "de reversão" if reverting else "NVIDIA DRS"
        actions.append(f"{prefix}Perfil {verb} gerado em {nip_path}")

        inspector = self._find_profile_inspector()
        if inspector is None:
            warnings.append(
                f"{PROFILE_INSPECTOR_EXE} não encontrado em mods_repo: o perfil NÃO foi aplicado ao driver. "
                f"Coloque o NVIDIA Profile Inspector em '{self.paths.mods_repo_dir / PROFILE_INSPECTOR_SUBDIR}' "
                f"ou importe manualmente '{nip_path.name}'."
            )
            return
        if dry_run:
            actions.append(f"{prefix}Perfil seria importado no driver via {inspector.name} -silentImport")
            return
        ok, detail = self.nip_importer(inspector, nip_path)
        if ok:
            actions.append(f"Driver NVIDIA: {detail} ({inspector.name}).")
        else:
            warnings.append(f"Driver NVIDIA: {detail}. Importe '{nip_path}' manualmente.")

    def _find_profile_inspector(self) -> Path | None:
        for base in self._mod_search_dirs():
            for candidate in (
                base / PROFILE_INSPECTOR_EXE,
                base / PROFILE_INSPECTOR_SUBDIR / PROFILE_INSPECTOR_EXE,
            ):
                if candidate.is_file():
                    return candidate
        return None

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
            for folder in (base / NUKEM_SUBDIR, base):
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
            return path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else None
        except OSError:
            return None
