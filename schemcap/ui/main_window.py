"""Main application window."""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QRectF, QSettings, QSize, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QFont,
    QImage,
    QKeySequence,
    QPageSize,
    QPainter,
    QPdfWriter,
)
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core import fileio
from ..core.document import Document
from ..core.model import Schematic
from ..core.netlist import build_circuit, check
from ..core.refdes import annotate
from ..core.symbol_edit import blank_symbol
from ..core.symbols import SymbolError, SymbolLibrary, is_builtin_file, write_editable_copy
from ..core.writers import TemplateError, writers
from . import userlib
from .items import ComponentItem, JunctionItem, NoteItem, WireItem
from .notes import NoteDialog
from .palette import SID_ROLE, SymbolPalette
from .properties import PropertyDialog, PropertyPanel
from .scene import NOTE, PLACE, SELECT, WIRE, SchematicScene
from .symbol_editor import SymbolEditor
from .view import SchematicView

APP_NAME = "Schematic Capture"
FILE_FILTER = f"Schematics (*{fileio.EXTENSION});;All files (*)"
AUTOSAVE_MS = 30_000
MAX_RECENT = 8


def recovery_path() -> Path:
    base = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation) or Path.home() / ".schemcap")
    base.mkdir(parents=True, exist_ok=True)
    return base / f"recovery{fileio.EXTENSION}"


class DirectivesPanel(QWidget):
    """Schematic title, simulation directives and model files."""

    def __init__(self, doc: Document, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.title = QLineEdit()
        self.models = QLineEdit()
        self.models.setPlaceholderText("models.lib; other.lib")
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(".op\n.ac dec 20 10 1Meg\n.tran 1u 10m")
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.TypeWriter)
        self.text.setFont(mono)
        form = QFormLayout()
        form.addRow("Title", self.title)
        form.addRow("Model files", self.models)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addLayout(form)
        lay.addWidget(QLabel("Analysis directives (passed to the netlist as typed):"))
        lay.addWidget(self.text, 1)
        self._timer = QTimer(self, singleShot=True, interval=700)
        self._timer.timeout.connect(self._apply)
        self.text.textChanged.connect(self._timer.start)
        self.title.editingFinished.connect(self._apply)
        self.models.editingFinished.connect(self._apply)
        self._loading = False
        doc.subscribe(self.load)
        self.load()

    def load(self) -> None:
        if self._timer.isActive():
            return
        sch = self.doc.schematic
        self._loading = True
        if not self.title.hasFocus():
            self.title.setText(sch.title)
        if not self.models.hasFocus():
            self.models.setText("; ".join(sch.model_files))
        if not self.text.hasFocus() and self.text.toPlainText() != sch.directives:
            self.text.setPlainText(sch.directives)
        self._loading = False

    def _apply(self) -> None:
        if self._loading:
            return
        title = self.title.text().strip() or "Untitled"
        models = [m.strip() for m in self.models.text().split(";") if m.strip()]
        text = self.text.toPlainText()

        def fn(s: Schematic) -> None:
            s.title, s.model_files, s.directives = title, models, text

        self.doc.edit("Edit directives", fn)


class MainWindow(QMainWindow):
    def __init__(self, library: SymbolLibrary, path: str | None = None, *, offer_recovery: bool = True):
        super().__init__()
        self.library = library
        self.doc = Document(library)
        self.settings = QSettings("schemcap", "schemcap")
        self.scene = SchematicScene(self.doc, self)
        self.view = SchematicView(self.scene, self)
        self.setCentralWidget(self.view)
        self.resize(1400, 900)

        self.palette = SymbolPalette(library)
        self.palette.symbolChosen.connect(self._choose_symbol)
        self.props = PropertyPanel(self.doc)
        self.directives = DirectivesPanel(self.doc)
        self.issues = QListWidget()
        self.issues.itemActivated.connect(self._goto_issue)
        self.issues.itemDoubleClicked.connect(self._goto_issue)

        self._add_dock("Symbols", self.palette, Qt.LeftDockWidgetArea)
        self.props_dock = self._add_dock("Properties", self.props, Qt.RightDockWidgetArea)
        self._prop_dialog: PropertyDialog | None = None
        self._add_dock("Simulation", self.directives, Qt.RightDockWidgetArea)
        self.issues_dock = self._add_dock("Checks", self.issues, Qt.BottomDockWidgetArea)
        self.issues_dock.hide()

        self._build_actions()
        self.scene.selectionIdsChanged.connect(self._selection_changed)
        self.scene.editRequested.connect(self._edit_component)
        self.scene.noteRequested.connect(self._add_note_at)
        self.scene.noteEditRequested.connect(self._edit_note)
        self.scene.statusMessage.connect(lambda m: self.statusBar().showMessage(m))
        self.scene.modeChanged.connect(self._mode_changed)
        self.doc.subscribe(self._doc_changed)
        self.scene.set_mode(SELECT)
        self.act_edit_note.setEnabled(False)

        self._autosave = QTimer(self, interval=AUTOSAVE_MS)
        self._autosave.timeout.connect(self._write_recovery)
        self._autosave.start()

        if library.errors:
            QTimer.singleShot(0, lambda: QMessageBox.warning(
                self, APP_NAME, "Some symbol files could not be loaded:\n\n" + "\n".join(library.errors)))
        if path:
            self.open_path(path)
        elif offer_recovery:
            QTimer.singleShot(0, self._offer_recovery)
        self._doc_changed()

    # -- setup ------------------------------------------------------------------------
    def _add_dock(self, title: str, widget: QWidget, area) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName(title)
        dock.setWidget(widget)
        self.addDockWidget(area, dock)
        return dock

    def _action(self, text, slot, shortcut=None, tip=None, checkable=False) -> QAction:
        act = QAction(text, self)
        if shortcut:
            if isinstance(shortcut, (list, tuple)):
                act.setShortcuts([QKeySequence(s) for s in shortcut])
            else:
                act.setShortcut(QKeySequence(shortcut))
        if tip:
            act.setStatusTip(tip)
        act.setCheckable(checkable)
        act.triggered.connect(slot)
        self.addAction(act)
        return act

    def _build_actions(self) -> None:
        a = self._action
        self.act_new = a("&New", self.new_file, QKeySequence.New)
        self.act_open = a("&Open…", self.open_file, QKeySequence.Open)
        self.act_save = a("&Save", self.save_file, QKeySequence.Save)
        self.act_save_as = a("Save &As…", self.save_file_as, QKeySequence.SaveAs)
        self.act_export_svg = a("Export Image as S&VG…", lambda: self.export_image("svg"))
        self.act_export_pdf = a("Export Image as &PDF…", lambda: self.export_image("pdf"))
        self.act_export_png = a("Export Image as PN&G…", lambda: self.export_image("png"))
        self.act_quit = a("&Quit", self.close, QKeySequence.Quit)

        self.act_undo = a("&Undo", self.doc.undo, QKeySequence.Undo)
        self.act_redo = a("&Redo", self.doc.redo, [QKeySequence.Redo, "Ctrl+Y"])
        self.act_cut = a("Cu&t", self._cut, QKeySequence.Cut)
        self.act_copy = a("&Copy", self.scene.copy_selection, QKeySequence.Copy)
        self.act_paste = a("&Paste", lambda: self.scene.paste(), QKeySequence.Paste)
        self.act_dup = a("&Duplicate", self.scene.duplicate, "Ctrl+D")
        self.act_delete = a("De&lete", self.scene.delete_selection, [QKeySequence.Delete, "Backspace"])
        self.act_select_all = a("Select &All", self.scene.select_all, QKeySequence.SelectAll)
        self.act_rotate = a("&Rotate", self.scene.rotate, "R", "Rotate 90° clockwise")
        self.act_mirror = a("&Mirror", self.scene.mirror, "X", "Mirror left-right")
        self.act_annotate = a("A&nnotate", self.annotate, None, "Renumber parts top to bottom, left to right")

        self.act_select = a("&Select", lambda: self.scene.set_mode(SELECT), None, checkable=True)
        self.act_wire = a("&Wire", self.scene.start_wire, "W", "Draw wires", checkable=True)
        self.act_note = a("&Text Comment", self.scene.start_note, "T",
                          "Click on the schematic to add a text comment", checkable=True)
        self.act_edit_note = a("Edit Te&xt…", self.edit_selected_note, None, "Change the selected text comment")
        self.act_escape = a("Cancel", self.scene.cancel, "Esc")
        self.act_ground = a("Place &Ground", lambda: self._choose_symbol("ground"), "G")
        self.act_label = a("Place Net &Label", lambda: self._choose_symbol("netlabel"), "L")
        self.act_resistor = a("Place Resistor", lambda: self._choose_symbol("resistor"), "Shift+R")
        self.act_capacitor = a("Place Capacitor", lambda: self._choose_symbol("capacitor"), "C")

        self.act_zoom_in = a("Zoom &In", lambda: self.view.zoom_by(1.25), [QKeySequence.ZoomIn, "="])
        self.act_zoom_out = a("Zoom &Out", lambda: self.view.zoom_by(0.8), QKeySequence.ZoomOut)
        self.act_fit = a("&Fit All", self.view.fit_all, "F")

        self.act_check = a("Run &Checks", self.run_checks, "F7")
        self.act_show_netlist = a("Show &Netlist…", self.show_netlist, "F8")
        self.export_actions = []
        for w in writers():
            self.export_actions.append(a(f"Export {w.name}…", lambda _=False, wid=w.id: self.export_netlist(wid)))

        mb = self.menuBar()
        m = mb.addMenu("&File")
        for act in (self.act_new, self.act_open):
            m.addAction(act)
        self.recent_menu = m.addMenu("Open &Recent")
        m.addSeparator()
        m.addActions([self.act_save, self.act_save_as])
        m.addSeparator()
        m.addActions(self.export_actions)
        m.addActions([self.act_export_svg, self.act_export_pdf, self.act_export_png])
        m.addSeparator()
        m.addAction(self.act_quit)

        m = mb.addMenu("&Edit")
        m.addActions([self.act_undo, self.act_redo])
        m.addSeparator()
        m.addActions([self.act_cut, self.act_copy, self.act_paste, self.act_dup, self.act_delete])
        m.addSeparator()
        m.addActions([self.act_select_all, self.act_rotate, self.act_mirror, self.act_annotate, self.act_edit_note])

        m = mb.addMenu("&Place")
        m.addActions([self.act_select, self.act_wire, self.act_note, self.act_ground, self.act_label, self.act_resistor,
                      self.act_capacitor])

        m = mb.addMenu("&View")
        m.addActions([self.act_zoom_in, self.act_zoom_out, self.act_fit])
        m.addSeparator()
        for dock in self.findChildren(QDockWidget):
            m.addAction(dock.toggleViewAction())

        m = mb.addMenu("&Netlist")
        m.addActions([self.act_check, self.act_show_netlist])
        m.addSeparator()
        m.addActions(self.export_actions)

        self.act_sym_new = a("&New Symbol…", self.new_symbol, None, "Draw a new symbol in the symbol editor")
        self.act_sym_editor = a("&Edit Symbol…", self.edit_symbol, None,
                                "Open a symbol in the symbol editor (built-in symbols are saved as a new copy)")
        self.act_sym_copy = a("New Symbol from Copy (JSON)…", self.new_symbol_from_copy, None,
                              "Copy a symbol to your symbol folder and open its JSON file to edit")
        self.act_sym_edit = a("Edit Symbol &File (JSON)…", self.edit_symbol_file, None,
                              "Open one of your own symbol files in your text editor")
        self.act_sym_reload = a("&Reload Symbols", self.reload_library, "F5",
                                "Re-read the symbol folders after editing symbol files")
        self.act_sym_open_dir = a("&Open Symbol Folder", self.open_symbol_folder)
        self.act_sym_add_dir = a("&Add Symbol Folder…", self.add_symbol_folder)
        self.act_sym_remove_dir = a("Re&move Symbol Folder…", self.remove_symbol_folder)
        m = mb.addMenu("&Library")
        m.addActions([self.act_sym_new, self.act_sym_editor])
        m.addSeparator()
        m.addActions([self.act_sym_copy, self.act_sym_edit, self.act_sym_reload])
        m.addSeparator()
        m.addActions([self.act_sym_open_dir, self.act_sym_add_dir, self.act_sym_remove_dir])

        m = mb.addMenu("&Help")
        m.addAction(self._action("&Keyboard Shortcuts", self.show_shortcuts, "F1"))
        m.addAction(self._action("&About", self.show_about))

        tb = self.addToolBar("Main")
        tb.setObjectName("Main")
        tb.setIconSize(QSize(18, 18))
        tb.addActions([self.act_new, self.act_open, self.act_save])
        tb.addSeparator()
        tb.addActions([self.act_undo, self.act_redo])
        tb.addSeparator()
        tb.addActions([self.act_select, self.act_wire, self.act_note, self.act_rotate, self.act_mirror, self.act_delete])
        tb.addSeparator()
        tb.addActions([self.act_fit, self.act_check, self.act_show_netlist])
        self._update_recent_menu()

    # -- state updates ---------------------------------------------------------------------
    def _doc_changed(self) -> None:
        self.act_undo.setEnabled(self.doc.can_undo)
        self.act_redo.setEnabled(self.doc.can_redo)
        self.act_undo.setText(f"&Undo {self.doc.undo_text}".strip())
        self.act_redo.setText(f"&Redo {self.doc.redo_text}".strip())
        name = Path(self.doc.path).name if self.doc.path else "Untitled"
        self.setWindowTitle(f"{name}[*] — {APP_NAME}")
        self.setWindowModified(self.doc.dirty)

    def _mode_changed(self, mode: str) -> None:
        self.act_select.setChecked(mode == SELECT)
        self.act_wire.setChecked(mode == WIRE)
        self.act_note.setChecked(mode == NOTE)
        cursor = {WIRE: Qt.CrossCursor, PLACE: Qt.CrossCursor, NOTE: Qt.IBeamCursor}.get(mode, Qt.ArrowCursor)
        self.view.viewport().setCursor(cursor)

    def _selection_changed(self) -> None:
        comps, _, notes = self.scene.selected_ids()
        self.props.show_components(comps, notes)
        self.act_edit_note.setEnabled(len(notes) == 1)

    def _choose_symbol(self, sid: str) -> None:
        self.scene.start_place(sid)
        self.view.setFocus()

    def _edit_component(self, cid: str) -> None:
        """Double-click: open the pop-up property editor for that part."""
        if self._prop_dialog is not None:
            self._prop_dialog.close()
        dlg = PropertyDialog(self.doc, cid, self)
        dlg.finished.connect(lambda *_: setattr(self, "_prop_dialog", None))
        self._prop_dialog = dlg
        dlg.show()
        dlg.panel.focus_first_field()

    # -- text comments ----------------------------------------------------------------------
    def _ask_note(self, title: str, text: str = "", size: int = 10) -> tuple[str, int] | None:
        """Show the comment dialog; returns (text, size), or None if cancelled."""
        dlg = NoteDialog(title, text, size, self)
        return dlg.values() if dlg.exec() else None

    def _add_note_at(self, x: int, y: int) -> None:
        result = self._ask_note("Add Text Comment", size=self._last_note_size)
        self.scene.set_mode(SELECT)
        if result:
            text, size = result
            if self.scene.place_note(text, x, y, size):
                self._last_note_size = size
        self.view.setFocus()

    def _edit_note(self, nid: str) -> None:
        note = self.doc.schematic.notes.get(nid)
        if note is None:
            return
        result = self._ask_note("Edit Text Comment", note.text, note.size)
        if result:
            self.scene.edit_note(nid, *result)
        self.view.setFocus()

    def edit_selected_note(self) -> None:
        _, _, notes = self.scene.selected_ids()
        if len(notes) == 1:
            self._edit_note(notes[0])

    _last_note_size = 10

    def _cut(self) -> None:
        if self.scene.copy_selection():
            self.scene.delete_selection()

    # -- files -----------------------------------------------------------------------------
    def _confirm_discard(self) -> bool:
        if not self.doc.dirty:
            return True
        btn = QMessageBox.question(
            self, APP_NAME, "Save changes to the current schematic?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if btn == QMessageBox.Save:
            return self.save_file()
        return btn == QMessageBox.Discard

    def new_file(self) -> None:
        if self._confirm_discard():
            self.doc.replace(Schematic())
            self.issues.clear()

    def open_file(self) -> None:
        if not self._confirm_discard():
            return
        start = str(Path(self.doc.path).parent) if self.doc.path else self.settings.value("lastDir", str(Path.home()))
        path, _ = QFileDialog.getOpenFileName(self, "Open schematic", start, FILE_FILTER)
        if path:
            self.open_path(path)

    def open_path(self, path: str) -> bool:
        try:
            sch, warnings = fileio.load(path, self.library)
        except (OSError, fileio.FileFormatError, ValueError, KeyError) as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not open {path}:\n\n{exc}")
            return False
        self.doc.replace(sch, path=path)
        self.palette.rebuild()
        self._remember(path)
        self.issues.clear()
        QTimer.singleShot(0, self.view.fit_all)
        if warnings:
            QMessageBox.information(self, APP_NAME, "\n".join(warnings))
        return True

    def save_file(self) -> bool:
        if not self.doc.path:
            return self.save_file_as()
        return self._save_to(self.doc.path)

    def save_file_as(self) -> bool:
        start = self.doc.path or str(Path(self.settings.value("lastDir", str(Path.home()))) / "untitled.schx")
        path, _ = QFileDialog.getSaveFileName(self, "Save schematic", start, FILE_FILTER)
        if not path:
            return False
        if not path.endswith(fileio.EXTENSION):
            path += fileio.EXTENSION
        return self._save_to(path)

    def _save_to(self, path: str) -> bool:
        try:
            fileio.save(self.doc.schematic, self.library, path)
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not save {path}:\n\n{exc}")
            return False
        self.doc.mark_saved(path)
        self._remember(path)
        self.statusBar().showMessage(f"Saved {path}", 4000)
        self._clear_recovery()
        return True

    def _remember(self, path: str) -> None:
        recent = [p for p in (self.settings.value("recent", []) or []) if p != path]
        recent.insert(0, path)
        self.settings.setValue("recent", recent[:MAX_RECENT])
        self.settings.setValue("lastDir", str(Path(path).parent))
        self._update_recent_menu()

    def _update_recent_menu(self) -> None:
        self.recent_menu.clear()
        recent = self.settings.value("recent", []) or []
        if isinstance(recent, str):
            recent = [recent]
        for p in recent:
            act = self.recent_menu.addAction(p)
            act.triggered.connect(lambda _=False, path=p: self._confirm_discard() and self.open_path(path))
        self.recent_menu.setEnabled(bool(recent))

    # -- symbol library ------------------------------------------------------------------------
    def _current_symbol_id(self) -> str | None:
        """The symbol picked in the palette, else the first selected part's."""
        item = self.palette.tree.currentItem()
        sid = item.data(0, SID_ROLE) if item else None
        if not sid:
            comps, _, _ = self.scene.selected_ids()
            if comps:
                sid = self.doc.schematic.components[comps[0]].symbol_id
        if sid and sid in self.library:
            sid = self.library.get(sid).base_id
        return sid if sid in self.library else None

    def _symbol_editor(self, data: dict, folder: Path) -> SymbolEditor:
        ids = {s.id for s in self.library if not s.is_kept_copy}
        cats = sorted({s.category for s in self.library if not s.is_kept_copy})
        return SymbolEditor(data, folder=folder, existing_ids=ids, categories=cats, parent=self)

    def _run_symbol_editor(self, editor: SymbolEditor) -> Path | None:
        if editor.exec() and editor.saved_path:
            self.reload_library()
            self.statusBar().showMessage(f"Saved {editor.saved_path}", 10000)
            return editor.saved_path
        return None

    def new_symbol(self) -> Path | None:
        n = 1
        while f"new_symbol{n}" in self.library:
            n += 1
        data = blank_symbol(f"new_symbol{n}")
        return self._run_symbol_editor(self._symbol_editor(data, userlib.default_symbol_dir()))

    def edit_symbol(self) -> Path | None:
        symbols = sorted((s for s in self.library if not s.is_kept_copy), key=lambda s: (s.category, s.name))
        labels = [f"{s.category} / {s.name}  [{s.id}]" for s in symbols]
        current = self._current_symbol_id()
        start = next((i for i, s in enumerate(symbols) if s.id == current), 0)
        label, ok = QInputDialog.getItem(self, "Edit Symbol", "Symbol:", labels, start, False)
        if not ok:
            return None
        sym = symbols[labels.index(label)]
        data = copy.deepcopy(sym.to_dict())
        path = self.library.paths.get(sym.id)
        if path is not None and not is_builtin_file(path):
            folder = path.parent
        else:  # built-in: edit a copy under a new id
            folder = userlib.default_symbol_dir()
            new_id, n = f"{sym.id}_custom", 2
            while new_id in self.library:
                new_id, n = f"{sym.id}_custom{n}", n + 1
            data.update(id=new_id, name=f"{sym.name} (custom)", category="Custom")
        return self._run_symbol_editor(self._symbol_editor(data, folder))

    def _open_in_editor(self, path: Path) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.information(self, APP_NAME, f"Open this file in a text editor to change it:\n\n{path}")

    def new_symbol_from_copy(self) -> Path | None:
        symbols = sorted((s for s in self.library if not s.is_kept_copy), key=lambda s: (s.category, s.name))
        labels = [f"{s.category} / {s.name}  [{s.id}]" for s in symbols]
        current = self._current_symbol_id()
        start = next((i for i, s in enumerate(symbols) if s.id == current), 0)
        label, ok = QInputDialog.getItem(self, "New Symbol from Copy", "Symbol to copy:", labels, start, False)
        if not ok:
            return None
        src = symbols[labels.index(label)]
        new_id = f"{src.id}_custom"
        n = 2
        while new_id in self.library:
            new_id, n = f"{src.id}_custom{n}", n + 1
        new_id, ok = QInputDialog.getText(self, "New Symbol from Copy", "Id for the new symbol:", text=new_id)
        if not ok or not new_id.strip():
            return None
        try:
            path = write_editable_copy(self.library, src.id, new_id.strip(), userlib.default_symbol_dir())
        except (SymbolError, OSError) as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return None
        self.reload_library()
        self.statusBar().showMessage(f"Wrote {path}. Edit it, save, then Library > Reload Symbols (F5).", 10000)
        self._open_in_editor(path)
        return path

    def edit_symbol_file(self) -> None:
        own = sorted((sid for sid, p in self.library.paths.items() if not is_builtin_file(p)),
                     key=lambda sid: self.library.get(sid).name)
        if not own:
            QMessageBox.information(self, APP_NAME, "You have no symbol files of your own yet. Use "
                                    "Library > New Symbol from Copy to make one.")
            return
        labels = [f"{self.library.get(sid).name}  [{sid}]" for sid in own]
        current = self._current_symbol_id()
        start = own.index(current) if current in own else 0
        label, ok = QInputDialog.getItem(self, "Edit Symbol File", "Symbol:", labels, start, False)
        if ok:
            self._open_in_editor(self.library.paths[own[labels.index(label)]])

    def reload_library(self) -> None:
        """Re-read every symbol folder. Parts already placed keep the symbol they were
        drawn with; new parts use the reloaded symbols."""
        fresh = userlib.load_library(self.settings)
        mapping: dict[str, str] = {}
        for sid in self.doc.used_symbol_ids():
            old = self.library.get(sid)
            if old.is_kept_copy:
                continue
            if sid not in fresh:
                fresh.add(old)
            elif fresh.get(sid).to_dict() != old.to_dict():
                mapping[sid] = fresh.keep_copy(old.to_dict())
        for sym in self.library:
            if sym.is_kept_copy and sym.id not in fresh:
                fresh.add(sym)
        self.library.replace_contents(fresh)
        self.doc.remap_symbols(mapping)
        self.palette.rebuild()
        self.scene.refresh()
        msg = f"Loaded {sum(1 for s in self.library if not s.is_kept_copy)} symbols."
        if mapping:
            msg += " Parts already placed keep their previous versions of: " + ", ".join(sorted(mapping)) + "."
        self.statusBar().showMessage(msg, 10000)
        if fresh.errors:
            QMessageBox.warning(self, APP_NAME, "Some symbol files could not be loaded:\n\n" + "\n".join(fresh.errors))

    def open_symbol_folder(self) -> None:
        folder = userlib.default_symbol_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        self.statusBar().showMessage(str(folder), 10000)

    def add_symbol_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add Symbol Folder", str(Path.home()))
        if not folder:
            return
        folders = userlib.extra_folders(self.settings)
        if Path(folder) not in folders:
            userlib.set_extra_folders(self.settings, [*folders, Path(folder)])
        self.reload_library()

    def remove_symbol_folder(self) -> None:
        folders = userlib.extra_folders(self.settings)
        if not folders:
            QMessageBox.information(self, APP_NAME, "No extra symbol folders have been added.")
            return
        label, ok = QInputDialog.getItem(self, "Remove Symbol Folder", "Folder:", [str(f) for f in folders], 0, False)
        if ok:
            userlib.set_extra_folders(self.settings, [f for f in folders if str(f) != label])
            self.reload_library()

    # -- autosave and recovery -----------------------------------------------------------
    def _write_recovery(self) -> None:
        if not self.doc.dirty:
            return
        try:
            fileio.save(self.doc.schematic, self.library, recovery_path())
        except OSError:
            pass

    def _clear_recovery(self) -> None:
        try:
            recovery_path().unlink(missing_ok=True)
        except OSError:
            pass

    def _offer_recovery(self) -> None:
        path = recovery_path()
        if not path.exists():
            return
        btn = QMessageBox.question(
            self, APP_NAME, "Unsaved work from a previous session was found. Restore it?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if btn == QMessageBox.Yes:
            try:
                sch, _ = fileio.load(path, self.library)
            except Exception as exc:  # noqa: BLE001 - any failure: report and move on
                QMessageBox.warning(self, APP_NAME, f"Could not restore: {exc}")
                return
            self.doc.replace(Schematic())
            self.doc.edit("Restore", lambda s: s.__dict__.update(sch.__dict__))
            QTimer.singleShot(0, self.view.fit_all)
        else:
            self._clear_recovery()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._confirm_discard():
            self._clear_recovery()
            event.accept()
        else:
            event.ignore()

    # -- schematic tools -----------------------------------------------------------------
    def annotate(self) -> None:
        changes = self.doc.edit("Annotate", lambda s: annotate(s, self.library))
        self.statusBar().showMessage(f"Annotate: {len(changes or {})} parts renumbered", 4000)

    def run_checks(self) -> list:
        issues = check(self.doc.schematic, self.library)
        self.issues.clear()
        for issue in issues:
            item = QListWidgetItem(("⛔ " if issue.severity == "error" else "⚠ ") + issue.message)
            item.setData(Qt.UserRole, (issue.location, issue.item_ids))
            self.issues.addItem(item)
        if not issues:
            self.issues.addItem("✓ No problems found.")
        self.issues_dock.show()
        self.issues_dock.raise_()
        return issues

    def _goto_issue(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if not data:
            return
        loc, ids = data
        if ids:
            self.scene.select_ids([i for i in ids if i in self.doc.schematic.components])
        if loc:
            self.view.centerOn(loc[0], loc[1])

    def _netlist_text(self, writer_id: str) -> str | None:
        from ..core.writers import get_writer

        try:
            return get_writer(writer_id).write(build_circuit(self.doc.schematic, self.library))
        except TemplateError as exc:
            QMessageBox.critical(self, APP_NAME, f"Netlist error: {exc}")
            return None

    def _checks_ok_for_export(self) -> bool:
        issues = self.run_checks()
        errors = [i for i in issues if i.severity == "error"]
        if not errors:
            return True
        btn = QMessageBox.warning(
            self, APP_NAME, f"The checks found {len(errors)} error(s). Export anyway?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return btn == QMessageBox.Yes

    def export_netlist(self, writer_id: str) -> None:
        from ..core.writers import get_writer

        writer = get_writer(writer_id)
        if not self._checks_ok_for_export():
            return
        text = self._netlist_text(writer_id)
        if text is None:
            return
        base = Path(self.doc.path).with_suffix(writer.file_extension) if self.doc.path else Path(
            self.settings.value("lastDir", str(Path.home()))) / f"netlist{writer.file_extension}"
        path, _ = QFileDialog.getSaveFileName(self, f"Export {writer.name}", str(base),
                                              f"{writer.name} (*{writer.file_extension});;All files (*)")
        if not path:
            return
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not write {path}:\n\n{exc}")
            return
        self.statusBar().showMessage(f"Wrote {path}", 5000)

    def show_netlist(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Netlist preview")
        dlg.resize(700, 500)
        lay = QVBoxLayout(dlg)
        tabs_text = {}
        from PySide6.QtWidgets import QTabWidget

        tabs = QTabWidget()
        for w in writers():
            text = self._netlist_text(w.id)
            if text is None:
                return
            edit = QPlainTextEdit(text)
            edit.setReadOnly(True)
            mono = QFont("Monospace")
            mono.setStyleHint(QFont.TypeWriter)
            edit.setFont(mono)
            tabs.addTab(edit, w.name)
            tabs_text[w.id] = text
        lay.addWidget(tabs)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        dlg.exec()

    def export_image(self, kind: str) -> None:
        base = Path(self.doc.path).with_suffix(f".{kind}") if self.doc.path else Path.home() / f"schematic.{kind}"
        path, _ = QFileDialog.getSaveFileName(self, f"Export {kind.upper()}", str(base), f"*.{kind}")
        if not path:
            return
        if not Path(path).suffix:
            path += f".{kind}"
        if self.render_image(path, kind):
            self.statusBar().showMessage(f"Wrote {path}", 5000)
        else:
            QMessageBox.warning(self, APP_NAME, f"Could not write {path}.")

    #: Pixels per scene unit in PNG export (one grid step is 10 units, so 40 px).
    PNG_SCALE = 4
    #: Longest side of an exported PNG, in pixels; larger drawings are scaled down to fit.
    PNG_MAX_SIDE = 16000

    def render_image(self, path: str, kind: str) -> bool:
        """Write the drawing to ``path`` as ``svg``, ``pdf`` or ``png``. Returns False if writing failed."""
        self.scene.clearSelection()
        rect = QRectF()
        for it in self.scene.items():
            if isinstance(it, (ComponentItem, WireItem, JunctionItem, NoteItem)):
                rect = rect.united(it.sceneBoundingRect())
        rect = rect.adjusted(-20, -20, 20, 20) if not rect.isNull() else QRectF(0, 0, 100, 100)
        if kind == "png":
            scale = min(self.PNG_SCALE, self.PNG_MAX_SIDE / max(rect.width(), rect.height()))
            img = QImage(max(1, round(rect.width() * scale)), max(1, round(rect.height() * scale)),
                         QImage.Format_ARGB32)
            img.fill(QColor(Qt.white))
            img.setText("Title", self.doc.schematic.title)
            painter = QPainter(img)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)
            self.scene.render(painter, QRectF(img.rect()), rect)
            painter.end()
            return img.save(path, "PNG")
        if kind == "svg":
            gen = QSvgGenerator()
            gen.setFileName(path)
            gen.setSize(rect.size().toSize() * 2)
            gen.setViewBox(QRectF(0, 0, rect.width() * 2, rect.height() * 2))
            gen.setTitle(self.doc.schematic.title)
            painter = QPainter(gen)
        else:
            gen = QPdfWriter(path)
            gen.setPageSize(QPageSize(QPageSize.Letter))
            gen.setTitle(self.doc.schematic.title)
            painter = QPainter(gen)
        painter.setRenderHint(QPainter.Antialiasing)
        self.scene.render(painter, QRectF(), rect)
        return painter.end()

    # -- help -----------------------------------------------------------------------------
    def show_shortcuts(self) -> None:
        QMessageBox.information(self, "Keyboard shortcuts", (
            "Click a palette entry, or drag it onto the canvas, to place a part.\n\n"
            "W  draw wire (click to bend, end on a pin or wire; Space flips the corner)\n"
            "T  text comment (click where it goes; double-click a comment to change it)\n"
            "R  rotate    X  mirror    Del  delete\n"
            "G  ground    L  net label    Shift+R  resistor    C  capacitor\n"
            "Esc  stop the current tool / clear selection\n"
            "Ctrl+Z / Ctrl+Y  undo / redo\n"
            "Ctrl+C / Ctrl+V / Ctrl+D  copy / paste / duplicate\n"
            "Double-click a part to edit its properties\n"
            "Mouse wheel zoom, middle-drag pan, F fit all\n"
            "F7 run checks, F8 show netlist"))

    def show_about(self) -> None:
        QMessageBox.about(self, APP_NAME, (
            f"<b>{APP_NAME}</b> {__version__}<br>Schematic capture front end with SPICE and JSON netlist output."
            "<br><br>Licensed under the GNU General Public License v3."))
