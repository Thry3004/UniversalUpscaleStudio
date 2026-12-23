"""Entry point for Universal Upscale & FrameGen Studio."""

from __future__ import annotations

import argparse
import json
import sys

from core.gpu_detector import detect_gpu, detect_system_graphics_status
from core.paths import ensure_directories, get_app_paths


def run_diagnostics() -> int:
    """Print detected GPU, writable paths, and OS graphics status as JSON."""
    paths = ensure_directories(get_app_paths())
    gpu = detect_gpu()
    sys_status = detect_system_graphics_status(gpu=gpu)
    payload = {
        "gpu": {
            "model": gpu.model,
            "vendor": gpu.vendor,
            "vram_mb": gpu.vram_mb,
            "driver_version": gpu.driver_version,
            "tier": gpu.tier.value,
            "supports_dlss_sr": gpu.supports_dlss_sr,
            "supports_native_fg": gpu.supports_native_fg,
            "supports_native_mfg": gpu.supports_native_mfg,
            "detection_source": gpu.detection_source,
        },
        "system": {
            "platform": sys_status.platform,
            "hags_enabled": sys_status.hags_enabled,
            "nvapi_ready": sys_status.nvapi_ready,
            "summary": sys_status.summary,
        },
        "paths": {
            "config_dir": str(paths.config_dir),
            "backups_dir": str(paths.backups_dir),
            "mods_repo_dir": str(paths.mods_repo_dir),
        },
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Universal Upscale & FrameGen Studio")
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="Print detected GPU, system status, and writable paths in JSON format and exit.",
    )
    args = parser.parse_args(argv)
    if args.diagnostics:
        return run_diagnostics()

    from PySide6.QtCore import QLockFile
    from PySide6.QtWidgets import QApplication, QMessageBox

    from ui.main_window import MainWindow
    from ui.theme import DARK_STYLESHEET

    app = QApplication(sys.argv)
    app.setApplicationName("UniversalUpscaleStudio")
    app.setStyleSheet(DARK_STYLESHEET)

    paths = ensure_directories(get_app_paths())
    lock = QLockFile(str(paths.config_dir / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(
            None, "Universal Upscale Studio",
            "Outra instância está usando esta configuração ou não foi possível bloqueá-la.",
        )
        return 1

    window = MainWindow(paths=paths)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
