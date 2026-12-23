"""Import a downloaded mod release (zip / 7z / rar / jar) into mods_repo.

The archive is extracted into a staging folder inside mods_repo, recognized by its
content and only then moved to the folder the engines read:
  - OptiScaler release (has OptiScaler.dll)          -> mods_repo/OptiScaler
  - dlssg-to-fsr3 release (has dlssg_to_fsr3_*.dll)  -> mods_repo/dlssg-to-fsr3
  - Minecraft mod jar or shader pack zip             -> mods_repo/minecraft (copied as is)
A previous release folder is kept, renamed with a timestamp, never deleted.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from core.override_engine import (
    NUKEM_DLL,
    NUKEM_SUBDIR,
    OPTISCALER_DLL,
    OPTISCALER_SUBDIR,
    SM86_INI,
    SM86_PAYLOAD_DIR,
    SM86_PROXY,
    SM86_SUBDIR,
    EngineResult,
)

MINECRAFT_SUBDIR = "minecraft"
ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar", ".jar")
_MAX_DEPTH = 4


def find_7zip(platform: str | None = None) -> Path | None:
    """Locate a 7-Zip command line already on this computer."""
    plat = (platform or sys.platform).lower()
    names = ("7z", "7za", "7zz")
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)
    if plat.startswith("win"):
        program_files = [os.environ.get("ProgramFiles", r"C:\Program Files"),
                         os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
        for base in program_files:
            for relative in (r"7-Zip\7z.exe", r"NVIDIA Corporation\NVIDIA App\7z.exe"):
                candidate = Path(base) / relative
                if candidate.is_file():
                    return candidate
    return None


def _safe_zip_extract(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = PurePosixPath(info.filename.replace("\\", "/")).parts
            if not parts or info.filename.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                raise ValueError(f"Caminho inseguro dentro do arquivo: {info.filename}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"O arquivo contém um link simbólico: {info.filename}")
        zf.extractall(destination)


def _extract(archive: Path, destination: Path, seven_zip: Path | None) -> None:
    if archive.suffix.casefold() == ".zip":
        _safe_zip_extract(archive, destination)
        return
    if seven_zip is None:
        raise ValueError(
            f"Para abrir {archive.suffix} é preciso o 7-Zip (7-zip.org). Ou extraia o arquivo e importe "
            "a pasta, ou recompacte em .zip."
        )
    proc = subprocess.run(
        [str(seven_zip), "x", "-y", f"-o{destination}", str(archive)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise ValueError(f"O 7-Zip não conseguiu extrair o arquivo: {(proc.stderr or proc.stdout).strip()[-300:]}")


def _find(root: Path, name: str) -> list[Path]:
    found = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"O arquivo extraído contém um link: {path.name}")
        if path.is_file() and path.name.casefold() == name.casefold():
            if len(path.relative_to(root).parts) <= _MAX_DEPTH:
                found.append(path)
    return found


def _release_root(staging: Path) -> tuple[str, Path] | None:
    # dlssg_for_sm86 first: its dlssg_sm86\\ folder may also ship DLLs other releases look for
    for ini in sorted(_find(staging, SM86_INI), key=lambda p: len(p.parts)):
        root = ini.parent
        if (root / SM86_PAYLOAD_DIR).is_dir() and (root / SM86_PROXY).is_file():
            return SM86_SUBDIR, root
    opti = _find(staging, OPTISCALER_DLL)
    if opti:
        return OPTISCALER_SUBDIR, min(opti, key=lambda p: len(p.parts)).parent
    nukem = _find(staging, NUKEM_DLL)
    if nukem:
        parents = [p.parent for p in nukem]
        # Universal edition: dll_version/, dll_winhttp/ ... each with a copy of the DLL
        root = parents[0] if len(set(parents)) == 1 else Path(os.path.commonpath(parents))
        if root.name.casefold().startswith("dll_"):
            root = root.parent
        return NUKEM_SUBDIR, root
    return None


def _is_shaderpack_zip(archive: Path) -> bool:
    try:
        with zipfile.ZipFile(archive) as zf:
            return any(n.startswith("shaders/") or "/shaders/" in n for n in zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _keep_previous(target: Path) -> Path | None:
    if not target.exists():
        return None
    kept = target.with_name(f"{target.name}.anterior-{datetime.now():%Y%m%d-%H%M%S}")
    os.replace(target, kept)
    return kept


def import_release(archive: Path, mods_repo: Path, seven_zip: Path | None = None) -> EngineResult:
    """Extract and install a downloaded mod release; returns what was done."""
    try:
        return _import(archive, mods_repo, seven_zip if seven_zip is not None else find_7zip())
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        return EngineResult(False, False, error=f"Importação falhou: {exc}")


def _import(archive: Path, mods_repo: Path, seven_zip: Path | None) -> EngineResult:
    if not archive.is_file() or archive.suffix.casefold() not in ARCHIVE_SUFFIXES:
        raise ValueError(f"Escolha um arquivo {', '.join(ARCHIVE_SUFFIXES)}.")
    mods_repo.mkdir(parents=True, exist_ok=True)

    if archive.suffix.casefold() == ".jar" or (archive.suffix.casefold() == ".zip" and _is_shaderpack_zip(archive)):
        target = mods_repo / MINECRAFT_SUBDIR / archive.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive, target)
        return EngineResult(True, False, [f"Arquivo do Minecraft copiado para {target}."])

    staging = mods_repo / f".importando-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        _extract(archive, staging, seven_zip)
        found = _release_root(staging)
        if found is None:
            raise ValueError(
                f"{archive.name} não parece uma release do OptiScaler ({OPTISCALER_DLL}), do "
                f"dlssg-to-fsr3 ({NUKEM_DLL}) nem do dlssg_for_sm86 ({SM86_INI} + {SM86_PAYLOAD_DIR})."
            )
        subdir, root = found
        target = mods_repo / subdir
        kept = _keep_previous(target)
        os.replace(root, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    actions = [f"{subdir} importado para {target}."]
    if kept is not None:
        actions.append(f"A versão anterior foi guardada em {kept}.")
    return EngineResult(True, False, actions)
