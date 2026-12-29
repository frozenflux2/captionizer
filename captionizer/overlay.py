"""The always-on-top caption window."""

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import QApplication, QScrollBar, QSizeGrip, QToolButton, QWidget

PADDING = 18
HEADER = 27  # strip above the text for the buttons
GUTTER = 34  # strip right of the text for the scrollbar and arrow
FOOTER = 5
FONT_STEPS = (12, 14, 16, 18, 20, 22, 26, 30, 35, 40, 48, 60)
PARAGRAPH_CHARS = 300  # start a new paragraph at the next pause after this many
FINAL_COLOR = "#ffffff"
PARTIAL_COLOR = "#a9b0bb"
SELECTION_COLOR = "#2f6fed"

SCROLLBAR_STYLE = """
QScrollBar { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle { background: rgba(255, 255, 255, 90); border-radius: 4px; min-height: 24px; }
QScrollBar::handle:hover { background: rgba(255, 255, 255, 160); }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""
LATEST_STYLE = """
QToolButton { background: #2f6fed; color: white; border: none; border-radius: 13px;
              font: 700 14px "Segoe UI"; }
QToolButton:hover { background: #4a83f0; }
"""


BUTTON_STYLE = """
QToolButton { background: transparent; color: #a9b0bb; border: none; border-radius: 11px;
              font: 12px "Segoe MDL2 Assets"; }
QToolButton:hover { background: rgba(255, 255, 255, 40); color: white; }
QToolButton:checked { background: #2f6fed; color: white; }
QToolButton:disabled { background: transparent; color: #4d535c; }
"""
CLOSE_STYLE = BUTTON_STYLE + "QToolButton:hover { background: #d13438; }"
SIZE_STYLE = BUTTON_STYLE + 'QToolButton { font: 600 13px "Segoe UI"; }'
# Glyphs in Segoe MDL2 Assets, which is part of Windows.
ICON_PIN, ICON_CLOSE = "\ue718", "\ue8bb"
ICON_COPY, ICON_DONE = "\ue8c8", "\ue73e"


def _text_format(color: str) -> QTextCharFormat:
    text_format = QTextCharFormat()
    text_format.setForeground(QColor(color))
    return text_format


class CaptionOverlay(QWidget):
    """Shows the session's captions, following the newest unless scrolled up.

    Drag over the text to select it, or anywhere else to move the window. Only
    touching the text itself changes the selection. New captions keep appearing
    meanwhile. The selection stays on its words, except that one reaching the
    newest word grows to include those that follow.
    """

    menu_requested = Signal(QPoint)
    close_requested = Signal()
    font_size_requested = Signal(int)
    pin_requested = Signal(bool)

    def __init__(self, font_size: int = 22, pinned: bool = True):
        super().__init__(None, self._flags(pinned))
        self.setWindowTitle("Captionizer")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # receives Ctrl+C
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setMouseTracking(True)
        self._grip = QSizeGrip(self)

        self._document = QTextDocument(self)
        self._document.setUndoRedoEnabled(False)
        self._final_format = _text_format(FINAL_COLOR)
        self._partial_format = _text_format(PARTIAL_COLOR)
        self._status = ""
        self._has_captions = False  # otherwise the document shows the status
        self._final_end = 0  # document position where the tentative text starts
        self._utterance_ended = False

        self._selection: QTextCursor | None = None
        self._selecting = False  # the mouse button is down
        self._caret: int | None = None  # last click; Shift + arrows start here
        self._drag_point = QPointF()
        self._drag_scroll = QTimer(self, interval=90)
        self._drag_scroll.timeout.connect(self._scroll_while_dragging)

        # Its value is the index of the first visible line.
        self._scrollbar = QScrollBar(Qt.Orientation.Vertical, self)
        self._scrollbar.setStyleSheet(SCROLLBAR_STYLE)
        self._scrollbar.setCursor(Qt.CursorShape.ArrowCursor)
        self._scrollbar.hide()
        self._scrollbar.valueChanged.connect(self._on_scrolled)
        self._wheel_remainder = 0.0
        self._latest = self._button("↓", "Jump to the latest caption", LATEST_STYLE, 26)
        self._latest.hide()
        self._latest.clicked.connect(self.scroll_to_latest)
        self._copy = self._button(ICON_COPY, "Copy all captions", BUTTON_STYLE, 22)
        self._copy.clicked.connect(self._copy_all)
        self._copy_done = QTimer(self, singleShot=True, interval=1200)
        self._copy_done.timeout.connect(lambda: self._copy.setText(ICON_COPY))
        self._smaller = self._button("A−", "Smaller text", SIZE_STYLE, 22)
        self._smaller.resize(28, 22)
        self._smaller.clicked.connect(lambda: self._step_font(-1))
        self._larger = self._button("A+", "Larger text", SIZE_STYLE, 22)
        self._larger.resize(28, 22)
        self._larger.clicked.connect(lambda: self._step_font(1))
        self._pin = self._button(ICON_PIN, "", BUTTON_STYLE, 22)
        self._pin.setCheckable(True)
        self._pin.clicked.connect(self.pin_requested)
        self._show_pin_state(pinned)
        self._close = self._button(ICON_CLOSE, "Close Captionizer", CLOSE_STYLE, 22)
        self._close.clicked.connect(self.close)

        self.set_font_size(font_size)

    def _button(self, text: str, tip: str, style: str, size: int) -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setToolTip(tip)
        button.setStyleSheet(style)
        button.setCursor(Qt.CursorShape.ArrowCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.resize(size, size)
        return button

    # --- always on top ------------------------------------------------------

    @staticmethod
    def _flags(pinned: bool) -> Qt.WindowType:
        if pinned:
            kind = Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
        else:
            # A normal window has a taskbar button, so it can be found again
            # when other windows cover it.
            kind = Qt.WindowType.Window | Qt.WindowType.WindowMinimizeButtonHint
        return kind | Qt.WindowType.FramelessWindowHint

    def set_pinned(self, pinned: bool):
        geometry, was_visible = self.geometry(), self.isVisible()
        self.setWindowFlags(self._flags(pinned))  # this hides the window
        self.setGeometry(geometry)
        self._show_pin_state(pinned)
        if was_visible:
            self.show()
            self.raise_()

    def _show_pin_state(self, pinned: bool):
        self._pin.setChecked(pinned)
        self._pin.setToolTip(
            "Always on top: on" if pinned else "Always on top: off"
        )

    # --- content ----------------------------------------------------------

    def _step_font(self, direction: int):
        if direction > 0:
            sizes = [s for s in FONT_STEPS if s > self._font_size]
        else:
            sizes = [s for s in reversed(FONT_STEPS) if s < self._font_size]
        if sizes:
            self.font_size_requested.emit(sizes[0])

    def set_font_size(self, size: int):
        self._font_size = size
        self._smaller.setEnabled(size > FONT_STEPS[0])
        self._larger.setEnabled(size < FONT_STEPS[-1])
        font = QFont("Segoe UI", size, QFont.Weight.DemiBold)
        self._document.setDefaultFont(font)
        two_lines = 2 * QFontMetricsF(font).lineSpacing() + HEADER + FOOTER + 4
        old_height = self.height()
        self.setMinimumSize(320, max(100, int(two_lines)))
        if self.isVisible() and self.height() > old_height:
            # Grow upwards, so a window at the bottom stays on the screen.
            self.move(self.x(), self.y() - (self.height() - old_height))
        self._content_changed()

    def show_status(self, text: str):
        """Shown only while there are no captions to display."""
        self._status = text
        if not self._has_captions:
            self._document.clear()
            QTextCursor(self._document).insertText(text, self._partial_format)
            self._content_changed()

    def add_caption(self, committed: str, partial: str, ended: bool):
        selection = self._selection
        if selection is not None:
            anchor, position = selection.anchor(), selection.position()
            old_end = self._end()
        self._apply_caption(committed, partial, ended)
        if not self._has_captions:
            self.clear_selection()
        elif selection is not None:
            # Only the end of the document changes, so positions stay valid
            # unless the tentative text got shorter.
            end = self._end()
            if anchor != position:  # a selection touching the end follows it
                anchor = end if anchor == old_end else anchor
                position = end if position == old_end else position
            selection.setPosition(min(anchor, end))
            selection.setPosition(min(position, end), QTextCursor.MoveMode.KeepAnchor)
        self._content_changed()

    def _end(self) -> int:
        return self._document.characterCount() - 1

    def clear(self):
        self.clear_selection()
        self._reset_document()
        self.show_status(self._status)

    def _reset_document(self):
        self._document.clear()
        self._has_captions = False
        self._caret = None
        self._final_end = 0
        self._utterance_ended = False

    def _apply_caption(self, committed: str, partial: str, ended: bool):
        """Replace the tentative tail; the rest of the document is untouched."""
        if not self._has_captions:
            if not (committed or partial):
                return
            self._reset_document()
            self._has_captions = True

        cursor = QTextCursor(self._document)
        cursor.setPosition(self._final_end)
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()

        text = committed + partial
        if text and self._utterance_ended:
            self._utterance_ended = False
            if cursor.positionInBlock() > PARAGRAPH_CHARS:
                cursor.insertBlock()
            elif not text.startswith(" "):
                cursor.insertText(" ", self._final_format)
        if cursor.atBlockStart():
            if committed:
                committed = committed.lstrip()
            else:
                partial = partial.lstrip()
        cursor.insertText(committed, self._final_format)
        self._final_end = cursor.position()
        cursor.insertText(partial, self._partial_format)
        self._utterance_ended = self._utterance_ended or ended

        if self._document.isEmpty():
            self._reset_document()
            self.show_status(self._status)

    # --- scrolling ----------------------------------------------------------

    def scroll_to_latest(self):
        self._scrollbar.setValue(self._scrollbar.maximum())

    def _content_changed(self):
        """Update the scroll range, staying at the newest line if already there."""
        following = self._scrollbar.value() >= self._scrollbar.maximum()
        line_height, total, visible = self._line_metrics()
        self._copy.setEnabled(self._has_captions)
        self._scrollbar.setPageStep(visible)
        self._scrollbar.setRange(0, max(0, total - visible))
        if following:
            self.scroll_to_latest()
        self._on_scrolled()

    def _on_scrolled(self):
        last = self._scrollbar.maximum()
        self._scrollbar.setVisible(last > 0)
        self._latest.setVisible(self._scrollbar.value() < last)
        self.update()

    def wheelEvent(self, event):
        _, _, visible = self._line_metrics()
        lines_per_notch = min(3, max(1, visible - 1))
        self._wheel_remainder -= event.angleDelta().y() / 120 * lines_per_notch
        lines = int(self._wheel_remainder)  # touchpads send fractions of a notch
        self._wheel_remainder -= lines
        self._scrollbar.setValue(self._scrollbar.value() + lines)
        event.accept()

    def _scroll_while_dragging(self):
        """Keep scrolling while a selection is dragged past the top or bottom."""
        _, visible = self._text_geometry()
        if self._drag_point.y() < visible.top():
            self._scrollbar.setValue(self._scrollbar.value() - 1)
        elif self._drag_point.y() > visible.bottom():
            self._scrollbar.setValue(self._scrollbar.value() + 1)
        else:
            return
        self._extend_selection()

    # --- selection ----------------------------------------------------------

    def has_selection(self) -> bool:
        return self._selection is not None and self._selection.hasSelection()

    def select_all(self):
        """Select every caption so far, including those scrolled out of view."""
        if self._has_captions:
            self._end_drag()
            self._selection = QTextCursor(self._document)
            self._selection.select(QTextCursor.SelectionType.Document)
            self.update()

    def _copy_all(self):
        self.select_all()
        self.copy_selection()
        self._copy.setText(ICON_DONE)  # brief confirmation
        self._copy_done.start()

    def copy_selection(self):
        if self.has_selection():
            text = self._selection.selection().toPlainText().strip()
            QGuiApplication.clipboard().setText(text)

    def clear_selection(self):
        self._selection = None
        self._end_drag()
        self.update()

    def _end_drag(self):
        self._selecting = False
        self._drag_scroll.stop()

    def _extend_selection(self):
        self._selection.setPosition(
            self._text_position(self._drag_point, Qt.HitTestAccuracy.FuzzyHit),
            QTextCursor.MoveMode.KeepAnchor,
        )
        self.update()

    def _move_selection_end(self, key: Qt.Key):
        """Extend or shrink the selection by a word or a line."""
        if not self._has_captions:
            return
        if self._selection is None:
            self._selection = QTextCursor(self._document)
            start = self._end() if self._caret is None else min(self._caret, self._end())
            self._selection.setPosition(start)
        cursor, keep = self._selection, QTextCursor.MoveMode.KeepAnchor
        if key == Qt.Key.Key_Left:
            cursor.setPosition(self._word_edge(cursor.position(), -1), keep)
        elif key == Qt.Key.Key_Right:
            cursor.setPosition(self._word_edge(cursor.position(), 1), keep)
        elif key == Qt.Key.Key_Up:
            if not cursor.movePosition(QTextCursor.MoveOperation.Up, keep):
                cursor.movePosition(QTextCursor.MoveOperation.Start, keep)
        elif not cursor.movePosition(QTextCursor.MoveOperation.Down, keep):
            cursor.movePosition(QTextCursor.MoveOperation.End, keep)
        self._scroll_to(cursor)
        self.update()

    def _word_edge(self, position: int, step: int) -> int:
        """Return the far edge of the next word in one direction."""
        limit = self._end() if step > 0 else 0

        def next_is_space() -> bool:
            index = position if step > 0 else position - 1
            return self._document.characterAt(index).isspace()

        while position != limit and next_is_space():
            position += step
        while position != limit and not next_is_space():
            position += step
        return position

    def _scroll_to(self, cursor: QTextCursor):
        """Scroll just enough to show the line the cursor is on."""
        line_height, _, visible = self._line_metrics()
        block = cursor.block()
        top = self._document.documentLayout().blockBoundingRect(block).top()
        in_block = block.layout().lineForTextPosition(cursor.positionInBlock()).lineNumber()
        line = round((top - self._document.documentMargin()) / line_height) + in_block
        first = self._scrollbar.value()
        self._scrollbar.setValue(min(max(first, line - visible + 1), line))

    def _text_position(self, point: QPointF, accuracy: Qt.HitTestAccuracy) -> int:
        origin, _ = self._text_geometry()
        return self._document.documentLayout().hitTest(point - origin, accuracy)

    def _is_over_text(self, point: QPointF) -> bool:
        _, visible = self._text_geometry()
        # Allow a little space beside the text, so that a drag can start just
        # after the last word.
        return (
            self._has_captions
            and visible.contains(point)
            and any(
                self._text_position(point + QPointF(dx, 0), Qt.HitTestAccuracy.ExactHit) >= 0
                for dx in (0, -12, 12)
            )
        )

    # --- drawing ------------------------------------------------------------

    def _text_area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(PADDING, HEADER, -GUTTER, -FOOTER)

    def _line_metrics(self) -> tuple[float, int, int]:
        """Return the line height, the number of lines, and how many fit."""
        area = self._text_area()
        if self._document.textWidth() != area.width():
            self._document.setTextWidth(area.width())
        # Asking for the size forces the layout to run, so it must come first.
        text_height = self._document.size().height() - 2 * self._document.documentMargin()
        layout = self._document.firstBlock().layout()
        line_height = layout.lineAt(0).height() if layout.lineCount() else text_height
        return (
            line_height,
            round(text_height / line_height),
            max(1, int(area.height() // line_height)),
        )

    def _text_geometry(self) -> tuple[QPointF, QRectF]:
        """Return the document's top-left corner and the area showing whole lines."""
        area = self._text_area()
        line_height, total, fitting = self._line_metrics()
        height = fitting * line_height
        visible = QRectF(area.left(), area.bottom() - height, area.width(), height)
        # A document shorter than the window sits at the bottom.
        first_line = self._scrollbar.value() if total > fitting else total - fitting
        top = visible.top() - self._document.documentMargin() - first_line * line_height
        return QPointF(area.left(), top), visible

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 18, 22, 215))
        painter.drawRoundedRect(self.rect(), 14, 14)

        origin, visible = self._text_geometry()
        painter.setClipRect(visible)
        painter.translate(origin)
        context = QAbstractTextDocumentLayout.PaintContext()
        context.clip = visible.translated(-origin)  # skips paragraphs out of view
        if self.has_selection():
            highlight = QAbstractTextDocumentLayout.Selection()
            highlight.cursor = self._selection
            highlight.format.setBackground(QColor(SELECTION_COLOR))
            highlight.format.setForeground(QColor(FINAL_COLOR))
            context.selections = [highlight]
        self._document.documentLayout().draw(painter, context)

    def resizeEvent(self, event):
        grip = self._grip.sizeHint()
        self._grip.move(self.width() - grip.width(), self.height() - grip.height())
        right = self.width() - 5
        for button in (self._close, self._pin, self._larger, self._smaller, self._copy):
            button.move(right - button.width(), 4)
            right -= button.width() + 3
        latest_top = self.height() - grip.height() - self._latest.height() - 2
        self._latest.move(self.width() - 29, latest_top)
        self._scrollbar.setGeometry(self.width() - 20, 31, 8, latest_top - 35)
        self._content_changed()

    # --- mouse and keyboard ---------------------------------------------------

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if not self._is_over_text(event.position()):
            self.windowHandle().startSystemMove()  # leaves the selection alone
            return
        self.clear_selection()
        self.activateWindow()
        self._selection = QTextCursor(self._document)
        self._selection.setPosition(
            self._text_position(event.position(), Qt.HitTestAccuracy.FuzzyHit)
        )
        self._caret = self._selection.position()
        self._drag_point = event.position()
        self._selecting = True
        self._drag_scroll.start()

    def mouseMoveEvent(self, event):
        if self._selecting:
            self._drag_point = event.position()
            self._extend_selection()
            return
        over_text = self._is_over_text(event.position())
        self.setCursor(
            Qt.CursorShape.IBeamCursor if over_text else Qt.CursorShape.SizeAllCursor
        )

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._selecting:
            self._end_drag()
            if not self.has_selection():
                self.clear_selection()

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._is_over_text(event.position()):
            self.activateWindow()  # so that Ctrl+C works
            self.select_all()

    def keyPressEvent(self, event):
        bar = self._scrollbar
        arrows = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
        if event.key() in arrows and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._move_selection_end(event.key())
        elif event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif event.key() == Qt.Key.Key_Escape:
            self.clear_selection()
        elif event.key() == Qt.Key.Key_PageUp:
            bar.setValue(bar.value() - bar.pageStep())
        elif event.key() == Qt.Key.Key_PageDown:
            bar.setValue(bar.value() + bar.pageStep())
        elif event.key() == Qt.Key.Key_Home:
            bar.setValue(0)
        elif event.key() == Qt.Key.Key_End:
            self.scroll_to_latest()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        # The mouse release may never arrive if another app takes over mid-drag.
        # Opening the right-click menu does not count.
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self._end_drag()
        super().focusOutEvent(event)

    def closeEvent(self, event):
        # Covers the close button and Alt+F4. The app decides, because it may ask
        # about saving first. Never hold up Windows when it is shutting down.
        if not QApplication.instance().isSavingSession():
            event.ignore()
            self.close_requested.emit()

    def contextMenuEvent(self, event):
        self.menu_requested.emit(event.globalPos())
