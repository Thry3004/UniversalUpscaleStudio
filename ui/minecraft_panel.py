"""Minecraft tab: instance list, compatibility report and install/restore of the tested set."""

from __future__ import annotations

import html
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.backup import BackupManager
from core.gpu_detector import GPUInfo
from core.minecraft_catalog import STATUS_READY, STATUS_TESTING, SUPER_RESOLUTION_MOD_ID
from core.minecraft_engine import (
    STATE_AVAILABLE,
    STATE_CONFLICT,
    STATE_INSTALLED,
    STATE_INSTALLED_MODIFIED,
    STATE_MISSING,
    MinecraftCheck,
    MinecraftEngine,
)
from core.minecraft_scanner import (
    MinecraftInstance,
    default_instance_roots,
    refresh_contents,
    scan_instances,
)
from core.override_engine import EngineResult
from core.paths import AppPaths
from core.scanner import UserConfigManager
from ui.background import BackgroundTask

_SUMMARY_COLORS = {
    "Instalado": ("#163a24", "#56d364"),
    "Instalado, com problemas": ("#3b2a10", "#e3b341"),
    "Pronto para instalar": ("#1c2d48", "#79c0ff"),
    "Falta baixar": ("#3b2a10", "#e3b341"),
    "Bloqueado": ("#3b1d22", "#ffa198"),
    "Versão não testada": (None, "#8b949e"),
}
_FILE_COLORS = {
    STATE_INSTALLED: "#56d364",
    STATE_INSTALLED_MODIFIED: "#e3b341",
    STATE_AVAILABLE: "#79c0ff",
    STATE_MISSING: "#ffa198",
    STATE_CONFLICT: "#ffa198",
}
_PROFILE_BADGES = {
    STATUS_READY: "background-color: #163a24; color: #56d364; border: 1px solid #2ea043;",
    STATUS_TESTING: "background-color: #3b2a10; color: #e3b341; border: 1px solid #d29922;",
}
_BADGE_BLOCKED = "background-color: #3b1d22; color: #ffa198; border: 1px solid #f85149;"


def _escape(text: str) -> str:
    """Escape for rich text and allow long paths and URLs to wrap after separators."""
    return html.escape(text, quote=False).replace("/", "/\u200b").replace("\\", "\\\u200b")


def _section(title: str, items: list[str], color: str) -> str:
    lines = "".join(f'<p style="color:{color}; margin:0 0 4px 0;">• {_escape(item)}</p>' for item in items)
    return f'<p style="margin:0 0 3px 0;"><b>{_escape(title)}</b></p>{lines}<p style="margin:0 0 6px 0;"></p>'



class _InstanceScanWorker(QObject):
    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, platform: str, custom_dirs: list[str], config: UserConfigManager) -> None:
        super().__init__()
        self._platform = platform
        self._custom_dirs = custom_dirs
        self._config = config

    def run(self) -> None:
        try:
            instances = scan_instances(
                default_instance_roots(self._platform), [Path(d) for d in self._custom_dirs]
            )
            for instance in instances:
                instance.applied_profile = self._config.get_applied_profile(instance.instance_id)
            self.finished.emit(instances)
        except Exception as exc:  # noqa: BLE001 - surfaced in the log console
            self.failed.emit(str(exc))


class MinecraftPanel(QWidget):
    """Lists Minecraft instances and manages the Super Resolution + shader set."""

    log_message = Signal(str)
    scan_finished = Signal()
    busy_finished = Signal()

    def __init__(
        self,
        paths: AppPaths,
        gpu: GPUInfo,
        platform: str,
        config_manager: UserConfigManager,
        backup_manager: BackupManager,
        engine: MinecraftEngine | None = None,
    ) -> None:
        super().__init__()
        self.paths = paths
        self.platform = platform
        self.config = config_manager
        self.engine = engine or MinecraftEngine(paths, backup_manager, config_manager, gpu, platform)
        self.instances: list[MinecraftInstance] = []
        self.reports: dict[str, MinecraftCheck] = {}
        self.selected: MinecraftInstance | None = None
        self._thread: QThread | None = None
        self._worker: _InstanceScanWorker | None = None
        self._task = BackgroundTask(self)
        self._task.finished.connect(self._on_task_finished)
        self._build_ui()
        self._show_details(None)

    @property
    def is_scanning(self) -> bool:
        return self._thread is not None

    @property
    def is_busy(self) -> bool:
        return self._thread is not None or self._task.running

    # UI construction -------------------------------------------------------------------

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(splitter)

        left = QFrame()
        left.setObjectName("PanelCard")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 12, 12, 12)
        header = QHBoxLayout()
        title = QLabel("Instâncias do Minecraft")
        title.setObjectName("SectionTitle")
        self.add_instance_btn = QPushButton("Adicionar instância...")
        self.add_instance_btn.clicked.connect(self._on_add_instance)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.add_instance_btn)
        left_layout.addLayout(header)

        hint = QLabel(
            "CurseForge e Prism Launcher são encontrados sozinhos. Outras instâncias podem ser "
            "adicionadas pela pasta do jogo (a que contém mods/)."
        )
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        left_layout.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Nome", "Versão", "Super Resolution", "Situação"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 4):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.table, 1)
        splitter.addWidget(left)

        right = QFrame()
        right.setObjectName("PanelCard")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(14, 12, 14, 12)
        right_layout.setSpacing(8)

        self.name_label = QLabel()
        self.name_label.setObjectName("TitleLabel")
        self.path_label = QLabel()
        self.path_label.setObjectName("MutedLabel")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.name_label)
        right_layout.addWidget(self.path_label)

        profile_card = QFrame()
        profile_card.setObjectName("ProfileCard")
        profile_layout = QVBoxLayout(profile_card)
        profile_layout.setContentsMargins(12, 10, 12, 10)
        profile_header = QHBoxLayout()
        self.profile_label = QLabel()
        self.profile_label.setObjectName("SectionTitle")
        self.profile_label.setWordWrap(True)
        self.profile_badge = QLabel()
        profile_header.addWidget(self.profile_label, 1)
        profile_header.addWidget(self.profile_badge, 0, Qt.AlignmentFlag.AlignTop)
        self.profile_summary = QLabel()
        self.profile_summary.setWordWrap(True)
        profile_layout.addLayout(profile_header)
        profile_layout.addWidget(self.profile_summary)
        right_layout.addWidget(profile_card)

        scroll = QScrollArea()
        scroll.setObjectName("DetailScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("DetailBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 6, 0)
        body_layout.setSpacing(10)
        self.files_label = self._rich_label()
        self.problems_label = self._rich_label()
        self.settings_label = self._rich_label()
        self.notes_label = self._rich_label()
        for label in (self.files_label, self.problems_label, self.settings_label, self.notes_label):
            body_layout.addWidget(label)
        body_layout.addStretch()
        scroll.setWidget(body)
        right_layout.addWidget(scroll, 1)

        tools = QHBoxLayout()
        self.open_repo_btn = QPushButton("Abrir pasta de downloads")
        self.open_repo_btn.setToolTip(str(self.engine.repo_dir))
        self.open_repo_btn.clicked.connect(self._on_open_repo)
        self.download_btn = QPushButton("Abrir páginas de download")
        self.download_btn.clicked.connect(self._on_open_downloads)
        self.recheck_btn = QPushButton("Verificar novamente")
        self.recheck_btn.setToolTip("Relê a instância e a pasta de downloads, por exemplo depois de baixar os arquivos.")
        self.recheck_btn.clicked.connect(self._on_recheck)
        tools.addWidget(self.open_repo_btn)
        tools.addWidget(self.download_btn)
        tools.addWidget(self.recheck_btn)
        tools.addStretch()
        right_layout.addLayout(tools)

        actions = QHBoxLayout()
        self.dry_run_checkbox = QCheckBox("Modo Simulação (Dry-Run)")
        self.restore_btn = QPushButton("Remover o que foi instalado")
        self.restore_btn.setObjectName("DangerButton")
        self.restore_btn.clicked.connect(self._on_restore)
        self.apply_btn = QPushButton("Instalar conjunto")
        self.apply_btn.setObjectName("PrimaryButton")
        self.apply_btn.clicked.connect(self._on_apply)
        actions.addWidget(self.dry_run_checkbox)
        actions.addStretch()
        actions.addWidget(self.restore_btn)
        actions.addWidget(self.apply_btn)
        right_layout.addLayout(actions)

        splitter.addWidget(right)
        splitter.setSizes([700, 640])

    @staticmethod
    def _rich_label() -> QLabel:
        label = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        label.setOpenExternalLinks(True)
        return label

    # Scanning --------------------------------------------------------------------------

    def refresh(self) -> None:
        if self._thread is not None or self._task.running:
            return
        self.add_instance_btn.setEnabled(False)
        self.log_message.emit("Procurando instâncias do Minecraft...")
        thread = QThread(self)
        worker = _InstanceScanWorker(self.platform, self.config.minecraft_instance_dirs, self.config)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_scan_done)
        worker.failed.connect(self._on_scan_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        self._thread, self._worker = thread, worker
        self._update_actions()
        thread.start()

    def _on_scan_done(self, instances: list) -> None:
        self.set_instances(instances)
        self.log_message.emit(f"Minecraft: {len(instances)} instância(s) encontrada(s).")

    def _on_scan_failed(self, message: str) -> None:
        self.log_message.emit(f"ERRO ao procurar instâncias do Minecraft: {message}")

    def _on_thread_finished(self) -> None:
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = self._worker = None
        self.add_instance_btn.setEnabled(True)
        self._update_actions()
        self.scan_finished.emit()
        self.busy_finished.emit()

    def set_instances(self, instances: list[MinecraftInstance]) -> None:
        selected_id = self.selected.instance_id if self.selected else None
        self.instances = instances
        self.reports = {i.instance_id: self.engine.check(i) for i in instances}
        blocker = QSignalBlocker(self.table.selectionModel())
        self.table.clearSelection()
        self.table.setRowCount(len(instances))
        for row, instance in enumerate(instances):
            self._fill_row(row, instance)
            if instance.instance_id == selected_id:
                self.table.selectRow(row)
        blocker.unblock()
        self._on_selection_changed()

    def _fill_row(self, row: int, instance: MinecraftInstance) -> None:
        report = self.reports[instance.instance_id]
        sr = instance.find_mod(SUPER_RESOLUTION_MOD_ID)
        values = [
            instance.name,
            f"{instance.minecraft_version or '?'} · {instance.loader_label}",
            sr.version.split("+", 1)[0] if sr else "—",
            report.summary,
        ]
        tooltip = f"{instance.launcher}\n{instance.game_dir}"
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(tooltip)
            if column == 3:
                background, foreground = _SUMMARY_COLORS.get(value, (None, "#e6edf3"))
                if background:
                    item.setBackground(QColor(background))
                item.setForeground(QColor(foreground))
            self.table.setItem(row, column, item)

    # Selection and details -------------------------------------------------------------

    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _on_selection_changed(self) -> None:
        row = self._selected_row()
        self.selected = self.instances[row] if 0 <= row < len(self.instances) else None
        if self.selected is not None:
            # Downloads may have been added since the last scan; hashes are cached, so this is cheap
            self.reports[self.selected.instance_id] = self.engine.check(self.selected)
            self._fill_row(row, self.selected)
        self._show_details(self.selected)

    def _refresh_selected(self) -> None:
        instance = self.selected
        if instance is None:
            return
        try:
            refresh_contents(instance)
        except Exception as exc:  # noqa: BLE001 - keep the UI alive and report it
            self.log_message.emit(f"ERRO ao reler {instance.name}: {exc}")
        instance.applied_profile = self.config.get_applied_profile(instance.instance_id)
        self.reports[instance.instance_id] = self.engine.check(instance)
        self._fill_row(self.instances.index(instance), instance)
        self._show_details(instance)

    def recheck_selected(self) -> None:
        """Re-read the selected instance and the download folder (e.g. after an import)."""
        self._refresh_selected()

    def _on_recheck(self) -> None:
        self._refresh_selected()
        report = self.reports.get(self.selected.instance_id) if self.selected else None
        if report is not None:
            self.log_message.emit(f"{self.selected.name}: {report.summary}.")

    def _show_details(self, instance: MinecraftInstance | None) -> None:
        profile = self.engine.profile()
        self.profile_label.setText(profile.name)
        self.profile_summary.setText(profile.summary)
        self.profile_badge.setText(profile.status_label)
        self.profile_badge.setStyleSheet(
            f"{_PROFILE_BADGES.get(profile.status, _BADGE_BLOCKED)} padding: 3px 9px; "
            "border-radius: 5px; font-weight: 600;"
        )
        self.settings_label.setText(self._settings_html(profile))
        self.notes_label.setText(_section("Observações", list(profile.notes), "#8b949e"))
        if instance is None:
            self.name_label.setText("Nenhuma instância selecionada")
            self.path_label.setText("Selecione uma instância para ver a compatibilidade.")
            self.files_label.setText("")
            self.problems_label.setText("")
            self._update_actions()
            return

        report = self.reports.get(instance.instance_id) or self.engine.check(instance)
        self.reports[instance.instance_id] = report
        self.name_label.setText(f"{instance.name} ({instance.launcher})")
        self.path_label.setText(str(instance.game_dir))

        if report.combo is not None:
            rows = "".join(
                f"<div>• {_escape(status.item.display_name)}: "
                f'<span style="color:{_FILE_COLORS.get(status.state, "#e6edf3")}">{status.label}</span>'
                + (
                    f' · <a style="color:#58a6ff" href="{html.escape(status.item.page_url)}">página oficial</a>'
                    if status.state == STATE_MISSING else ""
                )
                + "</div>"
                for status in report.files
            )
            self.files_label.setText(f"<b>Conjunto testado</b> ({_escape(report.combo.description)}){rows}")
        else:
            self.files_label.setText("")

        problems = []
        if report.blockers:
            problems.append(_section("Impede a instalação", report.blockers, "#ffa198"))
        if report.warnings:
            problems.append(_section("Avisos", report.warnings, "#e3b341"))
        if report.info:
            problems.append(_section("Estado atual", report.info, "#8b949e"))
        self.problems_label.setText("".join(problems))
        self._update_actions()

    @staticmethod
    def _settings_html(profile) -> str:
        rows = "".join(
            f"<tr><td style='padding:3px 12px 3px 0' valign='top'>{_escape(s.label)}</td>"
            f"<td style='padding:3px 0'><b>{_escape(s.value)}</b>"
            + (f"<br><span style='color:#8b949e'><code>{_escape(s.config_key)}</code></span>" if s.config_key else "")
            + "</td></tr>"
            for s in profile.settings
        )
        return (
            "<b>Ajustes recomendados no Super Resolution</b> "
            "<span style='color:#8b949e'>(faça na tela do mod, tecla F6, ou no "
            "config/super_resolution/config.toml com o jogo fechado; o aplicativo não altera "
            f"essa configuração)</span><table>{rows}</table>"
        )

    def _update_actions(self) -> None:
        instance = self.selected
        report = self.reports.get(instance.instance_id) if instance else None
        idle = self._thread is None and not self._task.running
        self.apply_btn.setEnabled(bool(idle and report and report.can_apply))
        has_backup = bool(instance and self.engine.backup.has_backup(instance.instance_id))
        self.restore_btn.setEnabled(idle and has_backup)
        self.download_btn.setEnabled(bool(report and any(f.state == STATE_MISSING for f in report.files)))
        self.recheck_btn.setEnabled(idle and instance is not None)

    # Actions ---------------------------------------------------------------------------

    def _after_change(self, result: EngineResult) -> None:
        for action in result.actions:
            self.log_message.emit(action)
        for warning in result.warnings:
            self.log_message.emit(f"AVISO: {warning}")
        if not result.success:
            self.log_message.emit(f"ERRO: {result.error}")
            if not result.dry_run:
                QMessageBox.warning(self, "Minecraft", result.error)
        if not result.dry_run:
            self._refresh_selected()

    def _start(self, label: str, function, dry_run: bool) -> None:
        if self._task.start(function, label=label, dry_run=dry_run):
            self.log_message.emit(f"{label}...")
            self._update_actions()

    def _on_apply(self) -> None:
        instance, dry_run = self.selected, self.dry_run_checkbox.isChecked()
        if instance is not None:
            self._start(f"Instalando em {instance.name}", lambda: self.engine.apply(instance, dry_run=dry_run), dry_run)

    def _on_restore(self) -> None:
        instance, dry_run = self.selected, self.dry_run_checkbox.isChecked()
        if instance is not None:
            self._start(f"Removendo de {instance.name}", lambda: self.engine.restore(instance, dry_run=dry_run), dry_run)

    def _on_task_finished(self, result: EngineResult) -> None:
        self._after_change(result)
        self._update_actions()
        self.busy_finished.emit()

    def _on_add_instance(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Selecionar pasta da instância do Minecraft")
        if not folder:
            return
        if self.config.add_minecraft_instance_dir(Path(folder)):
            self.log_message.emit(f"Instância adicionada: {folder}")
        self.refresh()

    def _on_open_repo(self) -> None:
        target = self.engine.repo_dir
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])
        self.log_message.emit(f"Pasta de downloads do Minecraft: {target}")

    def _on_open_downloads(self) -> None:
        report = self.reports.get(self.selected.instance_id) if self.selected else None
        for status in report.files if report else []:
            if status.state == STATE_MISSING:
                QDesktopServices.openUrl(QUrl(status.item.page_url))
        self.log_message.emit(f"Salve os arquivos baixados em {self.engine.repo_dir}.")
