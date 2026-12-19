"""Run engine operations off the GUI thread and hand the result back to it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QCoreApplication, QElapsedTimer, QObject, QThread, Signal

from core.override_engine import EngineResult


class _Worker(QObject):
    done = Signal(object)

    def __init__(self, function: Callable[[], Any], dry_run: bool) -> None:
        super().__init__()
        self._function = function
        self._dry_run = dry_run

    def run(self) -> None:
        try:
            result = self._function()
        except Exception as exc:  # noqa: BLE001 - a crash in a worker must reach the UI as a result
            result = EngineResult(False, self._dry_run, error=f"Erro inesperado: {exc!r}")
        self.done.emit(result)


class BackgroundTask(QObject):
    """One engine call at a time in a QThread; `finished(result)` fires on the GUI thread."""

    finished = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: _Worker | None = None
        self._result: Any = None
        self.label = ""

    @property
    def running(self) -> bool:
        return self._thread is not None

    def start(self, function: Callable[[], Any], label: str = "", dry_run: bool = False) -> bool:
        if self._thread is not None:
            return False
        thread = QThread(self)
        worker = _Worker(function, dry_run)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._store)
        worker.done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        self._thread, self._worker, self._result, self.label = thread, worker, None, label
        thread.start()
        return True

    def _store(self, result: Any) -> None:
        self._result = result

    def _on_thread_finished(self) -> None:
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = self._worker = None
        self.finished.emit(self._result)

    def wait_for_testing(self, timeout_ms: int = 30000) -> None:
        """Process events until the task is done (tests only)."""
        timer = QElapsedTimer()
        timer.start()
        while self.running and timer.elapsed() < timeout_ms:
            QCoreApplication.processEvents()
            QThread.msleep(5)
