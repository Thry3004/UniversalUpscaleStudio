"""Override execution engine for Windows (DRS/NVAPI + DLLs) and Linux (Proton/OptiScaler)."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from core.backup import BackupManager
from core.gpu_detector import GPUInfo, GPUTier, detect_system_graphics_status
from core.paths import AppPaths, get_bundled_mods_repo_dir
from core.presets_catalog import get_preset
from core.scanner import GameEntry, UserConfigManager

# NVIDIA DRS Setting IDs used by NVAPI & DXVK-NVAPI
DRS_NGX_DLSS_SR_OVERRIDE = "0x10E41E01"
DRS_NGX_DLSS_RR_OVERRIDE = "0x10E41E02"
DRS_NGX_DLSS_FG_OVERRIDE = "0x10E41E03"
DRS_NGX_DLSS_SR_PRESET = "0x10E41DF8"
DRS_NGX_DLSS_RR_PRESET = "0x10E41DF9"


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


def generate_optiscaler_ini(selection: OverrideSelection, gpu: GPUInfo) -> str:
    """Generate an `OptiScaler.ini` configuration reflecting the chosen presets."""
    sr_preset = get_preset("dlss_sr", selection.dlss_sr_preset)
    rr_preset = get_preset("ray_recon", selection.ray_recon_preset)

    if gpu.tier == GPUTier.AMD_INTEL_GENERIC:
        dx12_upscaler = "fsr31" if selection.frame_gen_mode == "fsr31_optiscaler" else "xess"
        fg_type = "fsr31" if selection.frame_gen_mode == "fsr31_optiscaler" else "nofg"
    else:
        dx12_upscaler = "dlss"
        if selection.frame_gen_mode == "fsr31_optiscaler":
            fg_type = "fsr31"
        elif selection.frame_gen_mode == "fsr3_nukem":
            fg_type = "nukem"
        else:
            fg_type = "nofg"

    sr_val = sr_preset.optiscaler_value or "auto"
    rr_val = rr_preset.optiscaler_value or "auto"

    return (
        "[Upscalers]\n"
        f"Dx12Upscaler={dx12_upscaler}\n"
        f"Dx11Upscaler={dx12_upscaler}\n"
        f"VulkanUpscaler={dx12_upscaler}\n\n"
        "[DLSS]\n"
        f"Enabled={'false' if gpu.tier == GPUTier.AMD_INTEL_GENERIC else 'true'}\n"
        f"RenderPresetOverride={'false' if sr_val == 'auto' else 'true'}\n"
        f"RenderPreset={sr_val}\n"
        f"RayReconstructionPreset={rr_val}\n\n"
        "[FrameGen]\n"
        f"FGType={fg_type}\n"
        f"AllowAsyncCompute=true\n"
    )


def generate_nvngx_ini(selection: OverrideSelection) -> str:
    """Generate `nvngx.ini` for Nukem9 `dlssg-to-fsr3` / DLSS preset overrides."""
    sr_preset = get_preset("dlss_sr", selection.dlss_sr_preset)
    rr_preset = get_preset("ray_recon", selection.ray_recon_preset)
    return (
        "[UniversalUpscaleStudio]\n"
        f"DLSSSuperResolutionPreset={sr_preset.drs_name or 'Default'}\n"
        f"DLSSRayReconstructionPreset={rr_preset.drs_name or 'Default'}\n"
        f"FrameGenerationMode={selection.frame_gen_mode}\n"
    )


def generate_proton_env_vars(selection: OverrideSelection, gpu: GPUInfo) -> dict[str, str]:
    """Build Proton/CachyOS environment variables including DXVK_NVAPI_DRS_SETTINGS."""
    sr_preset = get_preset("dlss_sr", selection.dlss_sr_preset)
    rr_preset = get_preset("ray_recon", selection.ray_recon_preset)

    drs_pairs: list[str] = []
    if gpu.tier != GPUTier.AMD_INTEL_GENERIC:
        if sr_preset.drs_value:
            drs_pairs.append(f"{DRS_NGX_DLSS_SR_OVERRIDE}=0x00000001")
            drs_pairs.append(f"{DRS_NGX_DLSS_SR_PRESET}={sr_preset.drs_value}")
        if rr_preset.drs_value:
            drs_pairs.append(f"{DRS_NGX_DLSS_RR_OVERRIDE}=0x00000001")
            drs_pairs.append(f"{DRS_NGX_DLSS_RR_PRESET}={rr_preset.drs_value}")
        if selection.frame_gen_mode == "native_dlss_fg" and gpu.supports_native_fg:
            drs_pairs.append(f"{DRS_NGX_DLSS_FG_OVERRIDE}=0x00000001")

    dll_overrides: list[str] = []
    if selection.frame_gen_mode == "fsr31_optiscaler" or gpu.tier == GPUTier.AMD_INTEL_GENERIC:
        dll_overrides.extend(["dxgi=n,b", "nvngx=n,b"])
    elif selection.frame_gen_mode == "fsr3_nukem":
        dll_overrides.extend(["dlssg_to_fsr3_amd_is_better=n,b", "nvngx=n,b", "version=n,b"])

    env: dict[str, str] = {}
    if gpu.tier != GPUTier.AMD_INTEL_GENERIC:
        env["PROTON_ENABLE_NVAPI"] = "1"
        env["PROTON_ENABLE_NGX_UPDATER"] = "1"
    if drs_pairs:
        env["DXVK_NVAPI_DRS_SETTINGS"] = ",".join(drs_pairs)
    if dll_overrides:
        env["WINEDLLOVERRIDES"] = ";".join(dll_overrides)
    return env


def generate_proton_launch_command(selection: OverrideSelection, gpu: GPUInfo) -> str:
    """Format the full Steam/Proton launch command string."""
    env = generate_proton_env_vars(selection, gpu)
    parts: list[str] = []
    for key, val in env.items():
        if key in ("DXVK_NVAPI_DRS_SETTINGS", "WINEDLLOVERRIDES"):
            parts.append(f'{key}="{val}"')
        else:
            parts.append(f"{key}={val}")
    parts.append("%command%")
    return " ".join(parts)


def generate_nvidia_nip_xml(game_name: str, exe_name: str, selection: OverrideSelection) -> str:
    """Generate an NVIDIA Profile Inspector (`.nip`) XML snippet for Windows DRS fallback."""
    sr_preset = get_preset("dlss_sr", selection.dlss_sr_preset)
    rr_preset = get_preset("ray_recon", selection.ray_recon_preset)
    settings_xml: list[str] = []

    if sr_preset.drs_value:
        settings_xml.append(
            f"      <ProfileSetting><SettingID>{int(DRS_NGX_DLSS_SR_OVERRIDE, 16)}</SettingID>"
            "<SettingValue>1</SettingValue><ValueType>Dword</ValueType></ProfileSetting>"
        )
        settings_xml.append(
            f"      <ProfileSetting><SettingID>{int(DRS_NGX_DLSS_SR_PRESET, 16)}</SettingID>"
            f"<SettingValue>{int(sr_preset.drs_value, 16)}</SettingValue><ValueType>Dword</ValueType></ProfileSetting>"
        )
    if rr_preset.drs_value:
        settings_xml.append(
            f"      <ProfileSetting><SettingID>{int(DRS_NGX_DLSS_RR_OVERRIDE, 16)}</SettingID>"
            "<SettingValue>1</SettingValue><ValueType>Dword</ValueType></ProfileSetting>"
        )
        settings_xml.append(
            f"      <ProfileSetting><SettingID>{int(DRS_NGX_DLSS_RR_PRESET, 16)}</SettingID>"
            f"<SettingValue>{int(rr_preset.drs_value, 16)}</SettingValue><ValueType>Dword</ValueType></ProfileSetting>"
        )

    joined = "\n".join(settings_xml)
    return (
        '<?xml version="1.0" encoding="utf-16"?>\n'
        "<ArrayOfProfile>\n"
        "  <Profile>\n"
        f"    <ProfileName>{escape(game_name)}</ProfileName>\n"
        "    <Executeables>\n"
        f"      <string>{escape(exe_name)}</string>\n"
        "    </Executeables>\n"
        "    <Settings>\n"
        f"{joined}\n"
        "    </Settings>\n"
        "  </Profile>\n"
        "</ArrayOfProfile>\n"
    )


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


def apply_to_lutris_config(
    lutris_yaml_path: Path,
    env_vars: dict[str, str],
    dry_run: bool = False,
) -> Path | None:
    """Inject environment variables into a Lutris game YAML config without external YAML deps."""
    if not lutris_yaml_path.exists():
        return None

    lines = lutris_yaml_path.read_text(encoding="utf-8").splitlines()
    out_lines: list[str] = []
    in_system = False
    in_env = False
    inserted = False

    for line in lines:
        stripped = line.strip()
        if not line.startswith(" ") and stripped.endswith(":"):
            if in_env and not inserted:
                for k, v in env_vars.items():
                    out_lines.append(f"    {k}: '{v}'")
                inserted = True
            in_system = stripped == "system:"
            in_env = False
        elif in_system and line.startswith("  ") and not line.startswith("    "):
            if in_env and not inserted:
                for k, v in env_vars.items():
                    out_lines.append(f"    {k}: '{v}'")
                inserted = True
            in_env = stripped == "env:"
        elif in_env and line.startswith("    "):
            key_part = stripped.split(":", 1)[0].strip()
            if key_part in env_vars:
                continue
        out_lines.append(line)

    if not inserted:
        if not any(ln.strip() == "system:" for ln in out_lines):
            out_lines.append("system:")
        if not any(ln.strip() == "env:" for ln in out_lines):
            out_lines.append("  env:")
        for k, v in env_vars.items():
            out_lines.append(f"    {k}: '{v}'")

    if not dry_run:
        lutris_yaml_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return lutris_yaml_path


class OverrideEngine:
    """Executes safe, transactional upscaling and frame generation overrides."""

    def __init__(
        self,
        paths: AppPaths,
        backup_manager: BackupManager,
        config_manager: UserConfigManager,
        platform_override: str | None = None,
    ) -> None:
        self.paths = paths
        self.backup = backup_manager
        self.config = config_manager
        self.platform = (platform_override or sys.platform).lower()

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

        # Hardware compatibility guards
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

        needs_optiscaler = (
            selection.frame_gen_mode == "fsr31_optiscaler"
            or gpu.tier == GPUTier.AMD_INTEL_GENERIC
        )
        needs_nukem = selection.frame_gen_mode == "fsr3_nukem"

        # Determine files to deploy and backup
        mods_to_copy: list[tuple[Path, str]] = []
        generated_files: dict[str, str] = {}

        if needs_optiscaler:
            generated_files["OptiScaler.ini"] = generate_optiscaler_ini(selection, gpu)
            mods_to_copy.extend(self._resolve_mods_from_repo(["OptiScaler.dll", "dxgi.dll", "winmm.dll"]))
        elif needs_nukem:
            generated_files["nvngx.ini"] = generate_nvngx_ini(selection)
            mods_to_copy.extend(
                self._resolve_mods_from_repo(["dlssg_to_fsr3_amd_is_better.dll", "nvngx.dll", "version.dll"])
            )

        if (needs_optiscaler or needs_nukem) and not mods_to_copy:
            warnings.append(
                f"Nenhuma DLL de mod encontrada em '{self.paths.mods_repo_dir}'. "
                "Apenas os arquivos de configuração (.ini) serão gerados."
            )

        deploy_dir = game.executable.parent if game.executable else game.install_dir
        target_rel_paths: list[str] = []
        added_rel_paths: list[str] = []

        for _, dest_name in mods_to_copy:
            rel = (deploy_dir / dest_name).relative_to(game.install_dir).as_posix()
            if (deploy_dir / dest_name).exists():
                target_rel_paths.append(rel)
            else:
                added_rel_paths.append(rel)

        for fname in generated_files:
            rel = (deploy_dir / fname).relative_to(game.install_dir).as_posix()
            if (deploy_dir / fname).exists():
                target_rel_paths.append(rel)
            else:
                added_rel_paths.append(rel)

        # Create backup snapshot if files will be written
        if target_rel_paths or added_rel_paths:
            if not dry_run:
                self.backup.create_snapshot(
                    game_id=game.game_id,
                    game_name=game.name,
                    game_dir=game.install_dir,
                    target_rel_paths=target_rel_paths,
                    added_rel_paths=added_rel_paths,
                    extra_metadata={"selection": selection.to_dict()},
                )
            actions.append(
                f"{prefix}Snapshot SHA-256 preparado ({len(target_rel_paths)} originais, {len(added_rel_paths)} novos)."
            )

        # Deploy DLLs and INI files
        for src_path, dest_name in mods_to_copy:
            dest_path = deploy_dir / dest_name
            if not dry_run:
                shutil.copy2(src_path, dest_path)
            actions.append(f"{prefix}Copiado binário: {dest_name} -> {deploy_dir}")

        for fname, content in generated_files.items():
            dest_path = deploy_dir / fname
            if not dry_run:
                dest_path.write_text(content, encoding="utf-8")
            actions.append(f"{prefix}Gerado arquivo de configuração: {dest_path}")

        proton_cmd = ""
        if self.platform.startswith("win"):
            sys_status = detect_system_graphics_status(platform_override="win32", gpu=gpu)
            if sys_status.hags_enabled is False and selection.frame_gen_mode != "none":
                warnings.append(
                    "HAGS (Agendamento de GPU Acelerado por Hardware) está desativado no Windows. "
                    "Ative-o em Configurações > Sistema > Tela > Elementos Gráficos para usar Frame Generation."
                )

            if not needs_optiscaler and not needs_nukem and gpu.tier != GPUTier.AMD_INTEL_GENERIC:
                exe_name = game.executable.name if game.executable else f"{game.name}.exe"
                nip_xml = generate_nvidia_nip_xml(game.name, exe_name, selection)
                nip_path = self.paths.config_dir / "profiles" / f"{game.game_id}.nip"
                if not dry_run:
                    nip_path.parent.mkdir(parents=True, exist_ok=True)
                    nip_path.write_text(nip_xml, encoding="utf-16")
                actions.append(
                    f"{prefix}Perfil NVIDIA DRS/NVAPI gerado ({sr_preset.nome} | RR: {rr_preset.nome}) em {nip_path}"
                )
        else:
            proton_cmd = generate_proton_launch_command(selection, gpu)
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

    def restore_game(self, game: GameEntry, dry_run: bool = False) -> EngineResult:
        """Restore backed-up original DLLs and clean up injected files."""
        res = self.backup.restore_original(game.game_id, dry_run=dry_run)
        if not res.success:
            return EngineResult(success=False, dry_run=dry_run, error=res.message)

        if not dry_run:
            self.config.set_applied_profile(game.game_id, None)
            game.applied_profile = None

        return EngineResult(
            success=True,
            dry_run=dry_run,
            actions=[res.message],
        )

    def _resolve_mods_from_repo(self, candidate_names: list[str]) -> list[tuple[Path, str]]:
        """Look up mod binaries in user `mods_repo` first, then bundled `mods_repo`."""
        found: list[tuple[Path, str]] = []
        search_dirs = [self.paths.mods_repo_dir, get_bundled_mods_repo_dir()]
        seen: set[str] = set()
        for name in candidate_names:
            for base in search_dirs:
                candidate = base / name
                if candidate.exists() and candidate.is_file() and name not in seen:
                    found.append((candidate, name))
                    seen.add(name)
                    break
        return found
