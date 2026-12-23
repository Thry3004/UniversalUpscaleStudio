"""Main PySide6 window for Universal Upscale & FrameGen Studio."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.backup import BackupManager
from core.game_profiles import known_game
from core.gpu_detector import (
    GPUInfo,
    SystemGraphicsStatus,
    detect_gpu,
    detect_system_graphics_status,
)
from core.mod_import import import_release
from core.override_engine import (
    FG_MULTIPLIERS,
    MULTIPLIER_FG_MODES,
    EngineResult,
    OverrideEngine,
    OverrideSelection,
)
from core.paths import AppPaths, ensure_directories, get_app_paths
from core.presets_catalog import (
    DLSS_SR_PRESETS,
    FRAME_GENERATION_PRESETS,
    RAY_RECONSTRUCTION_PRESETS,
    PresetItem,
    get_preset,
    get_recommended_profile,
)
from core.scanner import GameEntry, GameLibraryScanner, UserConfigManager
from ui.background import BackgroundTask
from ui.minecraft_panel import MinecraftPanel
from ui.widgets import (
    GPUBadgeWidget,
    LiveInspectorCard,
    ProtonLaunchBox,
    SystemStatusBadgeWidget,
)


class _LibraryScanWorker(QObject):
    """Runs the (disk-heavy) library scan off the GUI thread."""

    finished = Signal(list)
    failed = Signal(str)

    def __init__(self, scanner: GameLibraryScanner, platform: str) -> None:
        super().__init__()
        self._scanner = scanner
        self._platform = platform

    def run(self) -> None:
        try:
            self.finished.emit(self._scanner.scan_all(platform_override=self._platform))
        except Exception as exc:  # noqa: BLE001 - surfaced in the log console
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    """Primary desktop window for game scanning, live preset inspection, and override execution."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        gpu_info: GPUInfo | None = None,
        system_status: SystemGraphicsStatus | None = None,
        platform_override: str | None = None,
        auto_scan: bool = True,
    ) -> None:
        super().__init__()
        self.platform = (platform_override or sys.platform).lower()
        self.paths = ensure_directories(paths or get_app_paths(platform_override=self.platform))
        self.gpu = gpu_info or detect_gpu(platform_override=self.platform)
        self.system_status = system_status or detect_system_graphics_status(
            platform_override=self.platform, gpu=self.gpu
        )

        self.config_manager = UserConfigManager(self.paths.config_file)
        self.backup_manager = BackupManager(self.paths.backups_dir)
        self.scanner = GameLibraryScanner(self.paths, self.config_manager)
        self.engine = OverrideEngine(
            self.paths, self.backup_manager, self.config_manager, platform_override=self.platform
        )

        self.games: list[GameEntry] = []
        self.filtered_games: list[GameEntry] = []
        self.selected_game: GameEntry | None = None
        self._scan_thread: QThread | None = None
        self._scan_worker: _LibraryScanWorker | None = None
        self._close_after_scan = False
        self._task = BackgroundTask(self)
        self._task.finished.connect(self._on_task_finished)

        self.setWindowTitle("Universal Upscale & FrameGen Studio")
        self.resize(1340, 820)
        self._build_ui()
        self._populate_dropdowns()
        self._update_inspector(focus_category="dlss_sr")

        if self.config_manager.load_warning:
            self.log(f"AVISO: {self.config_manager.load_warning}")
        if auto_scan:
            self.refresh_library()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(10)

        # Top Bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(12, 10, 12, 10)
        top_layout.setSpacing(10)

        self.gpu_badge = GPUBadgeWidget(self.gpu)
        self.status_badge = SystemStatusBadgeWidget(self.system_status)

        self.add_folder_btn = QPushButton("Adicionar Pasta...")
        self.add_folder_btn.clicked.connect(self._on_add_folder)

        self.add_exe_btn = QPushButton("Adicionar .exe...")
        self.add_exe_btn.clicked.connect(self._on_add_executable)

        self.rescan_btn = QPushButton("Re-escanear")
        self.rescan_btn.clicked.connect(self.refresh_library)

        self.open_mods_btn = QPushButton("Abrir mods_repo")
        self.open_mods_btn.clicked.connect(self._on_open_mods_repo)

        self.import_mod_btn = QPushButton("Importar mod...")
        self.import_mod_btn.setToolTip(
            "Instala na mods_repo uma release baixada: OptiScaler ou dlssg-to-fsr3 (.zip, .7z, .rar) "
            "ou arquivos do Minecraft (.jar, shader .zip)."
        )
        self.import_mod_btn.clicked.connect(self._on_import_mod)

        top_layout.addWidget(self.gpu_badge)
        top_layout.addWidget(self.status_badge)
        top_layout.addStretch()
        top_layout.addWidget(self.add_folder_btn)
        top_layout.addWidget(self.add_exe_btn)
        top_layout.addWidget(self.rescan_btn)
        top_layout.addWidget(self.import_mod_btn)
        top_layout.addWidget(self.open_mods_btn)
        root_layout.addWidget(top_bar)

        # Tabs: DirectX/Vulkan games and Minecraft instances
        self.tabs = QTabWidget()
        root_layout.addWidget(self.tabs, 1)
        games_tab = QWidget()
        games_layout = QVBoxLayout(games_tab)
        games_layout.setContentsMargins(0, 8, 0, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        games_layout.addWidget(splitter)
        self.tabs.addTab(games_tab, "Jogos (DirectX / Vulkan)")

        self.minecraft_panel = MinecraftPanel(
            self.paths, self.gpu, self.platform, self.config_manager, self.backup_manager
        )
        self.minecraft_panel.log_message.connect(self.log)
        self.minecraft_panel.scan_finished.connect(self._on_scan_thread_done)
        self.minecraft_panel.busy_finished.connect(self._close_if_pending)
        self.tabs.addTab(self.minecraft_panel, "Minecraft")

        # Left Panel: Search + Games Table
        left_panel = QFrame()
        left_panel.setObjectName("PanelCard")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        left_header = QHBoxLayout()
        lib_title = QLabel("Biblioteca de Jogos Detectados")
        lib_title.setObjectName("SectionTitle")
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filtrar jogos por nome ou loja...")
        self.search_input.textChanged.connect(self._filter_games_table)
        left_header.addWidget(lib_title)
        left_header.addStretch()
        left_header.addWidget(self.search_input, 1)
        left_layout.addLayout(left_header)

        self.games_table = QTableWidget(0, 5)
        self.games_table.setHorizontalHeaderLabels(
            ["Nome", "Origem", "DLLs Detectadas", "Anti-Cheat", "Perfil Aplicado"]
        )
        self.games_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.games_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.games_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.games_table.setAlternatingRowColors(True)
        self.games_table.verticalHeader().setVisible(False)
        header = self.games_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.games_table.itemSelectionChanged.connect(self._on_game_selected)
        left_layout.addWidget(self.games_table, 1)
        splitter.addWidget(left_panel)

        # Right Panel: Dropdowns, Live Inspector, Proton Command, Actions, Logs
        right_panel = QFrame()
        right_panel.setObjectName("PanelCard")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(14, 12, 14, 12)
        right_layout.setSpacing(10)

        sel_header = QHBoxLayout()
        self.selected_game_label = QLabel("Nenhum jogo selecionado")
        self.selected_game_label.setObjectName("TitleLabel")
        self.recommend_btn = QPushButton("Aplicar Recomendado p/ GPU")
        self.recommend_btn.clicked.connect(self._apply_recommended_to_dropdowns)
        sel_header.addWidget(self.selected_game_label, 1)
        sel_header.addWidget(self.recommend_btn)
        right_layout.addLayout(sel_header)

        self.selected_path_label = QLabel("Selecione um jogo na tabela à esquerda para configurar.")
        self.selected_path_label.setObjectName("MutedLabel")
        right_layout.addWidget(self.selected_path_label)

        # 3 Dropdowns
        right_layout.addWidget(QLabel("1. Modelo DLSS Super Resolution"))
        self.dlss_sr_combo = QComboBox()
        self.dlss_sr_combo.currentIndexChanged.connect(lambda: self._on_dropdown_changed("dlss_sr"))
        right_layout.addWidget(self.dlss_sr_combo)

        right_layout.addWidget(QLabel("2. Frame Generation"))
        self.frame_gen_combo = QComboBox()
        self.frame_gen_combo.currentIndexChanged.connect(lambda: self._on_dropdown_changed("frame_gen"))
        right_layout.addWidget(self.frame_gen_combo)

        self.fg_multiplier_label = QLabel("Multiplicador do Frame Generation")
        right_layout.addWidget(self.fg_multiplier_label)
        self.fg_multiplier_combo = QComboBox()
        for multiplier in FG_MULTIPLIERS:
            self.fg_multiplier_combo.addItem(f"{multiplier}x", multiplier)
        self.fg_multiplier_combo.setToolTip(
            "Quadros exibidos por quadro real. 2x tem a menor latência e menos artefatos; 3x e 4x pedem "
            "FPS base alto. Só vale para o DLSS FG desbloqueado (dlssg_for_sm86): os modos FSR 3 geram 2x."
        )
        self.fg_multiplier_combo.currentIndexChanged.connect(lambda: self._on_dropdown_changed("frame_gen"))
        right_layout.addWidget(self.fg_multiplier_combo)
        self._sync_fg_multiplier()

        right_layout.addWidget(QLabel("3. Modelo Ray Reconstruction (Ray Tracing)"))
        self.ray_recon_combo = QComboBox()
        self.ray_recon_combo.currentIndexChanged.connect(lambda: self._on_dropdown_changed("ray_recon"))
        right_layout.addWidget(self.ray_recon_combo)

        # Live Inspector
        self.inspector_card = LiveInspectorCard()
        right_layout.addWidget(self.inspector_card)

        # Proton Launch Box (visible on Linux)
        self.proton_box = ProtonLaunchBox()
        self.proton_box.apply_launcher_requested.connect(self._on_apply_heroic_lutris)
        self.proton_box.setVisible(not self.platform.startswith("win"))
        right_layout.addWidget(self.proton_box)

        # Action Controls
        action_row = QHBoxLayout()
        self.dry_run_checkbox = QCheckBox("Modo Simulação (Dry-Run)")
        self.apply_btn = QPushButton("Aplicar Configuração")
        self.apply_btn.setObjectName("PrimaryButton")
        self.apply_btn.clicked.connect(self._on_apply_clicked)

        self.restore_btn = QPushButton("Restaurar Original")
        self.restore_btn.setObjectName("DangerButton")
        self.restore_btn.clicked.connect(self._on_restore_clicked)

        # Shown only for games with anti-cheat: the user may release one for offline play
        self.offline_btn = QPushButton("Liberar offline")
        self.offline_btn.setToolTip(
            "Permite aplicar mods neste jogo apesar do anti-cheat, para jogar só offline."
        )
        self.offline_btn.clicked.connect(self._on_offline_clicked)
        self.offline_btn.setVisible(False)

        action_row.addWidget(self.dry_run_checkbox)
        action_row.addStretch()
        action_row.addWidget(self.offline_btn)
        action_row.addWidget(self.restore_btn)
        action_row.addWidget(self.apply_btn)
        right_layout.addLayout(action_row)

        # Mod diagnosis (reads OptiScaler / dlssg-to-fsr3 logs after the game ran)
        diag_row = QHBoxLayout()
        self.mod_status_label = QLabel()
        self.mod_status_label.setWordWrap(True)
        self.diagnose_btn = QPushButton("Ler logs do mod")
        self.diagnose_btn.setToolTip("Lê de novo os logs do mod, por exemplo depois de jogar.")
        self.diagnose_btn.clicked.connect(lambda: self._refresh_mod_status(log_details=True))
        diag_row.addWidget(self.mod_status_label, 1)
        diag_row.addWidget(self.diagnose_btn)
        right_layout.addLayout(diag_row)

        splitter.addWidget(right_panel)
        splitter.setSizes([640, 680])

        # Log Console (shared by both tabs)
        log_title = QLabel("Console de Logs")
        log_title.setObjectName("MutedLabel")
        root_layout.addWidget(log_title)
        self.log_console = QPlainTextEdit()
        self.log_console.setReadOnly(True)
        self.log_console.setMaximumHeight(130)
        self.log_console.setStyleSheet("font-family: 'JetBrains Mono', 'Consolas', monospace; font-size: 12px;")
        root_layout.addWidget(self.log_console)

    def _populate_dropdowns(self) -> None:
        self.dlss_sr_combo.blockSignals(True)
        self.frame_gen_combo.blockSignals(True)
        self.ray_recon_combo.blockSignals(True)

        for preset in DLSS_SR_PRESETS:
            self.dlss_sr_combo.addItem(preset.nome, preset.id)
        for preset in FRAME_GENERATION_PRESETS:
            self.frame_gen_combo.addItem(preset.nome, preset.id)
        for preset in RAY_RECONSTRUCTION_PRESETS:
            self.ray_recon_combo.addItem(preset.nome, preset.id)

        self.dlss_sr_combo.blockSignals(False)
        self.frame_gen_combo.blockSignals(False)
        self.ray_recon_combo.blockSignals(False)

    def _apply_recommended_to_dropdowns(self) -> None:
        rec = get_recommended_profile(self.gpu.tier)
        self._set_combo_by_data(self.dlss_sr_combo, rec["dlss_sr"])
        self._set_combo_by_data(self.frame_gen_combo, rec["frame_gen"])
        self._set_combo_by_data(self.ray_recon_combo, rec["ray_recon"])
        self._update_inspector(focus_category="dlss_sr")

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def current_selection(self) -> OverrideSelection:
        return OverrideSelection(
            dlss_sr_preset=str(self.dlss_sr_combo.currentData() or "default"),
            frame_gen_mode=str(self.frame_gen_combo.currentData() or "none"),
            ray_recon_preset=str(self.ray_recon_combo.currentData() or "default"),
            fg_multiplier=int(self.fg_multiplier_combo.currentData() or FG_MULTIPLIERS[0]),
        )

    def _sync_fg_multiplier(self) -> None:
        enabled = str(self.frame_gen_combo.currentData() or "none") in MULTIPLIER_FG_MODES
        self.fg_multiplier_combo.setEnabled(enabled)
        self.fg_multiplier_label.setEnabled(enabled)

    def _on_dropdown_changed(self, focus_category: str) -> None:
        self._sync_fg_multiplier()
        self._update_inspector(focus_category=focus_category)

    def _update_inspector(self, focus_category: str) -> None:
        sel = self.current_selection()
        sr = get_preset("dlss_sr", sel.dlss_sr_preset)
        fg = get_preset("frame_gen", sel.frame_gen_mode)
        rr = get_preset("ray_recon", sel.ray_recon_preset)

        focused_map: dict[str, PresetItem] = {
            "dlss_sr": sr,
            "frame_gen": fg,
            "ray_recon": rr,
        }
        multiplier = sel.fg_multiplier if sel.frame_gen_mode in MULTIPLIER_FG_MODES else None
        self.inspector_card.update_inspection(focused_map[focus_category], self.gpu, (sr, fg, rr), multiplier)

        if not self.platform.startswith("win"):
            game = self.selected_game
            eligible = game is not None and not self._is_blocked(game)
            cmd = self.engine.preview_proton(sel, self.gpu) if eligible else ""
            try:
                launcher = self.engine.launcher_path(game) if eligible else None
                allow_apply = (
                    launcher is not None and launcher.is_file()
                    and self._scan_thread is None and not self._task.running
                )
            except (OSError, ValueError):
                allow_apply = False
            self.proton_box.set_command(cmd, allow_launcher_apply=allow_apply)

    def refresh_library(self) -> None:
        """Start background scans of the game library and Minecraft instances."""
        self.minecraft_panel.refresh()
        if self._scan_thread is not None:
            return
        if self._task.running:
            self.log("Aguarde a operação em andamento terminar para escanear de novo.")
            return
        self.rescan_btn.setEnabled(False)
        self.add_folder_btn.setEnabled(False)
        self.add_exe_btn.setEnabled(False)
        self.log("Varrendo bibliotecas de jogos...")

        thread = QThread(self)
        worker = _LibraryScanWorker(self.scanner, self.platform)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_scan_finished)
        worker.failed.connect(self._on_scan_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_scan_thread_done)
        self._scan_thread = thread
        self._scan_worker = worker
        self._update_game_actions()
        thread.start()

    def _on_scan_finished(self, games: list) -> None:
        self.games = games
        self._filter_games_table()
        self.log(f"Varredura concluída: {len(self.games)} jogo(s) encontrado(s).")

    def _on_scan_failed(self, message: str) -> None:
        self.log(f"ERRO na varredura: {message}")

    def _on_scan_thread_done(self) -> None:
        if self.sender() is not self.minecraft_panel:
            if self._scan_thread is not None:
                self._scan_thread.deleteLater()
            self._scan_thread = None
            self._scan_worker = None
            self.rescan_btn.setEnabled(True)
            self.add_folder_btn.setEnabled(True)
            self.add_exe_btn.setEnabled(True)
        if self._close_after_scan:
            self.close()
        elif self.sender() is not self.minecraft_panel:
            self._update_game_actions()

    def _close_if_pending(self) -> None:
        if self._close_after_scan:
            self.close()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._scan_thread is not None or self._task.running or self.minecraft_panel.is_busy:
            self._close_after_scan = True
            self.hide()
            event.ignore()
            return
        super().closeEvent(event)

    def set_games_for_testing(self, games: list[GameEntry]) -> None:
        self.games = games
        self._filter_games_table()

    def _filter_games_table(self) -> None:
        selected_id = self.selected_game.game_id if self.selected_game else None
        query = self.search_input.text().strip().lower()
        self.filtered_games = [
            g for g in self.games if not query or query in g.name.lower() or query in g.source.lower()
        ]
        blocker = QSignalBlocker(self.games_table.selectionModel())
        self.games_table.clearSelection()
        self.games_table.setRowCount(len(self.filtered_games))

        for row, game in enumerate(self.filtered_games):
            name_item = QTableWidgetItem(game.name)
            src_item = QTableWidgetItem(game.source)
            dll_item = QTableWidgetItem(game.dll_summary)

            if game.anti_cheat.detected and self.config_manager.is_offline_game(game.game_id):
                ac_item = QTableWidgetItem(f"Liberado offline ({', '.join(game.anti_cheat.systems)})")
                ac_item.setForeground(QColor("#e3b341"))
            elif game.anti_cheat.detected:
                ac_item = QTableWidgetItem("BLOQUEADO (Anti-Cheat)")
                ac_item.setBackground(QColor("#561c22"))
                ac_item.setForeground(QColor("#ffa198"))
            else:
                ac_item = QTableWidgetItem("Nenhum detectado")
                ac_item.setForeground(QColor("#56d364"))

            if game.applied_profile:
                prof_txt = (
                    f"SR:{game.applied_profile.get('dlss_sr', '?')} "
                    f"FG:{game.applied_profile.get('frame_gen', '?')}"
                    f"{' ' + game.applied_profile['fg_multiplier'] + 'x' if game.applied_profile.get('fg_multiplier') else ''} "
                    f"RR:{game.applied_profile.get('ray_recon', '?')}"
                )
            else:
                prof_txt = "Original"
            prof_item = QTableWidgetItem(prof_txt)

            self.games_table.setItem(row, 0, name_item)
            self.games_table.setItem(row, 1, src_item)
            self.games_table.setItem(row, 2, dll_item)
            self.games_table.setItem(row, 3, ac_item)
            self.games_table.setItem(row, 4, prof_item)
            if game.game_id == selected_id:
                self.games_table.selectRow(row)
        blocker.unblock()
        self._on_game_selected(reset_selection=selected_id != self._selected_game_id())

    def _table_game(self) -> GameEntry | None:
        rows = self.games_table.selectionModel().selectedRows()
        row = rows[0].row() if rows else -1
        return self.filtered_games[row] if 0 <= row < len(self.filtered_games) else None

    def _selected_game_id(self) -> str | None:
        game = self._table_game()
        return game.game_id if game else None

    def _on_game_selected(self, reset_selection: bool = True) -> None:
        game = self._table_game()
        self.selected_game = game
        self.selected_game_label.setText(
            f"{game.name} ({game.source})" if game else "Nenhum jogo selecionado"
        )
        self.selected_path_label.setText(str(game.install_dir) if game else "")
        if game and self._is_blocked(game):
            self.log(f"[Escudo Anti-Cheat] '{game.name}' bloqueado: {', '.join(game.anti_cheat.systems)}")
            known = known_game(game)
            if known is not None and known.blocked_note:
                self.log(f"[{known.name}] {known.blocked_note}")
        if reset_selection:
            profile = (game.applied_profile or {}) if game else {}
            self._set_combo_by_data(self.dlss_sr_combo, profile.get("dlss_sr", "default"))
            self._set_combo_by_data(self.frame_gen_combo, profile.get("frame_gen", "none"))
            self._set_combo_by_data(self.ray_recon_combo, profile.get("ray_recon", "default"))
            multiplier = str(profile.get("fg_multiplier", FG_MULTIPLIERS[0]))
            self._set_combo_by_data(
                self.fg_multiplier_combo, int(multiplier) if multiplier.isdigit() else FG_MULTIPLIERS[0]
            )
            self._sync_fg_multiplier()
        self._refresh_mod_status()
        self._update_game_actions()

    _MOD_STATUS_STYLES = {
        "fg_active": "color: #56d364;",
        "loaded": "color: #79c0ff;",
        "blocked": "color: #ffa198;",
        "stale": "color: #e3b341;",
        "no_logs": "color: #8b949e;",
    }

    def _refresh_mod_status(self, log_details: bool = False) -> None:
        game = self.selected_game
        diagnosis = self.engine.diagnose(game) if game is not None else None
        visible = diagnosis is not None
        self.mod_status_label.setVisible(visible)
        self.diagnose_btn.setVisible(visible)
        if diagnosis is None:
            return
        when = f" (logs de {diagnosis.log_time:%d/%m %H:%M})" if diagnosis.log_time else ""
        self.mod_status_label.setText(f"Diagnóstico do mod: {diagnosis.summary}{when}")
        self.mod_status_label.setStyleSheet(self._MOD_STATUS_STYLES.get(diagnosis.status, ""))
        self.mod_status_label.setToolTip("\n".join(diagnosis.details))
        if log_details:
            self.log(f"Diagnóstico do mod: {diagnosis.summary}")
            for detail in diagnosis.details:
                self.log(f"  {detail}")

    def _update_game_actions(self) -> None:
        game = self.selected_game
        idle = self._scan_thread is None and not self._task.running
        eligible = game is not None and not self._is_blocked(game) and idle
        self.apply_btn.setEnabled(eligible)
        self.restore_btn.setEnabled(eligible and self.backup_manager.has_backup(game.game_id))
        has_anti_cheat = game is not None and game.anti_cheat.detected
        self.offline_btn.setVisible(has_anti_cheat)
        self.offline_btn.setEnabled(has_anti_cheat and idle)
        if has_anti_cheat:
            offline = self.config_manager.is_offline_game(game.game_id)
            self.offline_btn.setText("Bloquear de novo" if offline else "Liberar offline")
        self._update_inspector(focus_category="dlss_sr")

    def _is_blocked(self, game: GameEntry) -> bool:
        return game.anti_cheat.detected and not self.config_manager.is_offline_game(game.game_id)

    def _on_offline_clicked(self) -> None:
        game = self.selected_game
        if game is None or not game.anti_cheat.detected:
            return
        if self.config_manager.is_offline_game(game.game_id):
            self.config_manager.set_offline_game(game.game_id, False)
            self.log(f"[Escudo Anti-Cheat] '{game.name}' voltou a ficar bloqueado.")
        else:
            systems = ", ".join(game.anti_cheat.systems)
            answer = QMessageBox.warning(
                self, "Liberar jogo com anti-cheat",
                f"'{game.name}' usa {systems}. Liberar permite aplicar mods neste jogo para jogar "
                "SOMENTE offline:\n\n"
                "• abra o jogo direto pelo executável dele, sem o lançador do anti-cheat;\n"
                "• nunca entre online com o mod instalado: isso pode levar a banimento;\n"
                "• restaure o original antes de voltar a jogar online.\n\n"
                "Liberar este jogo?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.config_manager.set_offline_game(game.game_id, True)
            self.log(f"[Escudo Anti-Cheat] '{game.name}' liberado para uso offline ({systems}).")
        self._filter_games_table()

    def _on_add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Selecionar Pasta de Jogos")
        if folder:
            self.config_manager.add_custom_folder(Path(folder))
            self.log(f"Pasta adicionada: {folder}")
            self.refresh_library()

    def _on_add_executable(self) -> None:
        exe_file, _ = QFileDialog.getOpenFileName(
            self, "Selecionar Executável do Jogo", "", "Executáveis (*.exe);;Todos (*)"
        )
        if exe_file:
            self.config_manager.add_custom_executable(Path(exe_file))
            self.log(f"Executável adicionado: {exe_file}")
            self.refresh_library()

    def _on_open_mods_repo(self) -> None:
        target = self.paths.mods_repo_dir
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])
        self.log(f"Pasta mods_repo aberta: {target}")

    def _run_task(self, label: str, function, dry_run: bool) -> None:
        if not self._task.start(function, label=label, dry_run=dry_run):
            self.log("Já há uma operação em andamento.")
            return
        self.log(f"{label}...")
        self._update_game_actions()

    def _on_import_mod(self) -> None:
        archive, _ = QFileDialog.getOpenFileName(
            self, "Importar release de mod", str(Path.home() / "Downloads"),
            "Releases de mod (*.zip *.7z *.rar *.jar);;Todos (*)",
        )
        if archive:
            mods_repo = self.paths.mods_repo_dir
            self._run_task(
                f"Importando {Path(archive).name}", lambda: import_release(Path(archive), mods_repo), False
            )

    def _on_apply_clicked(self) -> None:
        game = self.selected_game
        if game is None:
            self.log("Selecione um jogo antes de aplicar a configuração.")
            return
        dry_run = self.dry_run_checkbox.isChecked()
        selection, gpu = self.current_selection(), self.gpu
        self._run_task(
            f"Aplicando em {game.name}",
            lambda: self.engine.apply_override(game, selection, gpu, dry_run=dry_run),
            dry_run,
        )

    def _on_restore_clicked(self) -> None:
        game = self.selected_game
        if game is None:
            return
        dry_run = self.dry_run_checkbox.isChecked()
        self._run_task(
            f"Restaurando {game.name}", lambda: self.engine.restore_game(game, dry_run=dry_run), dry_run
        )

    def _on_apply_heroic_lutris(self) -> None:
        game = self.selected_game
        if game is None:
            return
        dry_run = self.dry_run_checkbox.isChecked()
        selection, gpu = self.current_selection(), self.gpu
        self._run_task(
            f"Aplicando no launcher de {game.name}",
            lambda: self.engine.apply_override(game, selection, gpu, dry_run=dry_run, apply_launcher=True),
            dry_run,
        )

    def _on_task_finished(self, result: EngineResult) -> None:
        self._show_engine_result(result)
        if self._task.label.startswith("Importando") and result.success:
            self.minecraft_panel.recheck_selected()
        if result.success and not result.dry_run and self._task.label.startswith("Restaurando"):
            self._on_game_selected()
        else:
            self._update_game_actions()
        self._close_if_pending()

    def _show_engine_result(self, result: EngineResult) -> None:
        for action in result.actions:
            self.log(action)
        for warning in result.warnings:
            self.log(f"AVISO: {warning}")
        if not result.success:
            self.log(f"ERRO: {result.error}")
            if not result.dry_run:
                QMessageBox.warning(self, "Falha na configuração", result.error)
        if not result.dry_run:
            self._filter_games_table()

    def log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_console.appendPlainText(f"[{stamp}] {message}")
