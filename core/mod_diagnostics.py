"""Read the logs that OptiScaler and dlssg-to-fsr3 write next to the game executable.

They tell whether the mod loaded and whether frame generation was actually created,
which is otherwise only visible in the game itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

OPTISCALER_LOG = "OptiScaler.log"
NUKEM_LOG = "dlssg_to_fsr3.log"
MOD_LOG_FILES = (OPTISCALER_LOG, NUKEM_LOG)
SM86_LOG = ("dlssg_sm86", "logs", "dlssg_sm86.log")

# dlssg_for_sm86 log events (README "Common Log Events") that mean frame generation cannot run
_SM86_BLOCKERS = {
    "driver_below_floor": "Driver NVIDIA anterior ao R580: atualize o driver.",
    "configuration_invalid": "Valor inválido no dlssg_sm86.ini: o módulo foi desligado.",
    "foreign_fg_mod": "Outro mod de Frame Generation foi detectado (OptiScaler, dlssg-to-fsr3...): mantenha só um.",
    "fg_gate_hags_disabled": (
        "O Agendamento de GPU acelerado por hardware (HAGS) está desligado no Windows, e o Streamline "
        "recusa o DLSS FG sem ele. Ative em Configurações > Sistema > Tela > Gráficos > Alterar configurações padrão de gráficos > Agendamento de GPU acelerado por hardware, e reinicie o PC."
    ),
    "fg_gate_crash": "O jogo caiu com o mod carregado (veja fg_gate_crash no log).",
    "No DLSSG Support": "O backend do mod não carregou (No DLSSG Support).",
}

STATUS_FG_ACTIVE = "fg_active"
STATUS_LOADED = "loaded"
STATUS_BLOCKED = "blocked"
STATUS_STALE = "stale"
STATUS_NO_LOGS = "no_logs"

_MAX_LOG_BYTES = 8 * 1024 * 1024


@dataclass(slots=True)
class ModDiagnosis:
    status: str
    summary: str
    details: list[str] = field(default_factory=list)
    log_time: datetime | None = None


def _read(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_LOG_BYTES)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None


def _last_session(text: str) -> str:
    """The mod appends every game launch to the same log: keep the latest "log_session"."""
    start = text.rfind('"event":"log_session"')
    return text[text.rfind("\n", 0, start) + 1:] if start >= 0 else text


def _diagnose_sm86(text: str, log_time: datetime | None) -> ModDiagnosis:
    text = _last_session(text)
    details: list[str] = []
    version = re.search(r"v?(\d+\.\d+\.\d+(?:-[\w.]+)?)", text)
    if version:
        details.append(f"dlssg_for_sm86 {version.group(1)} carregado.")
    # "max_generated_frames":5 is the backend's capability; the INI value shows up as the reason below
    multiplier = re.findall(r'"multi_frame_reason":"max_generated_frames_(\d)"', text)
    if multiplier:
        details.append(f"Multiplicador configurado: {int(multiplier[-1]) + 1}x.")
    blockers = dict(_SM86_BLOCKERS)
    runtime_lines = [line for line in text.splitlines() if '"game_runtime_generation"' in line]
    if any("takes over" not in line for line in runtime_lines):  # early DLSS-G passed through untouched
        blockers["game_runtime_generation"] = (
            "O jogo traz um DLSS-G antigo (3.8 ou anterior), que o mod deixa passar sem destravar."
        )
    for marker, message in blockers.items():
        if marker in text:
            details.append(message)
            return ModDiagnosis(
                STATUS_BLOCKED, f"dlssg_for_sm86 carregou, mas o Frame Generation não roda: {message}",
                details, log_time,
            )
    # feature 11 is DLSS-G: the call that turns frame generation on, as the game made it
    created = re.search(r'"event":"fg_gate_create_feature","feature_id":11[^\n]*"succeeded":true', text)
    if created:
        frames = re.search(r'"multi_frame_count_max":(\d+)', created.group(0))
        if frames:
            details.append(f"O jogo criou o Frame Generation em {int(frames.group(1)) + 1}x.")
    evaluates = [int(n) for n in re.findall(r"evaluates\W+(\d+)", text)]
    if created or any(evaluates):
        return ModDiagnosis(
            STATUS_FG_ACTIVE,
            "Frame Generation ativo: o DLSS FG da NVIDIA está gerando quadros pelo dlssg_for_sm86.",
            details, log_time,
        )
    return ModDiagnosis(
        STATUS_LOADED,
        "dlssg_for_sm86 carregado. Ligue o DLSS Frame Generation no menu gráfico do jogo e entre numa "
        "partida; depois clique em 'Ler logs do mod'.",
        details, log_time,
    )


def diagnose(deploy_dir: Path, applied_at: datetime | None = None) -> ModDiagnosis:
    """Summarize the last game session with the mod installed in `deploy_dir`."""
    sm86_path = deploy_dir.joinpath(*SM86_LOG)
    sm86 = _read(sm86_path)
    if sm86:
        sm86_time = _mtime(sm86_path)
        if applied_at is not None and sm86_time is not None and sm86_time < applied_at:
            return ModDiagnosis(
                STATUS_STALE,
                "Os logs são de antes da última aplicação: abra o jogo de novo para atualizar o diagnóstico.",
                log_time=sm86_time,
            )
        return _diagnose_sm86(sm86, sm86_time)
    opti_path, nukem_path = deploy_dir / OPTISCALER_LOG, deploy_dir / NUKEM_LOG
    opti, nukem = _read(opti_path), _read(nukem_path)
    times = [t for t in (_mtime(opti_path) if opti else None, _mtime(nukem_path) if nukem else None) if t]
    log_time = max(times) if times else None
    if not opti and not nukem:
        return ModDiagnosis(
            STATUS_NO_LOGS,
            "Ainda não há logs do mod: abra o jogo uma vez com o mod aplicado.",
        )
    if applied_at is not None and log_time is not None and log_time < applied_at:
        return ModDiagnosis(
            STATUS_STALE,
            "Os logs são de antes da última aplicação: abra o jogo de novo para atualizar o diagnóstico.",
            log_time=log_time,
        )

    details: list[str] = []
    version = re.search(r"current (\d+(?:\.\d+)+)", opti)
    if opti:
        details.append(f"OptiScaler {version.group(1) if version else ''} carregado.".replace("  ", " "))
    fg_input = re.findall(r"FrameGen\.FGInput: (\w+)", opti)
    fg_output = re.findall(r"FrameGen\.FGOutput: (\w+)", opti)
    if fg_input and fg_output:
        details.append(f"Frame Generation do OptiScaler: entrada '{fg_input[-1]}', saída '{fg_output[-1]}'.")
    nukem_version = re.search(r"dlssg-to-fsr3 v(\d+(?:\.\d+)+) loaded", nukem)
    if nukem_version:
        details.append(f"dlssg-to-fsr3 {nukem_version.group(1)} carregado.")

    override = re.findall(r"SL_DLSS_OVERRIDE DRS key \(app profile\): (\d+)", opti)
    unhook_failures = len(re.findall(r"Failed to unhook", opti))
    if override and override[-1] != "0":
        details.append(
            "O Streamline está usando os plugins baixados pelo driver (override do NVIDIA App ativo); "
            "o mod não consegue interceptá-los."
        )
        return ModDiagnosis(
            STATUS_BLOCKED,
            "Frame Generation bloqueado pelo override do Streamline do NVIDIA App. Aplique de novo pelo "
            "aplicativo, que desliga esse override no perfil do jogo.",
            details, log_time,
        )
    if unhook_failures:
        details.append(f"{unhook_failures} falha(s) ao interceptar plugins do Streamline.")

    nukem_created = "CreateFeature: Succeeded" in nukem
    nukem_evaluated = "EvaluateFeature: Succeeded" in nukem
    if nukem_created and nukem_evaluated:
        return ModDiagnosis(
            STATUS_FG_ACTIVE,
            "Frame Generation ativo: o dlssg-to-fsr3 criou e executou a geração de quadros.",
            details, log_time,
        )
    if fg_output and fg_output[-1] not in ("nukems", "nofg") and "Can't init FG Feature" in opti:
        details.append("O OptiScaler não conseguiu iniciar a saída de Frame Generation escolhida.")
        return ModDiagnosis(
            STATUS_BLOCKED,
            "O OptiScaler carregou, mas não iniciou o Frame Generation.",
            details, log_time,
        )
    return ModDiagnosis(
        STATUS_LOADED,
        "Mod carregado. O Frame Generation ainda não aparece nos logs: ligue a geração de quadros no "
        "menu gráfico do jogo e entre numa partida.",
        details, log_time,
    )
