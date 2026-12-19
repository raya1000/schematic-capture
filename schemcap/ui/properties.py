"""Property panel: reference designator, value and element parameters."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core import edits
from ..core.document import Document
from ..core.refdes import duplicate_refdes
from ..core.values import is_valid_value

BAD = "QLineEdit { background: #ffd9d6; }"


class PropertyPanel(QWidget):
    def __init__(self, doc: Document, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.comp_ids: list[str] = []
        self._fields: dict[str, QWidget] = {}
        self._show: dict[str, QCheckBox] = {}
        self._refdes: QLineEdit | None = None
        self._building = False

        self.title = QLabel("Nothing selected")
        self.title.setWordWrap(True)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #666;")
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form_host)
        scroll.setFrameShape(QScrollArea.NoFrame)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(self.title)
        lay.addWidget(self.hint)
        lay.addWidget(scroll, 1)
        doc.subscribe(self._doc_changed)

    # -- selection --------------------------------------------------------------------
    def show_components(self, comp_ids: list[str], note_ids: list[str] = ()) -> None:
        sch = self.doc.schematic
        comp_ids = [c for c in comp_ids if c in sch.components]
        self._note_count = sum(1 for n in note_ids if n in sch.notes)
        if comp_ids == self.comp_ids and self._fields:
            self._refresh_values()
            return
        self.comp_ids = comp_ids
        self._rebuild()

    def focus_first_field(self) -> None:
        target = self._fields.get("value") or self._refdes or next(iter(self._fields.values()), None)
        if target is not None:
            target.setFocus()
            if isinstance(target, QLineEdit):
                target.selectAll()

    def _clear_form(self) -> None:
        while self.form.rowCount():
            self.form.removeRow(0)
        self._fields = {}
        self._show = {}
        self._refdes = None

    def _rebuild(self) -> None:
        self._building = True
        self._clear_form()
        sch = self.doc.schematic
        comps = [sch.components[c] for c in self.comp_ids]
        if not comps:
            n = getattr(self, "_note_count", 0)
            if n:
                self.title.setText("Text comment" if n == 1 else f"{n} text comments")
                self.hint.setText("Double-click a comment, or use Edit > Edit Text, to change its text and size.")
            else:
                self.title.setText("Nothing selected")
                self.hint.setText("Select a part to edit it here, or double-click a part to open its editor.")
            self._building = False
            return
        symbol_ids = {c.symbol_id for c in comps}
        if len(symbol_ids) > 1:
            self.title.setText(f"{len(comps)} parts selected")
            self.hint.setText("Select parts of one type to edit them together.")
            self._building = False
            return
        sym = self.doc.library.get(comps[0].symbol_id)
        if len(comps) == 1:
            self.title.setText(f"{comps[0].refdes or sym.name}  ·  {sym.name}")
        else:
            self.title.setText(f"{len(comps)} × {sym.name}")
        self.hint.setText(sym.description)
        if sym.is_element:
            self._refdes = QLineEdit()
            self._refdes.setEnabled(len(comps) == 1)
            self._refdes.editingFinished.connect(self._apply_refdes)
            self.form.addRow("Reference", self._refdes)
        if sym.props and sym.kind != "label":
            note = QLabel("Tick a property to show its value on the schematic.")
            note.setWordWrap(True)
            note.setStyleSheet("color: #666;")
            self.form.addRow(note)
        for p in sym.props:
            label = p.label + (f" ({p.unit})" if p.unit else "")
            if p.choices:
                w = QComboBox()
                w.addItems(list(p.choices))
                w.currentTextChanged.connect(lambda text, key=p.key: self._apply(key, text))
            else:
                w = QLineEdit()
                w.setPlaceholderText(p.default)
                w.editingFinished.connect(lambda key=p.key, le=w: self._apply(key, le.text()))
                if p.numeric:
                    w.textChanged.connect(lambda text, le=w: self._validate(le, text))
                    w.setToolTip("Engineering notation: 4.7k, 100n, 2.2Meg, 1u")
            self._fields[p.key] = w
            if sym.kind == "label":
                self.form.addRow(label, w)
                continue
            # The tick box doubles as the row label: ticked = drawn on the schematic.
            show = QCheckBox(label)
            show.setToolTip("Ticked: show this value next to the symbol on the schematic")
            show.clicked.connect(lambda _=False, key=p.key, cb=show: self._apply_shown(key, cb.checkState() != Qt.Unchecked))
            self._show[p.key] = show
            self.form.addRow(show, w)
        self._building = False
        self._refresh_values()

    def _refresh_values(self) -> None:
        sch = self.doc.schematic
        comps = [sch.components[c] for c in self.comp_ids if c in sch.components]
        if not comps:
            return
        self._building = True
        sym = self.doc.library.get(comps[0].symbol_id)
        if self._refdes is not None and not self._refdes.hasFocus():
            self._refdes.setText(comps[0].refdes if len(comps) == 1 else "")
            dup = comps[0].refdes in duplicate_refdes(sch) if len(comps) == 1 else False
            self._refdes.setStyleSheet(BAD if dup else "")
            self._refdes.setToolTip("Used by another part" if dup else "")
        for p in sym.props:
            w = self._fields.get(p.key)
            if w is None or w.hasFocus():
                continue
            show = self._show.get(p.key)
            if show is not None:
                states = {c.is_shown(p) for c in comps}
                show.setTristate(len(states) > 1)
                show.setCheckState(Qt.PartiallyChecked if len(states) > 1 else
                                   Qt.Checked if states.pop() else Qt.Unchecked)
            values = {c.props.get(p.key, p.default) for c in comps}
            text = values.pop() if len(values) == 1 else ""
            if isinstance(w, QComboBox):
                w.setCurrentText(text)
            else:
                w.setText(text)
                if len(values) > 0:
                    w.setPlaceholderText("(mixed)")
        self._building = False

    def _validate(self, le: QLineEdit, text: str) -> None:
        le.setStyleSheet("" if not text.strip() or is_valid_value(text) else BAD)

    def _doc_changed(self) -> None:
        sch = self.doc.schematic
        alive = [c for c in self.comp_ids if c in sch.components]
        if alive != self.comp_ids:
            self.comp_ids = alive
            self._rebuild()
        else:
            self._refresh_values()

    # -- applying edits ---------------------------------------------------------------
    def _apply(self, key: str, value: str) -> None:
        if self._building or not self.comp_ids:
            return
        sch = self.doc.schematic
        ids = [c for c in self.comp_ids if c in sch.components and sch.components[c].props.get(key) != value]
        if not ids:
            return
        name = sch.components[ids[0]].refdes or "part"
        self.doc.edit(f"Edit {name} {key}", lambda s: [edits.set_properties(s, i, props={key: value}) for i in ids])

    def _apply_shown(self, key: str, on: bool) -> None:
        if self._building or not self.comp_ids:
            return
        sch = self.doc.schematic
        sym = self.doc.library.get(sch.components[self.comp_ids[0]].symbol_id)
        pdef = next(p for p in sym.props if p.key == key)
        ids = [c for c in self.comp_ids if c in sch.components and sch.components[c].is_shown(pdef) != on]
        if not ids:
            return
        self._show[key].setTristate(False)
        self._show[key].setChecked(on)
        name = sch.components[ids[0]].refdes or "part"
        verb = "Show" if on else "Hide"
        self.doc.edit(f"{verb} {name} {key}", lambda s: [
            edits.set_properties(s, i, shown={key: on}, symbols=self.doc.library) for i in ids])

    def _apply_refdes(self) -> None:
        if self._building or len(self.comp_ids) != 1 or self._refdes is None:
            return
        cid = self.comp_ids[0]
        new = self._refdes.text().strip()
        if new and new != self.doc.schematic.components[cid].refdes:
            self.doc.edit(f"Rename to {new}", lambda s: edits.set_properties(s, cid, refdes=new))
            self._rebuild()


class PropertyDialog(QDialog):
    """Pop-up editor for one part (opened by double-clicking it). Edits apply as
    they are made, each as its own undo step, exactly like the docked panel."""

    def __init__(self, doc: Document, comp_id: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Component Properties")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.doc = doc
        self.panel = PropertyPanel(doc, self)
        self.panel.show_components([comp_id])
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        lay = QVBoxLayout(self)
        lay.addWidget(self.panel, 1)
        lay.addWidget(buttons)
        self.resize(460, min(640, 160 + 34 * self.panel.form.rowCount()))
        doc.subscribe(self._doc_changed)

    def _doc_changed(self) -> None:
        if not self.panel.comp_ids:  # the part was deleted (or undone away)
            self.close()

    def done(self, result: int) -> None:
        # Commit a value still being typed before the dialog goes away.
        focus = self.focusWidget()
        if isinstance(focus, QLineEdit):
            focus.editingFinished.emit()
        self.doc.unsubscribe(self._doc_changed)
        self.doc.unsubscribe(self.panel._doc_changed)
        super().done(result)
