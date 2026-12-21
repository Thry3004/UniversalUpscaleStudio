"""What the app knows about specific games, matched by the executable that renders them.

Only facts that change what the app does or tells the user live here: which exe renders,
which mods usually sit next to it, and why a game stays blocked.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.scanner import GameEntry


@dataclass(frozen=True, slots=True)
class KnownGame:
    key: str
    name: str
    exe_names: tuple[str, ...]  # lower-case file names of the rendering exe
    notes: tuple[str, ...] = ()  # shown when a profile is applied
    blocked_note: str | None = None  # shown when the anti-cheat shield blocks the game
    unreal_engine_5: bool = False


KNOWN_GAMES: tuple[KnownGame, ...] = (
    KnownGame(
        key="cyberpunk2077",
        name="Cyberpunk 2077",
        exe_names=("cyberpunk2077.exe",),
        notes=(
            "Cyberpunk 2077 renderiza em bin\\x64\\Cyberpunk2077.exe (o REDprelauncher.exe da raiz é só o "
            "lançador) e usa Streamline com DLSS SR, Ray Reconstruction e Frame Generation.",
            "Cyber Engine Tweaks (version.dll) e RED4ext (winmm.dll) ficam na mesma pasta: o aplicativo "
            "usa outro nome de proxy em vez de sobrescrevê-los.",
        ),
    ),
    KnownGame(
        key="clair_obscur",
        name="Clair Obscur: Expedition 33",
        exe_names=("sandfall-win64-shipping.exe",),
        notes=(
            "Clair Obscur é Unreal Engine 5: o executável que renderiza é "
            "Sandfall\\Binaries\\Win64\\SandFall-Win64-Shipping.exe, não o Expedition33_Steam.exe da raiz.",
        ),
        unreal_engine_5=True,
    ),
    KnownGame(
        key="elden_ring",
        name="Elden Ring",
        exe_names=("eldenring.exe",),
        blocked_note=(
            "Elden Ring não tem DLSS nem Frame Generation nativos e usa Easy Anti-Cheat. Mods de upscaler e "
            "FG só funcionam jogando offline com o EAC desligado, e entrar online com arquivos alterados pode "
            "levar a banimento. O aplicativo não desativa anti-cheat, então o jogo continua bloqueado."
        ),
    ),
)


def known_game(game: GameEntry, render_exe: Path | None = None) -> KnownGame | None:
    """Match a detected game by the name of its rendering executable."""
    names = {p.name.lower() for p in (render_exe, game.executable) if p is not None}
    return next((known for known in KNOWN_GAMES if names & set(known.exe_names)), None)


def is_unreal_engine(game: GameEntry, render_exe: Path | None = None) -> bool:
    """Unreal Engine games render in a "<Project>-Win64-Shipping.exe" inside Binaries\\Win64."""
    known = known_game(game, render_exe)
    if known is not None and known.unreal_engine_5:
        return True
    exe = render_exe or game.executable
    return exe is not None and exe.name.lower().endswith("-shipping.exe")
