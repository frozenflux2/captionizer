"""Wires capture, transcription, the overlay and the tray menu together."""

import sys
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QRect, QSettings, QStandardPaths, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox, QSystemTrayIcon

from .audio import LoopbackCapture
from .engine import EngineThread, Update, load_model
from .model_files import DownloadError, download_model, find_model
from .overlay import CaptionOverlay
from .paths import DATA_DIR
from .transcript import Transcript

FONT_SIZES = {"Small": 16, "Medium": 22, "Large": 30, "Extra large": 40}
LANGUAGES = {
    "Detect automatically": "",
    "Arabic": "ar",
    "Chinese": "zh",
    "Dutch": "nl",
    "English": "en",
    "French": "fr",
    "German": "de",
    "Hindi": "hi",
    "Italian": "it",
    "Japanese": "ja",
    "Korean": "ko",
    "Portuguese": "pt",
    "Russian": "ru",
    "Spanish": "es",
    "Turkish": "tr",
}


class Bridge(QObject):
    """Carries results from worker threads to the Qt main thread."""

    model_loaded = Signal(object, str)
    model_failed = Signal(str)
    model_progress = Signal(str)
    updated = Signal(object)
    failed = Signal(str)
    device_changed = Signal(str)


class CaptionizerApp(QObject):
    def __init__(self, qt_app: QApplication):
        super().__init__()
        self._qt = qt_app
        self._settings = QSettings(str(DATA_DIR / "settings.ini"), QSettings.Format.IniFormat)
        self._transcript = Transcript()
        self._model = None
        self._engine_name = ""
        self._capture: LoopbackCapture | None = None
        self._engine: EngineThread | None = None
        self._elapsed = 0.0
        self._quitting = False

        self._bridge = Bridge()
        self._bridge.model_loaded.connect(self._on_model_loaded)
        self._bridge.model_failed.connect(self._on_model_failed)
        self._bridge.updated.connect(self._on_update)
        self._bridge.failed.connect(self._on_error)
        self._bridge.device_changed.connect(self._on_device)

        self.overlay = CaptionOverlay(
            int(self._settings.value("font_size", 22)),
            self._settings.value("pinned", True, type=bool),
        )
        self._build_menu()
        self.overlay.menu_requested.connect(self._menu.popup)
        self.overlay.close_requested.connect(self.quit)
        self.overlay.font_size_requested.connect(self._set_font_size)
        self.overlay.pin_requested.connect(self._set_pinned)
        self._tray = QSystemTrayIcon(_icon(), self)
        self._tray.setToolTip("Captionizer")
        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_tray_click)
        self._tray.show()

        self._bridge.model_progress.connect(self.overlay.show_status)

        self._restore_geometry()
        self._prepare_model()
        self.overlay.show()

    # --- menu -----------------------------------------------------------

    def _build_menu(self):
        self._menu = QMenu()
        self._copy_action = self._add_action(self._menu, "Copy selected text", self._copy)
        self._menu.aboutToShow.connect(
            lambda: self._copy_action.setEnabled(self.overlay.has_selection())
        )
        self._menu.addSeparator()
        self._pause_action = self._add_action(self._menu, "Pause", self._toggle_pause)
        self._pause_action.setEnabled(False)
        self._visible_action = self._add_action(self._menu, "Show captions", self._set_visible)
        self._visible_action.setCheckable(True)
        self._visible_action.setChecked(True)
        self._menu.addSeparator()
        self._add_choices("Language", LANGUAGES, self._language(), self._set_language)
        size = int(self._settings.value("font_size", 22))
        self._size_group = self._add_choices("Text size", FONT_SIZES, size, self._set_font_size)
        # The buttons on the window offer sizes that are not in this menu.
        self._size_group.setExclusionPolicy(QActionGroup.ExclusionPolicy.ExclusiveOptional)
        self._menu.addSeparator()
        self._add_action(self._menu, "Save transcript…", self._save_transcript)
        self._add_action(self._menu, "Clear transcript", self._clear)
        self._menu.addSeparator()
        self._add_action(self._menu, "Quit", self.quit)

    def _add_action(self, menu: QMenu, text: str, handler) -> QAction:
        action = menu.addAction(text)
        action.triggered.connect(handler)
        return action

    def _add_choices(self, title: str, choices: dict, current, handler) -> QActionGroup:
        submenu = self._menu.addMenu(title)
        group = QActionGroup(submenu)
        for label, value in choices.items():
            action = submenu.addAction(label)
            action.setCheckable(True)
            action.setChecked(value == current)
            action.triggered.connect(lambda _checked, v=value: handler(v))
            action.setData(value)
            group.addAction(action)
        return group

    # --- start and stop -------------------------------------------------

    def _prepare_model(self):
        self._pause_action.setEnabled(False)
        self.overlay.show_status("Loading speech model…")
        threading.Thread(target=self._load_model, daemon=True, name="model-loader").start()

    def _load_model(self):
        """Runs in its own thread: download the model if needed, then load it."""
        try:
            folder = find_model()
            if folder is None:
                folder = download_model(self._bridge.model_progress.emit)
                self._bridge.model_progress.emit("Loading speech model…")
            self._bridge.model_loaded.emit(*load_model(folder))
        except DownloadError as exc:
            self._bridge.model_failed.emit(str(exc))
        except Exception as exc:
            self._bridge.model_failed.emit(f"Could not load the speech model: {exc}")

    def _on_model_failed(self, message: str):
        self._on_error(f"{message} Right-click and choose Try again.")
        self._pause_action.setText("Try again")
        self._pause_action.setEnabled(True)

    def _on_model_loaded(self, model, engine_name: str):
        self._model, self._engine_name = model, engine_name
        self._pause_action.setEnabled(True)
        self._start()

    def _start(self):
        self._capture = LoopbackCapture(
            on_error=self._bridge.failed.emit, on_device=self._bridge.device_changed.emit
        )
        self._engine = EngineThread(
            self._model,
            self._capture.blocks,
            on_update=self._bridge.updated.emit,
            on_error=self._bridge.failed.emit,
            language=self._language() or None,
            start_time=self._elapsed,
        )
        self._capture.start()
        self._engine.start()
        self._pause_action.setText("Pause")

    def _stop(self):
        """Stop both threads, letting the engine finish the current sentence."""
        if not self._engine:
            return
        self._capture.stop()
        self._capture.join(timeout=2)
        self._engine.stop()
        self._engine.join(timeout=5)
        self._elapsed = self._engine.stream_time
        self._capture = self._engine = None
        self._pause_action.setText("Resume")

    def _toggle_pause(self):
        if self._model is None:
            self._prepare_model()
        elif self._engine:
            self._stop()
            self.overlay.show_status("Paused")
        else:
            self._start()

    # --- events from the worker threads -----------------------------------

    def _on_update(self, update: Update):
        self._transcript.add(update.committed, update.utterance_ended)
        committed = "".join(w.text for w in update.committed)
        self.overlay.add_caption(committed, update.partial, update.utterance_ended)

    def _on_device(self, name: str):
        self.overlay.show_status("Listening…")
        self._tray.setToolTip(f"Captionizer ({self._engine_name})\n{name}")

    def _on_error(self, message: str):
        self.overlay.show_status(message)
        self._tray.showMessage("Captionizer", message, QSystemTrayIcon.MessageIcon.Warning)

    # --- user actions -----------------------------------------------------

    def _language(self) -> str:
        return str(self._settings.value("language", "") or "")

    def _set_language(self, code: str):
        self._settings.setValue("language", code)
        if self._engine:
            self._stop()
            self._start()

    def _set_font_size(self, size: int):
        self._settings.setValue("font_size", size)
        self.overlay.set_font_size(size)
        for action in self._size_group.actions():
            action.setChecked(action.data() == size)

    def _set_pinned(self, pinned: bool):
        self._settings.setValue("pinned", pinned)
        self.overlay.set_pinned(pinned)

    def _set_visible(self, visible: bool):
        self._visible_action.setChecked(visible)
        self.overlay.setVisible(visible)
        if visible:
            if self.overlay.isMinimized():
                self.overlay.showNormal()
            self.overlay.raise_()

    def _on_tray_click(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            shown = self.overlay.isVisible() and not self.overlay.isMinimized()
            self._set_visible(not shown)

    def _copy(self):
        self.overlay.copy_selection()

    def _clear(self):
        self._transcript.clear()
        self.overlay.clear()

    def _save_transcript(self) -> bool:
        if self._transcript.empty:
            QMessageBox.information(self.overlay, "Captionizer", "There is no transcript yet.")
            return False
        folder = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        )
        name = f"Transcript {datetime.now():%Y-%m-%d %H.%M}.txt"
        path, _ = QFileDialog.getSaveFileName(
            self.overlay,
            "Save transcript",
            str(Path(folder) / name),
            "Text (*.txt);;Subtitles (*.srt)",
        )
        if not path:
            return False
        try:
            self._transcript.save(Path(path))
        except OSError as exc:
            QMessageBox.warning(self.overlay, "Captionizer", f"Could not save: {exc}")
            return False
        return True

    def quit(self):
        if self._quitting:  # already asking about the transcript
            return
        self._quitting = True
        was_listening = self._engine is not None
        self._stop()
        self._qt.processEvents()  # deliver the final sentence
        if not self._confirm_quit():
            self._quitting = False
            if was_listening:
                self._start()
            return
        minimized = self.overlay.isMinimized()
        self._settings.setValue(
            "geometry", self.overlay.normalGeometry() if minimized else self.overlay.geometry()
        )
        self._settings.sync()
        self._tray.hide()
        # Not quit(), which would first ask the overlay to close and be refused.
        self._qt.exit(0)

    def _confirm_quit(self) -> bool:
        if self._transcript.empty:
            return True
        buttons = QMessageBox.StandardButton
        dialog = QMessageBox(
            QMessageBox.Icon.Question,
            "Captionizer",
            "Save the transcript before closing?",
            buttons.Save | buttons.Discard | buttons.Cancel,
            self.overlay,
        )
        # The app may be in the background, for example when closed from the tray.
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        answer = dialog.exec()
        if answer == buttons.Save:
            return self._save_transcript()
        return answer == buttons.Discard

    # --- window position ----------------------------------------------------

    def _restore_geometry(self):
        saved = self._settings.value("geometry")
        on_screen = isinstance(saved, QRect) and any(
            s.availableGeometry().intersects(saved) for s in self._qt.screens()
        )
        if on_screen:
            self.overlay.setGeometry(saved)
            return
        screen = self._qt.primaryScreen().availableGeometry()
        width, height = min(960, screen.width() - 80), 150
        self.overlay.setGeometry(
            screen.center().x() - width // 2, screen.bottom() - height - 60, width, height
        )


def _icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#2f6fed"))
    painter.drawRoundedRect(2, 8, 60, 48, 12, 12)
    painter.setBrush(QColor("white"))
    painter.drawRoundedRect(12, 26, 40, 6, 3, 3)
    painter.drawRoundedRect(12, 38, 26, 6, 3, 3)
    painter.end()
    return QIcon(pixmap)


def main() -> int:
    qt_app = QApplication(sys.argv)
    qt_app.setApplicationName("Captionizer")
    qt_app.setQuitOnLastWindowClosed(False)
    qt_app.setWindowIcon(_icon())
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(DATA_DIR / ".captionizer.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "Captionizer", "Captionizer is already running.")
        return 0
    app = CaptionizerApp(qt_app)  # keep a reference while the event loop runs
    code = qt_app.exec()
    del app
    return code
