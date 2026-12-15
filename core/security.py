"""Anti-Cheat detection shield to prevent unsafe DLL/driver modifications."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ANTI_CHEAT_SIGNATURES: dict[str, tuple[str, ...]] = {
    "EasyAntiCheat": (
        "easyanticheat",
        "easyanticheat_eos",
        "easyanticheat.exe",
        "easyanticheat_x64.dll",
        "easyanticheat_x86.dll",
        "easyanticheat_eos_setup.exe",
    ),
    "BattlEye": (
        "battleye",
        "beservice.exe",
        "beservice_x64.exe",
        "beclient_x64.dll",
        "bedaisy.sys",
    ),
    "Vanguard": (
        "vanguard",
        "vgk.sys",
        "vgc.exe",
        "vgtray.exe",
    ),
    "FACEIT": (
        "faceit",
        "faceit.sys",
        "faceitclient.exe",
    ),
    "RICOCHET": (
        "ricochet",
        "randgrid.sys",
        "cod.exe.ricochet",
    ),
    "XIGNCODE3": (
        "xigncode",
        "xigncode3",
        "x3.xem",
        "xigncode.sys",
    ),
}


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

        # Check directory names
        for d in dirs:
            low_d = d.lower()
            for system, tokens in ANTI_CHEAT_SIGNATURES.items():
                if any(token in low_d for token in tokens):
                    if system not in found_systems:
                        found_systems.append(system)
                    matched_paths.append(str(root_path / d))

        # Check file names
        for f in files:
            low_f = f.lower()
            for system, tokens in ANTI_CHEAT_SIGNATURES.items():
                if any(low_f == token or (len(token) > 5 and token in low_f) for token in tokens):
                    if system not in found_systems:
                        found_systems.append(system)
                    matched_paths.append(str(root_path / f))

        dirs[:] = [
            name for name in dirs
            if (max_depth is None or depth < max_depth)
            and not (root_path / name).is_symlink()
            and not getattr(root_path / name, "is_junction", lambda: False)()
        ]
    if errors:
        found_systems.append("varredura incompleta por erro de acesso")

    return AntiCheatReport(
        detected=bool(found_systems),
        systems=tuple(found_systems),
        matched_paths=tuple(matched_paths[:20]),
    )
