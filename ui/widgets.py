"""Reusable PySide6 widgets for GPU status, Live Preset Inspector, and Proton launch commands."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from core.gpu_detector import GPUInfo, SystemGraphicsStatus
from core.presets_catalog import PresetItem


class GPUBadgeWidget(QLabel):
    """Displays detected GPU model, VRAM, driver version, and tier."""

    def __init__(self, gpu: GPUInfo) -> None:
        super().__init__()
        self.setObjectName("GPUBadge")
        self.set_gpu(gpu)

    def set_gpu(self, gpu: GPUInfo) -> None:
        vram_txt = f"{gpu.vram_gb:.1f} GB" if gpu.vram_mb > 0 else "VRAM N/D"
        self.setText(
            f"GPU: {gpu.model}  |  {vram_txt}  |  Driver {gpu.driver_version}  [{gpu.tier.value}]"
        )


class SystemStatusBadgeWidget(QLabel):
    """Displays OS-level HAGS (Windows) or Vulkan/NVAPI (Linux) status."""

    def __init__(self, status: SystemGraphicsStatus) -> None:
        super().__init__()
        self.setObjectName("StatusBadge")
        self.setText(status.summary)


class LiveInspectorCard(QFrame):
    """Live Inspector card showing architecture, technical description, performance impact, and GPU advice."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("InspectorCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        header_row = QHBoxLayout()
        self.title_label = QLabel("Live Inspector")
        self.title_label.setObjectName("SectionTitle")
        self.rec_badge = QLabel("Compatível")
        self.rec_badge.setStyleSheet(
            "background-color: #1c2d48; color: #79c0ff; padding: 3px 8px; border-radius: 5px; font-weight: 600;"
        )
        header_row.addWidget(self.title_label)
        header_row.addStretch()
        header_row.addWidget(self.rec_badge)
        layout.addLayout(header_row)

        self.arch_label = QLabel()
        self.arch_label.setWordWrap(True)
        self.impact_label = QLabel()
        self.impact_label.setWordWrap(True)
        self.desc_label = QLabel()
        self.desc_label.setWordWrap(True)
        self.gpu_advice_label = QLabel()
        self.gpu_advice_label.setWordWrap(True)
        self.summary_label = QLabel()
        self.summary_label.setObjectName("MutedLabel")
        self.summary_label.setWordWrap(True)

        layout.addWidget(self.arch_label)
        layout.addWidget(self.impact_label)
        layout.addWidget(self.desc_label)
        layout.addWidget(self.gpu_advice_label)
        layout.addWidget(self.summary_label)

    def update_inspection(
        self,
        focused_preset: PresetItem,
        gpu: GPUInfo,
        active_triplet: tuple[PresetItem, PresetItem, PresetItem],
        fg_multiplier: int | None = None,
    ) -> None:
        """Refresh the inspector card for the active preset and GPU tier."""
        rec = focused_preset.recomendacao_dinamica(gpu.tier)
        self.title_label.setText(f"Live Inspector — {focused_preset.nome}")
        self.rec_badge.setText(rec.badge)

        badge_styles = {
            "recommended": "background-color: #163a24; color: #56d364; border: 1px solid #2ea043;",
            "compatible": "background-color: #1c2d48; color: #79c0ff; border: 1px solid #388bfd;",
            "caution": "background-color: #3b2a10; color: #e3b341; border: 1px solid #d29922;",
            "unsupported": "background-color: #3b1d22; color: #ffa198; border: 1px solid #f85149;",
        }
        style = badge_styles.get(rec.status, badge_styles["compatible"])
        self.rec_badge.setStyleSheet(f"{style} padding: 3px 9px; border-radius: 5px; font-weight: 600;")

        self.arch_label.setText(f"<b>Arquitetura:</b> {focused_preset.arquitetura}")
        self.impact_label.setText(f"<b>Impacto de Performance:</b> {focused_preset.impacto_performance}")
        self.desc_label.setText(f"<b>Descrição Técnica:</b> {focused_preset.descricao_tecnica}")
        self.gpu_advice_label.setText(f"<b>Recomendação para {gpu.model}:</b> {rec.mensagem}")

        sr, fg, rr = active_triplet
        self.summary_label.setText(
            f"Perfil selecionado: DLSS SR [{sr.id}]  •  Frame Gen [{fg.id}{f' {fg_multiplier}x' if fg_multiplier else ''}]  •  Ray Recon [{rr.id}]"
        )


class ProtonLaunchBox(QFrame):
    """Displays and copies the Proton/DXVK-NVAPI launch command for Linux/CachyOS."""

    apply_launcher_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("ProtonBox")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        title = QLabel("Comando de Inicialização Proton / CachyOS")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        row = QHBoxLayout()
        self.cmd_input = QLineEdit()
        self.cmd_input.setReadOnly(True)
        self.cmd_input.setStyleSheet("font-family: 'JetBrains Mono', 'Consolas', monospace; font-size: 12px;")

        self.copy_btn = QPushButton("Copiar Comando de Inicialização")
        self.copy_btn.clicked.connect(self._copy_command)

        self.launcher_btn = QPushButton("Aplicar no Heroic/Lutris")
        self.launcher_btn.clicked.connect(self.apply_launcher_requested.emit)

        row.addWidget(self.cmd_input, 1)
        row.addWidget(self.copy_btn)
        row.addWidget(self.launcher_btn)
        layout.addLayout(row)

    def set_command(self, cmd: str, allow_launcher_apply: bool = False) -> None:
        self.cmd_input.setText(cmd)
        self.copy_btn.setEnabled(bool(cmd))
        self.launcher_btn.setEnabled(allow_launcher_apply)

    def _copy_command(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.cmd_input.text())
