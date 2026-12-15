"""Cross-platform writable directory resolution for Universal Upscale & FrameGen Studio."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "UniversalUpscaleStudio"


@dataclass(frozen=True, slots=True)
class AppPaths:
    """Resolved writable directories for application config, backups, mods, and logs."""

    config_dir: Path
    data_dir: Path
    backups_dir: Path
    mods_repo_dir: Path
    logs_dir: Path
    config_file: Path


def get_app_paths(
    platform_override: str | None = None,
    env_override: Mapping[str, str] | None = None,
) -> AppPaths:
    """Return OS-appropriate writable paths outside the installation directory.

    Windows: %LocalAppData%\\UniversalUpscaleStudio\\
    Linux (XDG): ~/.config/UniversalUpscaleStudio/ and ~/.local/share/UniversalUpscaleStudio/
    """
    plat = (platform_override or sys.platform).lower()
    env = env_override if env_override is not None else os.environ

    if plat.startswith("win"):
        local_app_data = env.get("LOCALAPPDATA")
        if local_app_data:
            base_dir = Path(local_app_data) / APP_NAME
        else:
            base_dir = Path.home() / "AppData" / "Local" / APP_NAME
        config_dir = base_dir / "config"
        data_dir = base_dir
    else:
        xdg_config = env.get("XDG_CONFIG_HOME")
        xdg_data = env.get("XDG_DATA_HOME")
        config_root = Path(xdg_config) if xdg_config else Path.home() / ".config"
        data_root = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
        config_dir = config_root / APP_NAME
        data_dir = data_root / APP_NAME

    return AppPaths(
        config_dir=config_dir,
        data_dir=data_dir,
        backups_dir=data_dir / "backups",
        mods_repo_dir=data_dir / "mods_repo",
        logs_dir=data_dir / "logs",
        config_file=config_dir / "config.json",
    )


def ensure_directories(paths: AppPaths) -> AppPaths:
    """Create all writable application directories if they do not exist."""
    for directory in (
        paths.config_dir,
        paths.data_dir,
        paths.backups_dir,
        paths.mods_repo_dir,
        paths.logs_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    return paths


def get_bundled_mods_repo_dir() -> Path:
    """Return the bundled mods_repo directory inside the workspace/package root."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "mods_repo"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent / "mods_repo"
