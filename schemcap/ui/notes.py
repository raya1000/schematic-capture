"""The dialog for writing or changing a text comment on the schematic."""

from __future__ import annotations

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
)

from ..core.model import Note


class NoteDialog(QDialog):
    """Multi-line text and a text size. Ctrl+Enter accepts."""

    def __init__(self, title: str, text: str = "", size: int = 10, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(420, 240)
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText("Comment text (several lines are fine)")
        self.size_box = QSpinBox()
        self.size_box.setRange(Note.MIN_SIZE, Note.MAX_SIZE)
        self.size_box.setValue(size)
        self.size_box.setToolTip("Text height in schematic units. Part labels are 9; one grid step is 10.")
        form = QFormLayout()
        form.addRow("Text size", self.size_box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.accept)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(self.edit, 1)
        lay.addLayout(form)
        hint = QLabel("Ctrl+Enter to finish. Clearing the text deletes the comment.") if text else QLabel(
            "Ctrl+Enter to finish.")
        hint.setStyleSheet("color: gray")
        lay.addWidget(hint)
        lay.addWidget(buttons)
        self.edit.setFocus()
        cursor = self.edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.edit.setTextCursor(cursor)

    def values(self) -> tuple[str, int]:
        return self.edit.toPlainText(), self.size_box.value()
