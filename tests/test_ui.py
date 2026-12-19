"""End-to-end editor tests driving the real Qt widgets (offscreen)."""

import json

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QPointF, QStandardPaths, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit  # noqa: E402

from schemcap.core.netlist import build_circuit  # noqa: E402
from schemcap.core.writers import get_writer  # noqa: E402
from schemcap.ui.main_window import MainWindow  # noqa: E402
from schemcap.ui.scene import PLACE, SELECT, WIRE  # noqa: E402

QStandardPaths.setTestModeEnabled(True)


@pytest.fixture
def win(qtbot, lib):
    w = MainWindow(lib, offer_recovery=False)
    w._autosave.stop()
    w.resize(1200, 800)
    w.show()
    qtbot.waitExposed(w)
    w.view.resetTransform()
    w.view.scale(2, 2)
    w.view.centerOn(0, 0)
    yield w
    w.doc.mark_saved()
    w.close()
    w.deleteLater()
    qtbot.wait(1)


def _send(win, kind, scene_xy, button=Qt.LeftButton, buttons=None, mods=Qt.NoModifier):
    vp = win.view.viewport()
    local = QPointF(win.view.mapFromScene(QPointF(*scene_xy)))
    glob = QPointF(vp.mapToGlobal(local.toPoint()))
    if buttons is None:
        buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else button
    ev = QMouseEvent(kind, local, glob, button if kind != QEvent.MouseMove else Qt.NoButton, buttons, mods)
    QApplication.sendEvent(vp, ev)


def click(win, xy, button=Qt.LeftButton, mods=Qt.NoModifier):
    _send(win, QEvent.MouseMove, xy, buttons=Qt.NoButton)
    _send(win, QEvent.MouseButtonPress, xy, button, mods=mods)
    _send(win, QEvent.MouseButtonRelease, xy, button, mods=mods)


def drag(win, a, b):
    _send(win, QEvent.MouseMove, a, buttons=Qt.NoButton)
    _send(win, QEvent.MouseButtonPress, a)
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    _send(win, QEvent.MouseMove, mid, buttons=Qt.LeftButton)
    _send(win, QEvent.MouseMove, b, buttons=Qt.LeftButton)
    _send(win, QEvent.MouseButtonRelease, b)


def comps(win, symbol=None):
    return [c for c in win.doc.schematic.components.values() if symbol is None or c.symbol_id == symbol]


def test_place_parts_from_palette_and_keep_placing(win):
    win.palette.symbolChosen.emit("resistor")
    assert win.scene.mode == PLACE
    click(win, (0, 0))
    click(win, (100, 0))
    assert [c.refdes for c in comps(win)] == ["R1", "R2"]
    assert {(c.x, c.y) for c in comps(win)} == {(0, 0), (100, 0)}
    win.act_escape.trigger()
    assert win.scene.mode == SELECT


def test_place_snaps_and_rotates_ghost(win):
    win.scene.start_place("capacitor")
    win.act_rotate.trigger()
    click(win, (43, 17))
    (c,) = comps(win)
    assert (c.x, c.y, c.rotation) == (40, 20, 90)


def test_build_rc_filter_by_mouse_and_export_spice(win):
    s = win.scene
    s.start_place("vdc")
    click(win, (0, 0))          # V1 pins (0,-40),(0,40)
    s.start_place("resistor")
    win.act_rotate.trigger()
    click(win, (60, -40))       # R1 pins (90,-40),(30,-40)
    s.start_place("capacitor")
    click(win, (120, 0))        # C1 pins (120,-30),(120,30)
    s.start_place("ground")
    click(win, (0, 80))
    click(win, (120, 80))
    win.act_escape.trigger()

    # wires: click a pin end in select mode starts a wire; ending on a pin finishes it
    click(win, (0, -40))
    assert s.mode == WIRE
    click(win, (30, -40))
    click(win, (90, -40))
    click(win, (120, -40))
    click(win, (120, -30))      # ends on C1 pin: wire finished, still in wire mode
    click(win, (0, 40))
    click(win, (0, 80))
    click(win, (120, 30))
    click(win, (120, 80))
    win.act_escape.trigger()

    sch = win.doc.schematic
    circuit = build_circuit(sch, win.library)
    text = get_writer("spice").write(circuit)
    assert "R1 N002 N001 1k" in text
    assert "C1 N002 0 100n" in text
    assert "V1 N001 0 DC 5" in text

    win.act_undo.trigger()  # removes last wire
    assert "C1 N002 N003 100n" in get_writer("spice").write(build_circuit(win.doc.schematic, win.library))
    win.act_redo.trigger()
    assert win.doc.schematic.to_dict() == sch.to_dict()


def test_drag_moves_part_and_stretches_wire(win):
    s = win.scene
    s.start_place("resistor")
    click(win, (0, 0))
    win.act_escape.trigger()
    click(win, (0, 30))
    click(win, (0, 100))
    click(win, (50, 100))
    win.act_escape.trigger()
    win.act_escape.trigger()
    drag(win, (0, 0), (40, 0))
    (r,) = comps(win)
    assert (r.x, r.y) == (40, 0)
    wire_ends = {p for w in win.doc.schematic.wires.values() for p in (w.a, w.b)}
    assert (40, 30) in wire_ends
    win.act_undo.trigger()
    assert (comps(win)[0].x, comps(win)[0].y) == (0, 0)


def test_rubber_band_select_and_delete(win):
    s = win.scene
    s.start_place("resistor")
    for x in (0, 100, 300):
        click(win, (x, 0))
    win.act_escape.trigger()
    drag(win, (-50, -60), (150, 60))
    assert len(s.selected_ids()[0]) == 2
    win.act_delete.trigger()
    assert [c.refdes for c in comps(win)] == ["R3"]


def test_property_panel_edits_value_and_refdes(win, qtbot):
    s = win.scene
    s.start_place("resistor")
    click(win, (0, 0))
    win.act_escape.trigger()
    _send(win, QEvent.MouseButtonDblClick, (0, 0))
    panel = win.props
    value = panel._fields["value"]
    assert isinstance(value, QLineEdit) and value.text() == "1k"
    value.setText("4.7k")
    value.editingFinished.emit()
    assert comps(win)[0].props["value"] == "4.7k"
    panel._refdes.setText("RLOAD1")
    panel._refdes.editingFinished.emit()
    assert comps(win)[0].refdes == "RLOAD1"
    win.act_undo.trigger()
    win.act_undo.trigger()
    assert (comps(win)[0].refdes, comps(win)[0].props["value"]) == ("R1", "1k")


def test_property_panel_choice_field(win):
    win.scene.start_place("switch")
    click(win, (0, 0))
    win.act_escape.trigger()
    win.scene.select_ids([comps(win)[0].id])
    box = win.props._fields["state"]
    assert isinstance(box, QComboBox)
    box.setCurrentText("open")
    assert comps(win)[0].props["state"] == "open"


def test_property_panel_show_checkbox(win):
    win.scene.start_place("bpf")
    click(win, (0, 0))
    win.act_escape.trigger()
    win.scene.select_ids([comps(win)[0].id])
    assert isinstance(win.props._fields["type"], QComboBox)
    order, f0 = win.props._show["order"], win.props._show["f0"]
    assert not order.isChecked() and f0.isChecked()
    order.click()
    f0.click()
    c = comps(win)[0]
    assert c.shown == {"order": True, "f0": False}
    item = win.scene._comp_items[c.id]
    assert "order=3" in item._lines and not any(t.startswith("f0=") for t in item._lines)
    order.click()  # back to the symbol's default: the override goes away
    assert comps(win)[0].shown == {"f0": False}
    for _ in range(3):
        win.act_undo.trigger()
    assert comps(win)[0].shown == {} and win.props._show["f0"].isChecked()


def test_double_click_opens_property_dialog(win, qtbot):
    win.scene.start_place("lpf")
    click(win, (0, 0))
    win.act_escape.trigger()
    _send(win, QEvent.MouseButtonDblClick, (0, 0))
    dlg = win._prop_dialog
    assert dlg is not None and dlg.isVisible()
    f0 = dlg.panel._fields["f0"]
    f0.setText("2.4G")
    f0.editingFinished.emit()
    dlg.panel._show["order"].click()
    c = comps(win)[0]
    assert c.props["f0"] == "2.4G" and c.shown == {"order": True}
    assert win.props._fields["f0"].text() == "2.4G"  # the docked panel follows
    win.act_undo.trigger()
    win.act_undo.trigger()
    win.act_undo.trigger()  # undo the placement: the dialog closes itself
    assert win._prop_dialog is None and not comps(win)


def test_copy_paste_and_annotate(win):
    win.scene.start_place("resistor")
    click(win, (200, 0))
    click(win, (0, 0))
    win.act_escape.trigger()
    win.scene.select_all()
    win.act_copy.trigger()
    win.act_paste.trigger()
    assert sorted(c.refdes for c in comps(win)) == ["R1", "R2", "R3", "R4"]
    win.annotate()
    by_pos = sorted(comps(win), key=lambda c: (c.y, c.x))
    assert [c.refdes for c in by_pos] == ["R1", "R2", "R3", "R4"]


def test_save_open_and_export(win, tmp_path):
    win.scene.start_place("resistor")
    click(win, (0, 0))
    win.act_escape.trigger()
    path = tmp_path / "t.schx"
    assert win._save_to(str(path))
    assert not win.doc.dirty
    assert json.loads(path.read_text())["components"][0]["refdes"] == "R1"
    win.doc.edit("clear", lambda s: s.components.clear())
    win.doc.mark_saved()
    assert win.open_path(str(path))
    assert [c.refdes for c in comps(win)] == ["R1"]
    svg = tmp_path / "t.svg"
    win.render_image(str(svg), "svg")
    assert "<svg" in svg.read_text()
    pdf = tmp_path / "t.pdf"
    win.render_image(str(pdf), "pdf")
    assert pdf.read_bytes().startswith(b"%PDF")
    png = tmp_path / "t.png"
    assert win.render_image(str(png), "png")
    assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_png_export_draws_on_white(win, tmp_path):
    from PySide6.QtGui import QImage

    win.scene.start_place("resistor")
    click(win, (0, 0))
    win.act_escape.trigger()
    png = tmp_path / "r.png"
    assert win.render_image(str(png), "png")
    img = QImage(str(png))
    assert not img.isNull()
    assert img.width() >= 100 and img.height() >= 100
    assert img.pixelColor(0, 0).name() == "#ffffff"
    colors = {img.pixelColor(x, y).name() for x in range(0, img.width(), 3) for y in range(0, img.height(), 3)}
    assert len(colors) > 1, "the resistor should be drawn"


def test_checks_panel_lists_problems(win):
    win.scene.start_place("resistor")
    click(win, (0, 0))
    win.act_escape.trigger()
    issues = win.run_checks()
    assert any("No ground" in i.message for i in issues)
    assert win.issues.count() == len(issues)


def test_wire_space_flips_corner(win, qtbot):
    win.act_wire.trigger()
    click(win, (0, 0))
    qtbot.keyClick(win.view.viewport(), Qt.Key_Space)
    click(win, (50, 50))
    win.act_escape.trigger()
    pts = {p for w in win.doc.schematic.wires.values() for p in (w.a, w.b)}
    assert (0, 50) in pts and (50, 0) not in pts


def test_cli_netlist(lib, tmp_path, capsys):
    from schemcap import cli
    from schemcap.core import fileio

    from .circuits import rc_lowpass

    path = tmp_path / "rc.schx"
    fileio.save(rc_lowpass(lib), lib, path)
    assert cli.main([str(path)]) == 0
    assert "R1 OUT IN 1k" in capsys.readouterr().out
    assert cli.main([str(path), "--check"]) == 0
    out = tmp_path / "rc.json"
    assert cli.main([str(path), "-f", "json", "-o", str(out)]) == 0
    assert json.loads(out.read_text())["format"] == "schemcap-circuit"


def test_point_conversion_sanity(win):
    p = win.view.mapFromScene(QPointF(0, 0))
    assert isinstance(p, QPoint)


def test_custom_symbol_reload_keeps_placed_parts(qtbot, tmp_path, monkeypatch):
    from schemcap.core import edits, fileio
    from schemcap.core.symbols import load_builtin_library
    from schemcap.ui import userlib

    monkeypatch.setattr(userlib, "default_symbol_dir", lambda: tmp_path / "symbols")
    monkeypatch.setattr(userlib, "extra_folders", lambda settings: [])
    w = MainWindow(load_builtin_library(), offer_recovery=False)
    w._autosave.stop()
    monkeypatch.setattr("schemcap.ui.main_window.QInputDialog.getItem",
                        lambda *a, **k: (next(x for x in a[3] if "[resistor]" in x), True))
    monkeypatch.setattr("schemcap.ui.main_window.QInputDialog.getText", lambda *a, **k: ("myres", True))
    monkeypatch.setattr(w, "_open_in_editor", lambda path: None)
    path = w.new_symbol_from_copy()
    assert path == tmp_path / "symbols" / "myres.json" and "myres" in w.library
    assert any(s.id == "myres" for s in w.library.categories()["Custom"])

    w.doc.edit("place", lambda s: edits.place_component(s, w.library, "myres", 0, 0))
    before = w.library.get("myres").graphics

    data = json.loads(path.read_text())
    data["graphics"].append({"type": "circle", "center": [0, 0], "r": 3, "fill": True})
    path.write_text(json.dumps(data))
    w.reload_library()

    (comp,) = w.doc.schematic.components.values()
    assert comp.symbol_id.startswith("myres@")
    assert w.library.get(comp.symbol_id).graphics == before       # placed part unchanged
    assert len(w.library.get("myres").graphics) == len(before) + 1  # new parts get the edit
    w.doc.undo()
    w.doc.redo()
    assert next(iter(w.doc.schematic.components.values())).symbol_id == comp.symbol_id

    out = tmp_path / "c.schx"
    fileio.save(w.doc.schematic, w.library, out)
    loaded, _ = fileio.load(out, load_builtin_library([tmp_path / "symbols"]))
    assert next(iter(loaded.components.values())).symbol_id == comp.symbol_id
    w.doc.mark_saved()
    w.close()
    w.deleteLater()


# -- text comments ---------------------------------------------------------------
def notes(win):
    return list(win.doc.schematic.notes.values())


def test_place_edit_move_and_delete_text_comment(win, monkeypatch):
    answers = [("Bias network\nkeep short", 12)]
    monkeypatch.setattr(win, "_ask_note", lambda *a, **k: answers.pop(0))
    win.act_note.trigger()
    assert win.scene.mode == "note" and win.act_note.isChecked()
    click(win, (41, 58))
    (n,) = notes(win)
    assert (n.text, n.size, n.x, n.y) == ("Bias network\nkeep short", 12, 40, 60)
    assert win.scene.mode == SELECT
    assert win.scene.selected_ids() == ([], [], [n.id])
    assert win.props.title.text() == "Text comment"
    item = win.scene.note_item(n.id)
    assert item.text_rect().height() > 2 * 12 * 0.9

    # double-click changes it
    answers.append(("Bias network", 20))
    _send(win, QEvent.MouseButtonDblClick, (45, 65))
    (n,) = notes(win)
    assert (n.text, n.size) == ("Bias network", 20)

    # drag moves it; undo puts it back
    win.scene.clearSelection()
    drag(win, (42, 62), (92, 82))
    (n,) = notes(win)
    assert (n.x, n.y) == (90, 80)
    win.act_undo.trigger()
    assert (notes(win)[0].x, notes(win)[0].y) == (40, 60)

    # copy/paste and delete
    win.scene.select_ids(note_ids=[n.id])
    win.act_copy.trigger()
    win.act_paste.trigger()
    assert len(notes(win)) == 2
    win.act_select_all.trigger()
    win.act_delete.trigger()
    assert not notes(win)


def test_cancelled_text_comment_adds_nothing(win, monkeypatch):
    monkeypatch.setattr(win, "_ask_note", lambda *a, **k: None)
    win.act_note.trigger()
    click(win, (0, 0))
    assert not notes(win) and not win.doc.can_undo
    assert win.scene.mode == SELECT


def test_text_comment_is_exported(win, tmp_path):
    win.scene.place_note("Only text", 0, 0, 10)
    out = tmp_path / "n.svg"
    assert win.render_image(str(out), "svg")
    assert "Only text" in out.read_text(encoding="utf-8")
