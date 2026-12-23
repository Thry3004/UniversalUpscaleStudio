"""Modern Qt6 Dark Mode stylesheet compatible with Windows 10/11 and Linux Wayland/X11."""

DARK_STYLESHEET = """
QWidget {
    background-color: #0f1117;
    color: #e6edf3;
    font-family: "Segoe UI", "Inter", "Noto Sans", sans-serif;
    font-size: 13px;
}

QLabel, QCheckBox {
    background-color: transparent;
}

QMainWindow, QDialog {
    background-color: #0f1117;
}

QFrame#TopBar, QFrame#PanelCard, QFrame#InspectorCard, QFrame#ProtonBox {
    background-color: #161b22;
    border: 1px solid #262c36;
    border-radius: 10px;
}

QLabel#TitleLabel {
    font-size: 16px;
    font-weight: 700;
    color: #f0f6fc;
}

QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 600;
    color: #79c0ff;
}

QLabel#MutedLabel {
    color: #8b949e;
    font-size: 12px;
}

QLabel#GPUBadge {
    background-color: #1c2433;
    border: 1px solid #2f81f7;
    border-radius: 6px;
    padding: 5px 10px;
    color: #79c0ff;
    font-weight: 600;
}

QLabel#StatusBadge {
    background-color: #1b222c;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 5px 10px;
    color: #c9d1d9;
}

QPushButton {
    background-color: #21262d;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 7px 14px;
    color: #e6edf3;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #30363d;
    border-color: #8b949e;
}

QPushButton:pressed {
    background-color: #161b22;
}

QPushButton:disabled {
    background-color: #161b22;
    color: #484f58;
    border-color: #21262d;
}

QPushButton#PrimaryButton {
    background-color: #238636;
    border: 1px solid #2ea043;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#PrimaryButton:hover {
    background-color: #2ea043;
}

QPushButton#PrimaryButton:disabled {
    background-color: #193823;
    border-color: #193823;
    color: #6e7681;
}

QPushButton#DangerButton {
    background-color: #3b1d22;
    border: 1px solid #f85149;
    color: #ffa198;
    font-weight: 600;
}

QPushButton#DangerButton:disabled {
    background-color: #161b22;
    color: #6e7681;
    border-color: #30363d;
}

QPushButton#DangerButton:hover:!disabled {
    background-color: #56232a;
}

QLineEdit, QComboBox, QPlainTextEdit {
    background-color: #0d1117;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 6px 10px;
    color: #e6edf3;
    selection-background-color: #1f6feb;
}

QComboBox:hover, QLineEdit:focus {
    border-color: #58a6ff;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #161b22;
    border: 1px solid #30363d;
    selection-background-color: #1f6feb;
    color: #e6edf3;
}

QTableWidget {
    background-color: #0d1117;
    alternate-background-color: #12171f;
    border: 1px solid #262c36;
    border-radius: 8px;
    gridline-color: #21262d;
}

QTableWidget::item {
    padding: 6px 8px;
}

QTableWidget::item:selected {
    background-color: #1c2d48;
    color: #ffffff;
}

QHeaderView::section {
    background-color: #161b22;
    color: #8b949e;
    border: none;
    border-bottom: 1px solid #30363d;
    padding: 7px 8px;
    font-weight: 600;
}

QCheckBox {
    spacing: 8px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #30363d;
    background-color: #0d1117;
}

QCheckBox::indicator:checked {
    background-color: #1f6feb;
    border-color: #58a6ff;
}

QScrollBar:vertical {
    background: #0d1117;
    width: 10px;
    border-radius: 5px;
}

QScrollBar::handle:vertical {
    background: #30363d;
    border-radius: 5px;
    min-height: 24px;
}

QTabWidget::pane {
    border: none;
    top: -1px;
}

QTabBar::tab {
    background-color: #161b22;
    color: #8b949e;
    border: 1px solid #262c36;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 7px 16px;
    margin-right: 4px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #1c2433;
    color: #f0f6fc;
    border-color: #2f81f7;
}

QTabBar::tab:hover:!selected {
    color: #e6edf3;
}

QScrollArea#DetailScroll, QWidget#DetailBody {
    background-color: transparent;
    border: none;
}

QFrame#ProfileCard {
    background-color: #0d1117;
    border: 1px solid #262c36;
    border-radius: 8px;
}
"""
