"""Anti-Cheat detection shield to prevent unsafe DLL/driver modifications."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

_REPARSE_REDIRECT_TAGS = (0xA0000003, 0xA000000C)  # IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK


def is_redirect(path: Path) -> bool:
    """True for symlinks and Windows junctions, which can point outside the game folder."""
    try:
        info = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    return getattr(info, "st_reparse_tag", 0) in _REPARSE_REDIRECT_TAGS

# Each system lists exact file/folder names and, for tokens distinctive enough not to
# appear in game assets, name prefixes. Plain substrings are never used: words such as
# "vanguard" or "ricochet" show up in texture and bundle names.
ANTI_CHEAT_SIGNATURES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "EasyAntiCheat": (
        ("eac_launcher.exe", "start_protected_game.exe"),
        ("easyanticheat",),
    ),
    "BattlEye": (
        ("bedaisy.sys",),
        ("battleye", "beservice", "beclient"),
    ),
    "Vanguard": (
        # Vanguard installs system-wide; the Riot game executables mark protected titles
        ("vanguard", "riot vanguard", "vgk.sys", "vgc.exe", "vgtray.exe", "valorant.exe",
         "valorant-win64-shipping.exe"),
        (),
    ),
    "FACEIT": (
        ("faceit", "faceit.sys", "faceitclient.exe"),
        (),
    ),
    "RICOCHET": (
        ("ricochet", "randgrid.sys", "cod.exe.ricochet"),
        (),
    ),
    "XIGNCODE3": (
        ("x3.xem",),
        ("xigncode",),
    ),
    "Anti-Cheat Expert (ACE)": (
        ("ace-base64.sys", "ace-service64.exe", "ace-setup64.exe", "sguard64.exe"),
        ("anticheatexpert",),
    ),
    "NC Guard": (
        (),
        ("ncguard",),
    ),
    "nProtect GameGuard": (
        ("gameguard", "gamemon.des", "gamemon64.des", "npggnt.des"),
        (),
    ),
    "EA AntiCheat": (
        (),
        ("eaanticheat",),
    ),
    "PunkBuster": (
        ("pbsvc.exe", "pnkbstra.exe", "pnkbstrb.exe"),
        (),
    ),
    "HoYoverse (mhyprot / HoYoKProtect)": (
        (),
        ("mhyprot", "hoyokprotect"),
    ),
}

# Anti-cheat that leaves no marker in the game folder (or installs it system-wide),
# keyed by store and store app id.
STORE_ANTI_CHEAT: dict[tuple[str, str], str] = {
    ("Steam", "730"): "VAC",  # Counter-Strike 2
    ("Steam", "570"): "VAC",  # Dota 2
    ("Steam", "440"): "VAC",  # Team Fortress 2
    ("Steam", "1422450"): "VAC",  # Deadlock
    ("Steam", "3564740"): "NetEase Anti-Cheat",  # Where Winds Meet
}


def _matching_systems(name: str) -> list[str]:
    low = name.casefold()
    return [
        system
        for system, (exact, prefixes) in ANTI_CHEAT_SIGNATURES.items()
        if low in exact or low.startswith(prefixes)
    ]


def store_anti_cheat(source: str, app_id: str | None) -> AntiCheatReport:
    """Return the anti-cheat known for a store title that leaves no files to detect."""
    system = STORE_ANTI_CHEAT.get((source, str(app_id or "")))
    if system is None:
        return AntiCheatReport(detected=False)
    return AntiCheatReport(True, (system,), (f"{source} app {app_id}",))


def merge_reports(*reports: AntiCheatReport) -> AntiCheatReport:
    systems: list[str] = []
    paths: list[str] = []
    for report in reports:
        systems.extend(s for s in report.systems if s not in systems)
        paths.extend(report.matched_paths)
    return AntiCheatReport(bool(systems), tuple(systems), tuple(paths[:20]))


@dataclass(frozen=True, slots=True)
class AntiCheatReport:
    """Result of scanning a game directory for kernel/user-mode anti-cheat."""

    detected: bool
    systems: tuple[str, ...] = field(default_factory=tuple)
    matched_paths: tuple[str, ...] = field(default_factory=tuple)

    @property
    def badge_text(self) -> str:
        if not self.detected:
            return "Seguro"
        return f"BLOQUEADO (Anti-Cheat: {', '.join(self.systems)})"


def scan_anti_cheat(game_dir: Path, max_depth: int | None = None) -> AntiCheatReport:
    """Inspect a game directory and its subdirectories for known anti-cheat systems."""
    if not game_dir.exists() or not game_dir.is_dir():
        return AntiCheatReport(detected=False)

    found_systems: list[str] = []
    matched_paths: list[str] = []
    errors = []

    for root, dirs, files in os.walk(game_dir, onerror=errors.append):
        root_path = Path(root)
        depth = len(root_path.relative_to(game_dir).parts)

        for name in [*dirs, *files]:
            for system in _matching_systems(name):
                if system not in found_systems:
                    found_systems.append(system)
                matched_paths.append(str(root_path / name))

        dirs[:] = [
            name for name in dirs
            if (max_depth is None or depth < max_depth)
            and not is_redirect(root_path / name)
        ]
    if errors:
        found_systems.append("varredura incompleta por erro de acesso")

    return AntiCheatReport(
        detected=bool(found_systems),
        systems=tuple(found_systems),
        matched_paths=tuple(matched_paths[:20]),
    )
