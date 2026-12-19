"""Install and remove the tested Minecraft upscaling set, with dry-run and verified backup.

The engine only adds files to `mods/` and `shaderpacks/` of an instance. It never writes
the Super Resolution `config.toml` (the mod changes it while playing) and never touches
launcher settings.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from core.backup import BackupManager, atomic_write, compute_sha256, local_file, remove_file
from core.gpu_detector import GPUInfo
from core.minecraft_catalog import (
    INCOMPATIBLE_MODS,
    MIN_LINUX_GLIBC,
    STATUS_BLOCKED,
    STATUS_TESTING,
    SUPER_RESOLUTION_MOD_ID,
    WISTERIA_MOD_ID,
    CatalogFile,
    MinecraftProfile,
    TestedCombo,
    find_combo,
    select_profile,
)
from core.minecraft_scanner import MinecraftInstance, glibc_version
from core.override_engine import EngineResult
from core.paths import AppPaths, get_bundled_mods_repo_dir
from core.scanner import UserConfigManager

MINECRAFT_REPO_SUBDIR = "minecraft"

STATE_INSTALLED = "installed"
STATE_INSTALLED_MODIFIED = "installed_modified"
STATE_AVAILABLE = "available"
STATE_MISSING = "missing"
STATE_CONFLICT = "conflict"

_STATE_LABELS = {
    STATE_INSTALLED: "Instalado",
    STATE_INSTALLED_MODIFIED: "Instalado (modificado)",
    STATE_AVAILABLE: "Pronto para instalar",
    STATE_MISSING: "Falta baixar",
    STATE_CONFLICT: "Conflito",
}

ProcessLister = Callable[[], "list[str] | None"]


@dataclass(slots=True)
class FileStatus:
    """State of one catalog file for an instance."""

    item: CatalogFile
    state: str
    source: Path | None = None
    detail: str = ""

    @property
    def label(self) -> str:
        return _STATE_LABELS.get(self.state, self.state)


@dataclass(slots=True)
class MinecraftCheck:
    """Compatibility report for one instance and the profile of this computer."""

    instance: MinecraftInstance
    profile: MinecraftProfile
    combo: TestedCombo | None
    files: list[FileStatus] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    @property
    def pending(self) -> list[FileStatus]:
        return [f for f in self.files if f.state != STATE_INSTALLED and f.state != STATE_INSTALLED_MODIFIED]

    @property
    def installed(self) -> bool:
        return bool(self.files) and not self.pending

    @property
    def can_apply(self) -> bool:
        return not self.blockers and bool(self.pending)

    @property
    def summary(self) -> str:
        if self.combo is None:
            return "Versão não testada"
        if self.installed:
            return "Instalado, com problemas" if self.blockers else "Instalado"
        missing = {f.detail for f in self.files if f.state == STATE_MISSING}
        if missing and set(self.blockers) <= missing:
            return "Falta baixar"
        if self.blockers:
            return "Bloqueado"
        return "Pronto para instalar"


def _mentions_path(command_line: str, path: PurePath, windows: bool) -> bool:
    """Tell whether a process command line refers to `path` (or something inside it)."""
    needle = str(path).rstrip("\\/")
    hay = command_line
    if windows:
        needle = needle.replace("/", "\\").casefold()
        hay = hay.replace("/", "\\").casefold()
    start = 0
    while (index := hay.find(needle, start)) != -1:
        rest = hay[index + len(needle):]
        if (
            not rest
            or rest[0] in "\\/\"'\0"
            # end of an unquoted argument: " --next" or " -Dx" (not " - " inside a name)
            or (rest[0] == " " and len(rest) > 2 and rest[1] == "-" and rest[2] != " ")
        ):
            return True
        start = index + 1
    return False


def list_java_processes(platform: str | None = None) -> list[str] | None:
    """Return the command lines of running Java processes, or None if they cannot be read."""
    plat = (platform or sys.platform).lower()
    if plat.startswith("win"):
        script = (
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            "Get-CimInstance Win32_Process -Filter \"Name='java.exe' or Name='javaw.exe'\" | "
            "ForEach-Object { $_.CommandLine }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        return [line for line in proc.stdout.splitlines() if line.strip()]

    lines: list[str] = []
    proc_root = Path("/proc")
    try:
        pids = [p for p in proc_root.iterdir() if p.name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            argv = (pid / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if not argv or b"java" not in os.path.basename(argv[0]):
            continue
        parts = [os.fsdecode(arg) for arg in argv if arg]
        try:
            parts.append("cwd=" + os.readlink(pid / "cwd") + "/")
        except OSError:
            pass
        lines.append("\0".join(parts))
    return lines


def _files_in_use_windows(paths: list[Path]) -> bool:
    """On Windows, a running JVM keeps its mod jars open; an exclusive open then fails."""
    if not sys.platform.startswith("win"):
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    invalid = wintypes.HANDLE(-1).value
    generic_read, open_existing, sharing_violation = 0x80000000, 3, 32
    for path in paths:
        handle = create(str(path), generic_read, 0, None, open_existing, 0, None)
        if handle == invalid:
            if ctypes.get_last_error() == sharing_violation:
                return True
            continue
        kernel32.CloseHandle(handle)
    return False


class MinecraftEngine:
    """Checks, installs and removes the tested upscaling set in a Minecraft instance."""

    def __init__(
        self,
        paths: AppPaths,
        backup_manager: BackupManager,
        config_manager: UserConfigManager,
        gpu: GPUInfo,
        platform_override: str | None = None,
        process_lister: ProcessLister | None = None,
        glibc_getter: Callable[[], tuple[int, int] | None] = glibc_version,
        in_use_checker: Callable[[list[Path]], bool] = _files_in_use_windows,
    ) -> None:
        self.paths = paths
        self.backup = backup_manager
        self.config = config_manager
        self.gpu = gpu
        self.platform = (platform_override or sys.platform).lower()
        self.process_lister = process_lister or (lambda: list_java_processes(self.platform))
        self.glibc_getter = glibc_getter
        self.in_use_checker = in_use_checker
        self._hash_cache: dict[tuple[str, int, int], str] = {}

    @property
    def is_windows(self) -> bool:
        return self.platform.startswith("win")

    @property
    def repo_dir(self) -> Path:
        return self.paths.mods_repo_dir / MINECRAFT_REPO_SUBDIR

    def profile(self) -> MinecraftProfile:
        return select_profile(self.gpu, self.platform)

    def _sha256(self, path: Path) -> str:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if key not in self._hash_cache:
            self._hash_cache[key] = compute_sha256(path)
        return self._hash_cache[key]

    def _matches(self, path: Path, item: CatalogFile) -> bool:
        try:
            return path.is_file() and path.stat().st_size == item.size and self._sha256(path) == item.sha256
        except OSError:
            return False

    def _search_dirs(self) -> list[Path]:
        dirs = [self.repo_dir, self.paths.mods_repo_dir]
        bundled = get_bundled_mods_repo_dir()
        for extra in (bundled / MINECRAFT_REPO_SUBDIR, bundled):
            if extra not in dirs:
                dirs.append(extra)
        return dirs

    def locate(self, item: CatalogFile) -> tuple[Path | None, str]:
        """Find a downloaded copy of `item` whose SHA-256 matches the catalog."""
        wrong = None
        for directory in self._search_dirs():
            candidate = directory / item.file_name
            if candidate.is_file():
                if self._matches(candidate, item):
                    return candidate, ""
                wrong = candidate
        for directory in self._search_dirs():
            try:
                entries = [p for p in directory.iterdir() if p.is_file()]
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.stat().st_size == item.size and self._matches(entry, item):
                        return entry, ""
                except OSError:
                    continue
        if wrong is not None:
            return None, f"{wrong} não confere com o SHA-256 da versão oficial. Baixe de novo."
        return None, f"Baixe {item.file_name} de {item.page_url} e coloque em {self.repo_dir}."

    def _file_status(self, instance: MinecraftInstance, item: CatalogFile) -> FileStatus:
        dest = instance.game_dir / item.dest_rel
        if item.kind == "mod" and item.mod_id:
            copies = instance.find_mods(item.mod_id)
            if len(copies) > 1:
                names = ", ".join(mod.file_name for mod in copies)
                return FileStatus(
                    item, STATE_CONFLICT,
                    detail=f"Há {len(copies)} cópias de {copies[0].display_name} em mods/ ({names}). Deixe só uma.",
                )
            if copies:
                installed = copies[0]
                if installed.version != item.version:
                    return FileStatus(
                        item, STATE_CONFLICT, detail=(
                            f"Outra versão de {installed.display_name} já está instalada "
                            f"({installed.version or 'versão desconhecida'}, {installed.file_name}). "
                            "Remova-a antes de instalar a versão testada."
                        ),
                    )
                if self._matches(installed.path, item):
                    return FileStatus(item, STATE_INSTALLED, installed.path)
                return FileStatus(
                    item, STATE_INSTALLED_MODIFIED, installed.path,
                    f"{installed.file_name} tem a versão testada, mas o conteúdo difere do oficial "
                    "(versão modificada localmente). Será mantido como está.",
                )
            disabled = instance.find_mods(item.mod_id, disabled=True)
            if disabled:
                return FileStatus(
                    item, STATE_CONFLICT, detail=(
                        f"{disabled[0].display_name} está desativado no launcher ({disabled[0].file_name}). "
                        "Reative-o pelo launcher ou apague o arquivo."
                    ),
                )
        elif dest.is_file() and self._matches(dest, item):
            return FileStatus(item, STATE_INSTALLED, dest)
        try:
            local_file(instance.game_dir, item.dest_rel)
        except ValueError as exc:
            return FileStatus(item, STATE_CONFLICT, detail=f"Destino recusado: {exc}")
        if dest.exists():
            return FileStatus(
                item, STATE_CONFLICT, detail=f"Já existe um arquivo diferente em {dest}. Remova-o ou renomeie-o."
            )
        source, message = self.locate(item)
        if source is None:
            return FileStatus(item, STATE_MISSING, detail=message)
        return FileStatus(item, STATE_AVAILABLE, source)

    def check(self, instance: MinecraftInstance) -> MinecraftCheck:
        """Build the compatibility report without touching the instance."""
        try:
            return self._check(instance)
        except Exception as exc:  # noqa: BLE001 - a report must always come back to the UI
            report = MinecraftCheck(instance, self.profile(), None)
            report.blockers.append(f"Erro ao verificar a instância: {exc!r}")
            return report

    def _check(self, instance: MinecraftInstance) -> MinecraftCheck:
        profile = self.profile()
        combo = find_combo(instance.minecraft_version, instance.loader)
        report = MinecraftCheck(instance, profile, combo)

        if not (self.is_windows or self.platform.startswith("linux")):
            report.blockers.append("O Super Resolution só traz bibliotecas para Windows e Linux.")
        if combo is None:
            report.blockers.append(
                f"Combinação não testada: Minecraft {instance.minecraft_version or '?'} com "
                f"{instance.loader_label}. Testado: Minecraft 1.20.1 com Forge 47.4.0."
            )
            return report
        if instance.loader_version not in combo.loader_versions:
            report.blockers.append(
                f"{instance.loader_label} não foi testado. Versões testadas: "
                f"{', '.join(combo.loader_versions)}."
            )
        if profile.status == STATUS_BLOCKED:
            report.blockers.append(f"O perfil '{profile.name}' ainda não está disponível.")
        elif profile.status == STATUS_TESTING:
            report.warnings.append(f"Perfil ainda não testado neste tipo de computador: {profile.name}.")

        for mod_id, label in combo.required_mods.items():
            if instance.find_mod(mod_id) is None:
                report.blockers.append(f"Falta o mod obrigatório {label}.")
        for mod in instance.mods:
            hit = next((INCOMPATIBLE_MODS[i.casefold()] for i in mod.ids if i.casefold() in INCOMPATIBLE_MODS), None)
            if hit:
                report.blockers.append(f"Mod incompatível com o Super Resolution: {hit} ({mod.file_name}).")

        if self.platform.startswith("linux"):
            version = self.glibc_getter()
            needed = ".".join(map(str, MIN_LINUX_GLIBC))
            in_flatpak = "/.var/app/" in instance.instance_dir.as_posix()
            if in_flatpak:
                report.warnings.append(
                    f"A instância roda dentro do Flatpak: vale a glibc do runtime do Flatpak, que precisa "
                    f"ser {needed} ou mais nova."
                )
            elif version is None:
                report.warnings.append(f"Não foi possível ler a versão da glibc (o Super Resolution exige {needed}+).")
            elif version < MIN_LINUX_GLIBC:
                report.blockers.append(
                    f"glibc {version[0]}.{version[1]} é antiga: as bibliotecas do Super Resolution "
                    f"exigem {needed} ou mais nova (ex.: Ubuntu 24.04, Linux Mint 22)."
                )

        shader = combo.shaders.get(profile.shader_key)
        for item in (combo.super_resolution, shader):
            if item is None:
                continue
            status = self._file_status(instance, item)
            report.files.append(status)
            if status.state in (STATE_CONFLICT, STATE_MISSING):
                report.blockers.append(status.detail)
            elif status.state == STATE_INSTALLED_MODIFIED:
                report.warnings.append(status.detail)

        if instance.find_mod(WISTERIA_MOD_ID):
            report.info.append("Wisteria instalado: Frame Generation configurado fora deste aplicativo.")
        if instance.has_fg_unlock_agent:
            report.info.append("Desbloqueio de Frame Generation (fgunlock) ativo nos argumentos Java.")
        if instance.active_shader:
            pack = instance.find_shaderpack(instance.active_shader)
            state = "ligado" if instance.shaders_enabled else "desligado"
            if pack is not None and not pack.sr_adapted and instance.find_mod(SUPER_RESOLUTION_MOD_ID):
                report.warnings.append(
                    f"O shader selecionado ({instance.active_shader}) não é adaptado ao Super "
                    "Resolution: o upscaling roda em modo de compatibilidade, com borrão e ghosting."
                )
            report.info.append(f"Shader selecionado no Oculus/Iris: {instance.active_shader} ({state}).")
        return report

    def is_running(self, instance: MinecraftInstance) -> bool | None:
        """True if the instance appears to be open, None if that could not be verified."""
        lines = self.process_lister()
        if lines is not None and any(
            _mentions_path(line, instance.instance_dir, self.is_windows) for line in lines
        ):
            return True
        jars = [mod.path for mod in instance.mods[:3]]
        if jars and self.in_use_checker(jars):
            return True
        return None if lines is None else False

    def _guard_running(self, instance: MinecraftInstance, warnings: list[str]) -> str | None:
        running = self.is_running(instance)
        if running:
            return "Feche o Minecraft (e o launcher, se estiver verificando arquivos) antes de continuar."
        if running is None:
            warnings.append("Não foi possível confirmar que o Minecraft está fechado. Confira antes de jogar.")
        return None

    def apply(self, instance: MinecraftInstance, dry_run: bool = False) -> EngineResult:
        try:
            return self._apply(instance, dry_run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return EngineResult(False, dry_run, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - never let a bug escape into the Qt slot
            return EngineResult(False, dry_run, error=f"Erro inesperado: {exc!r}")

    def _apply(self, instance: MinecraftInstance, dry_run: bool) -> EngineResult:
        report = self.check(instance)
        warnings = list(report.warnings)
        if not report.blockers and report.pending:
            error = self._guard_running(instance, warnings)
            if error:
                report.blockers.append(error)
        if report.blockers:
            return EngineResult(False, dry_run, warnings=warnings, error="\n".join(report.blockers))
        prefix = "[DRY-RUN] " if dry_run else ""
        if not report.pending:
            return EngineResult(True, dry_run, [f"{prefix}O conjunto já está instalado em {instance.name}."], warnings)

        game_dir = instance.game_dir
        targets = [(status, local_file(game_dir, status.item.dest_rel)) for status in report.pending]
        actions = [
            f"{prefix}Copiar {status.item.display_name}: {status.source} -> {dest}" for status, dest in targets
        ]
        if dry_run:
            return EngineResult(True, True, actions, warnings)

        added = [dest.relative_to(game_dir).as_posix() for _, dest in targets]
        new_dirs = sorted(
            {d for _, dest in targets for d in dest.parents if d.is_relative_to(game_dir) and d != game_dir and not d.exists()},
            key=lambda d: len(d.parts), reverse=True,
        )
        previous_manifest = self.backup.get_manifest(instance.instance_id)
        previous_profile = self.config.get_applied_profile(instance.instance_id)
        metadata = {"minecraft_profile": report.profile.id, "minecraft_combo": report.combo.id if report.combo else ""}
        self.backup.create_snapshot(instance.instance_id, instance.name, game_dir, [], added, metadata)
        written: list[Path] = []
        try:
            for status, dest in targets:
                source, expected = status.source, status.item.sha256
                if source is None:
                    raise ValueError(f"Origem ausente para {status.item.display_name}.")

                def copy_verified(tmp: Path, src: Path = source, digest: str = expected) -> None:
                    shutil.copyfile(src, tmp)
                    if compute_sha256(tmp) != digest:
                        raise OSError(f"A cópia de {src.name} não confere com o SHA-256 esperado.")

                atomic_write(dest, copy_verified)
                written.append(dest)
            self.backup.record_deployed(instance.instance_id, game_dir, added)
            self.config.set_applied_profile(instance.instance_id, {"minecraft": report.profile.id})
            instance.applied_profile = {"minecraft": report.profile.id}
        except (OSError, ValueError) as exc:
            pending = self._rollback(instance, written, new_dirs, previous_manifest, previous_profile)
            if pending:
                return EngineResult(False, False, warnings=warnings, error=f"{exc}. Reversão incompleta: {pending}")
            return EngineResult(False, False, warnings=warnings, error=f"{exc}. A instância voltou ao estado anterior.")
        actions.append("Ative o shader no menu de shaders do Oculus/Iris e ajuste o Super Resolution (tecla F6).")
        return EngineResult(True, False, actions, warnings)

    def _rollback(self, instance, written, new_dirs, previous_manifest, previous_profile) -> str:
        """Undo only what this run did: its files, its new folders and its manifest changes."""
        errors = []
        for path in written:
            try:
                remove_file(path)
            except OSError as exc:
                errors.append(str(exc))
        for directory in new_dirs:
            try:
                if directory.is_dir() and not any(directory.iterdir()):
                    directory.rmdir()
            except OSError as exc:
                errors.append(str(exc))
        try:
            if previous_manifest is None:
                if self.backup.has_backup(instance.instance_id):
                    self.backup.discard(instance.instance_id)
            else:
                self.backup.write_manifest(instance.instance_id, previous_manifest)
            self.config.set_applied_profile(instance.instance_id, previous_profile)
            instance.applied_profile = previous_profile
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
        return " | ".join(errors)

    def restore(self, instance: MinecraftInstance, dry_run: bool = False) -> EngineResult:
        try:
            return self._restore(instance, dry_run)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return EngineResult(False, dry_run, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - never let a bug escape into the Qt slot
            return EngineResult(False, dry_run, error=f"Erro inesperado: {exc!r}")

    def _restore(self, instance: MinecraftInstance, dry_run: bool) -> EngineResult:
        if not self.backup.has_backup(instance.instance_id):
            return EngineResult(False, dry_run, error="Nada a restaurar: este aplicativo não instalou arquivos nesta instância.")
        warnings: list[str] = []
        error = self._guard_running(instance, warnings)
        if error:
            return EngineResult(False, dry_run, warnings=warnings, error=error)
        result = self.backup.restore_original(instance.instance_id, dry_run, expected_game_dir=instance.game_dir)
        if not result.success:
            return EngineResult(False, dry_run, warnings=warnings, error=result.message)
        warnings.extend(result.warnings)
        if not dry_run:
            self.config.set_applied_profile(instance.instance_id, None)
            instance.applied_profile = None
        warnings.append(
            "O config.toml do Super Resolution e o earlyWindowControl do fml.toml ficam como estão. "
            "Sem o mod instalado, eles não têm efeito."
        )
        return EngineResult(True, dry_run, [result.message], warnings)
