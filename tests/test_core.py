import copy
import json

import pytest

from schemcap.core import edits, fileio
from schemcap.core.document import Document
from schemcap.core.geometry import orient, orientation_matrix, point_on_segment, snap
from schemcap.core.model import Schematic
from schemcap.core.netlist import build_circuit, check, extract
from schemcap.core.refdes import annotate, next_refdes
from schemcap.core.values import parse_value
from schemcap.core.writers import get_writer, render_template

from .circuits import divider, rc_lowpass


# -- geometry -------------------------------------------------------------------
def test_snap():
    assert snap(14) == 10 and snap(15) == 20 and snap(-14) == -10


@pytest.mark.parametrize("rot,expected", [(0, (10, 0)), (90, (0, 10)), (180, (-10, 0)), (270, (0, -10))])
def test_orient_clockwise(rot, expected):
    assert orient(10, 0, rot) == expected


def test_mirror_then_rotate():
    assert orient(10, 0, 0, True) == (-10, 0)
    assert orient(10, 0, 90, True) == (0, -10)


def test_matrix_matches_orient():
    for rot in (0, 90, 180, 270):
        for m in (False, True):
            m11, m12, m21, m22 = orientation_matrix(rot, m)
            x, y = 7, 3
            assert (m11 * x + m21 * y, m12 * x + m22 * y) == orient(x, y, rot, m)


def test_point_on_segment():
    assert point_on_segment((5, 0), (0, 0), (10, 0), interior_only=True)
    assert not point_on_segment((0, 0), (0, 0), (10, 0), interior_only=True)
    assert not point_on_segment((5, 1), (0, 0), (10, 0))


# -- values ---------------------------------------------------------------------
@pytest.mark.parametrize("text,value", [
    ("1k", 1e3), ("4.7k", 4.7e3), ("100n", 100e-9), ("2.2Meg", 2.2e6), ("2.2MEG", 2.2e6),
    ("10m", 10e-3), ("1u", 1e-6), ("1µ", 1e-6), ("1e-6", 1e-6), ("3.3", 3.3), ("1kOhm", 1e3),
    ("10uF", 10e-6), ("4k7", 4.7e3), ("5V", 5.0), ("-2", -2.0), (".5", 0.5), ("1G", 1e9),
])
def test_parse_value(text, value):
    assert parse_value(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["", "abc", "1..2", "k1", "1 2"])
def test_parse_value_rejects(text):
    assert parse_value(text) is None


# -- library --------------------------------------------------------------------
def test_library_loads_all_symbols(lib):
    assert len(lib) >= 40
    assert {"Passives", "Sources", "Semiconductors", "RF", "S-Parameters", "Other", "Controlled sources"} <= set(lib.categories())


def test_every_spice_template_renders(lib):
    """Place each symbol alone and check its SPICE line(s) render."""
    for sym in lib:
        if not sym.is_element:
            continue
        sch = Schematic()
        edits.place_component(sch, lib, sym.id, 0, 0)
        for k, p in [(p.key, p) for p in sym.props]:
            if p.required and not sch.components[next(iter(sch.components))].props.get(k):
                sch.components[next(iter(sch.components))].props[k] = "x.s2p" if k == "file" else "1"
        text = get_writer("spice").write(build_circuit(sch, lib))
        if sym.netlist.get("spice") is None:
            assert "has no SPICE model" in text
        else:
            body = [ln for ln in text.splitlines() if not ln.startswith(("*", "."))]
            assert body, sym.id
            assert "{" not in text and "}" not in text, (sym.id, text)


# -- templates --------------------------------------------------------------------
def test_template_optional_parts():
    assert render_template("C1 a b {v}[ IC={ic}]", {"v": "1u", "ic": ""}) == "C1 a b 1u"
    assert render_template("C1 a b {v}[ IC={ic}]", {"v": "1u", "ic": "2"}) == "C1 a b 1u IC=2"
    assert render_template("A1 [[{a} {b}]] y[ X={x}]", {"a": "n1", "b": "n2", "x": ""}) == "A1 [n1 n2] y"


# -- nets and SPICE ---------------------------------------------------------------
def test_rc_lowpass_spice(lib):
    sch = rc_lowpass(lib)
    text = get_writer("spice").write(build_circuit(sch, lib))
    lines = text.splitlines()
    assert lines[0] == "* RC low-pass"
    assert "C1 OUT 0 100n" in lines
    assert "R1 OUT IN 1k" in lines
    assert "V1 IN 0 SIN(0 1 1k) AC 1" in lines
    assert lines[-2:] == [".ac dec 20 10 1Meg", ".end"]


def test_rc_lowpass_has_no_errors(lib):
    issues = check(rc_lowpass(lib), lib)
    assert [i for i in issues if i.severity == "error"] == []
    assert issues == [], [str(i) for i in issues]


def test_divider_pin_to_pin_and_label(lib):
    sch = divider(lib)
    circuit = build_circuit(sch, lib)
    els = {e.refdes: e for e in circuit.elements}
    assert els["R1"].net_of(2) == "MID" == els["R2"].net_of(1)
    assert els["V1"].net_of(2) == "0" == els["R2"].net_of(2)
    assert els["V1"].net_of(1) == els["R1"].net_of(1) == "N001"


def test_crossing_wires_do_not_connect(lib):
    sch = Schematic()
    edits.add_wire_path(sch, [(0, 0), (100, 0)])
    edits.add_wire_path(sch, [(50, -50), (50, 50)])
    conn = extract(sch, lib)
    assert len(conn.nets) == 2
    assert conn.junctions == []


def test_t_junction_connects_and_gets_dot(lib):
    sch = Schematic()
    edits.add_wire_path(sch, [(0, 0), (100, 0)])
    edits.add_wire_path(sch, [(50, 0), (50, 50)])
    conn = extract(sch, lib)
    assert len(conn.nets) == 1
    assert conn.junctions == [(50, 0)]


def test_wire_over_pin_does_not_connect(lib):
    sch = Schematic()
    r = edits.place_component(sch, lib, "resistor", 0, 0)  # pins (0,-30),(0,30)
    edits.add_wire_path(sch, [(-50, -30), (50, -30)])
    conn = extract(sch, lib)
    assert (r.id, 1) in conn.unconnected_pins


def test_net_names_are_stable(lib):
    sch = divider(lib)
    a = get_writer("spice").write(build_circuit(sch, lib))
    b = get_writer("spice").write(build_circuit(Schematic.from_dict(json.loads(json.dumps(sch.to_dict()))), lib))
    assert a == b


def test_json_writer(lib):
    data = json.loads(get_writer("json").write(build_circuit(rc_lowpass(lib), lib)))
    assert data["format"] == "schemcap-circuit"
    r1 = next(e for e in data["elements"] if e["refdes"] == "R1")
    assert r1["type"] == "resistor" and r1["props"]["value"] == "1k"
    assert [p["net"] for p in r1["pins"]] == ["OUT", "IN"]
    assert set(data["nets"]) == {"0", "IN", "OUT"}


def test_rf_parts_flagged_in_spice_but_kept_in_json(lib):
    sch = Schematic()
    edits.place_component(sch, lib, "microstrip", 0, 0)
    circuit = build_circuit(sch, lib)
    assert "TL1 (microstrip) has no SPICE model" in get_writer("spice").write(circuit)
    assert json.loads(get_writer("json").write(circuit))["elements"][0]["type"] == "microstrip"


def test_microstrip_parts_and_pinless_substrate(lib):
    from schemcap.core.symbols import SymbolDef, SymbolError

    ms_ids = ["msubstrate", "mcoupled", "mbend", "mmbend", "mstep", "mtee", "mcross", "mopen", "mrstub", "mgap"]
    for sid in ms_ids:
        sym = lib.get(sid)
        assert sym.category == "Microstrip" and sym.netlist == {}
        if sid != "msubstrate":
            assert sym.ref_prefix == "MS" and sym.default_props()["subst"] == "Subst1"
    assert [len(lib.get(s).pins) for s in ms_ids] == [0, 4, 2, 2, 2, 3, 4, 1, 1, 2]

    sch = Schematic()
    sub = edits.place_component(sch, lib, "msubstrate", 0, 0)
    tee = edits.place_component(sch, lib, "mtee", 100, 0)
    assert sub.refdes == "Subst1" and tee.refdes == "MS1"
    issues = check(sch, lib)
    assert not any("Subst1" in i.message for i in issues)  # nothing to connect, nothing to warn about
    data = json.loads(get_writer("json").write(build_circuit(sch, lib)))
    by_ref = {e["refdes"]: e for e in data["elements"]}
    assert by_ref["Subst1"]["pins"] == [] and by_ref["Subst1"]["props"]["er"] == "9.8"
    assert by_ref["MS1"]["props"]["subst"] == "Subst1" and len(by_ref["MS1"]["pins"]) == 3

    base = {"id": "x", "graphics": [], "props": [], "netlist": {}}
    with pytest.raises(SymbolError, match="at least one pin"):
        SymbolDef.from_dict({**base, "pins": []})
    with pytest.raises(SymbolError, match="cannot have pins"):
        SymbolDef.from_dict({**base, "pinless": True, "pins": [{"number": 1, "at": [0, 0]}]})
    with pytest.raises(SymbolError, match="only an element"):
        SymbolDef.from_dict({**base, "pinless": True, "kind": "label", "pins": []})


def test_switch_state_selects_line(lib):
    sch = Schematic()
    s = edits.place_component(sch, lib, "switch", 0, 0)
    assert "RS1 N001 N002 1m" in get_writer("spice").write(build_circuit(sch, lib))
    s.props["state"] = "open"
    assert "RS1 N001 N002 1G" in get_writer("spice").write(build_circuit(sch, lib))


# -- checks -----------------------------------------------------------------------
def test_checks_find_problems(lib):
    sch = Schematic()
    a = edits.place_component(sch, lib, "resistor", 0, 0)
    b = edits.place_component(sch, lib, "resistor", 100, 0)
    b.refdes = a.refdes
    a.props["value"] = "abc"
    msgs = [str(i) for i in check(sch, lib)]
    assert any("used more than once" in m for m in msgs)
    assert any("is not a number" in m for m in msgs)
    assert any("not connected" in m for m in msgs)
    assert any("No ground" in m for m in msgs)


# -- refdes -----------------------------------------------------------------------
def test_refdes_auto_numbering_keeps_gaps(lib):
    sch = Schematic()
    r1 = edits.place_component(sch, lib, "resistor", 0, 0)
    r2 = edits.place_component(sch, lib, "resistor", 0, 100)
    assert (r1.refdes, r2.refdes) == ("R1", "R2")
    edits.delete_items(sch, [r1.id], [])
    assert edits.place_component(sch, lib, "resistor", 0, 200).refdes == "R3"
    assert next_refdes(sch, "C") == "C1"
    assert edits.place_component(sch, lib, "ground", 0, 0).refdes == ""


def test_annotate_orders_top_to_bottom_left_to_right(lib):
    sch = Schematic()
    a = edits.place_component(sch, lib, "resistor", 200, 0)
    b = edits.place_component(sch, lib, "resistor", 0, 0)
    c = edits.place_component(sch, lib, "resistor", 0, 100)
    annotate(sch, lib)
    assert (b.refdes, a.refdes, c.refdes) == ("R1", "R2", "R3")


# -- editing ------------------------------------------------------------------------
def test_move_stretches_attached_wires(lib):
    sch = Schematic()
    r = edits.place_component(sch, lib, "resistor", 0, 0)
    (w,) = edits.add_wire_path(sch, [(0, 30), (0, 100)])
    edits.move_items(sch, lib, [r.id], [], 50, 0)
    assert (w.a, w.b) == ((50, 30), (0, 100))


def test_rotate_keeps_wires_attached(lib):
    sch = Schematic()
    r = edits.place_component(sch, lib, "resistor", 0, 0)
    (w,) = edits.add_wire_path(sch, [(0, 30), (0, 100)])
    edits.rotate_components(sch, lib, [r.id])
    assert r.rotation == 90
    assert w.a == r.pin_position(lib.get("resistor"), 2) == (-30, 0)
    assert not extract(sch, lib).unconnected_pins.issuperset({(r.id, 2)})


def test_mirror_is_horizontal_on_screen(lib):
    sch = Schematic()
    q = edits.place_component(sch, lib, "npn", 0, 0)
    sym = lib.get("npn")
    base_before = q.pin_position(sym, 2)
    edits.mirror_components(sch, lib, [q.id])
    assert q.pin_position(sym, 2) == (-base_before[0], base_before[1])
    edits.rotate_components(sch, lib, [q.id])
    edits.mirror_components(sch, lib, [q.id])
    # mirrored twice: same as just rotated
    q2 = edits.place_component(Schematic(), lib, "npn", 0, 0, rotation=90)
    assert q.pin_positions(sym) == q2.pin_positions(sym)


def test_collinear_wires_merge(lib):
    sch = Schematic()
    edits.add_wire_path(sch, [(0, 0), (50, 0)])
    edits.add_wire_path(sch, [(50, 0), (100, 0)])
    assert len(sch.wires) == 1
    (w,) = sch.wires.values()
    assert {w.a, w.b} == {(0, 0), (100, 0)}


def test_copy_paste_renumbers(lib):
    sch = rc_lowpass(lib)
    ids = [c.id for c in sch.components.values() if c.refdes == "R1"]
    clip = edits.copy_items(sch, ids, [])
    new, _, _ = edits.paste_items(sch, lib, clip, 0, 200)
    assert sch.components[new[0]].refdes == "R2"


def test_document_undo_redo_and_dirty(lib):
    doc = Document(lib)
    assert not doc.dirty
    doc.edit("Place R", lambda s: edits.place_component(s, lib, "resistor", 0, 0))
    assert doc.dirty and len(doc.schematic.components) == 1
    doc.undo()
    assert not doc.dirty and len(doc.schematic.components) == 0
    doc.redo()
    assert len(doc.schematic.components) == 1
    doc.mark_saved()
    assert not doc.dirty
    doc.edit("noop", lambda s: None)
    assert not doc.dirty and doc.undo_text == "Place R"


def test_document_edit_rolls_back_on_error(lib):
    doc = Document(lib)

    def bad(s):
        edits.place_component(s, lib, "resistor", 0, 0)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        doc.edit("bad", bad)
    assert doc.schematic.components == {} and not doc.can_undo


# -- files -------------------------------------------------------------------------
def test_save_load_round_trip(lib, tmp_path):
    sch = rc_lowpass(lib)
    path = tmp_path / "rc.schx"
    fileio.save(sch, lib, path)
    loaded, warnings = fileio.load(path, lib)
    assert warnings == []
    assert loaded.to_dict() == sch.to_dict()
    fileio.save(loaded, lib, tmp_path / "rc2.schx")
    assert path.read_text() == (tmp_path / "rc2.schx").read_text()


def test_load_uses_embedded_symbol_when_library_lacks_it(lib, tmp_path):
    from schemcap.core.symbols import SymbolLibrary

    sch = rc_lowpass(lib)
    text = fileio.dumps(sch, lib)
    empty = SymbolLibrary()
    loaded, warnings = fileio.loads(text, empty)
    assert len(loaded.components) == len(sch.components)
    assert warnings and "copy saved in the file" in warnings[0]


def test_load_rejects_other_files(lib):
    with pytest.raises(fileio.FileFormatError):
        fileio.loads('{"hello": 1}', lib)
    with pytest.raises(fileio.FileFormatError):
        fileio.loads('{"format": "schemcap-schematic", "version": 99}', lib)


@pytest.mark.parametrize("n", range(1, 9))
def test_sparameter_blocks(lib, n):
    sym = lib.get(f"sparam{n}")
    assert sym.category == "S-Parameters"
    assert [p.number for p in sym.pins] == list(range(1, n + 2))
    assert sym.pins[-1].name == "gnd"
    sch = Schematic()
    c = edits.place_component(sch, lib, sym.id, 0, 0)
    c.props["file"] = f"amp.s{n}p"
    data = json.loads(get_writer("json").write(build_circuit(sch, lib)))
    (el,) = data["elements"]
    assert el["type"] == f"sparam{n}" and len(el["pins"]) == n + 1
    assert el["props"]["file"] == f"amp.s{n}p"
    assert "has no SPICE model" in get_writer("spice").write(build_circuit(sch, lib))


@pytest.mark.parametrize("gid", ["and", "nand", "or", "nor", "xor", "xnor"])
@pytest.mark.parametrize("n", [2, 3, 4])
def test_logic_gates(lib, gid, n):
    sym = lib.get(f"{gid}{n}")
    assert sym.category == "Logic"
    assert [p.name for p in sym.pins] == [f"in{k}" for k in range(1, n + 1)] + ["out"]
    assert all(p.x % 10 == 0 and p.y % 10 == 0 for p in sym.pins)
    sch = Schematic()
    edits.place_component(sch, lib, sym.id, 0, 0)
    text = get_writer("spice").write(build_circuit(sch, lib))
    assert f"d_{gid}(" in text and "[" in text


@pytest.mark.parametrize("sid", ["inverter", "inverter_diff", "buffer", "schmitt_buffer", "schmitt_inverter", "dff", "srff", "jkff"])
def test_other_logic_symbols(lib, sid):
    sym = lib.get(sid)
    assert sym.category == "Logic"
    assert all(p.x % 10 == 0 and p.y % 10 == 0 for p in sym.pins)


# -- symbol versions kept by schematics ------------------------------------------
def _changed_library(sid="resistor"):
    from schemcap.core.symbols import SymbolDef, load_builtin_library

    lib2 = load_builtin_library()
    data = copy.deepcopy(lib2.get(sid).to_dict())
    data["graphics"].append({"type": "circle", "center": [0, 0], "r": 3, "fill": True})
    lib2.add(SymbolDef.from_dict(data))
    return lib2


def test_schematic_keeps_its_saved_symbol(lib, tmp_path):
    sch = Schematic()
    edits.place_component(sch, lib, "resistor", 0, 0)
    path = tmp_path / "a.schx"
    fileio.save(sch, lib, path)
    original = lib.get("resistor").graphics

    lib2 = _changed_library()
    loaded, warnings = fileio.load(path, lib2)
    (comp,) = loaded.components.values()
    assert comp.symbol_id.startswith("resistor@")
    assert lib2.get(comp.symbol_id).graphics == original
    assert any("keeps its saved versions" in w and "resistor" in w for w in warnings)
    assert all(s.id == s.base_id for syms in lib2.categories().values() for s in syms)  # copies hidden
    data = json.loads(get_writer("json").write(build_circuit(loaded, lib2)))
    assert data["elements"][0]["type"] == "resistor"

    # saved again and opened elsewhere, it is still the same copy under the same id
    fileio.save(loaded, lib2, path)
    lib3 = _changed_library()
    again, warnings = fileio.load(path, lib3)
    (comp3,) = again.components.values()
    assert comp3.symbol_id == comp.symbol_id and lib3.get(comp3.symbol_id).graphics == original
    assert any("resistor" in w for w in warnings)


def test_unchanged_symbols_load_quietly(lib, tmp_path):
    sch = Schematic()
    edits.place_component(sch, lib, "resistor", 0, 0)
    path = tmp_path / "a.schx"
    fileio.save(sch, lib, path)
    loaded, warnings = fileio.load(path, lib)
    assert warnings == [] and next(iter(loaded.components.values())).symbol_id == "resistor"


def test_write_editable_copy(lib, tmp_path):
    from schemcap.core.symbols import SymbolError, SymbolLibrary, write_editable_copy

    path = write_editable_copy(lib, "diode", "my_diode", tmp_path)
    mine = SymbolLibrary()
    mine.load_dir(tmp_path)
    sym = mine.get("my_diode")
    assert sym.category == "Custom" and sym.pins == lib.get("diode").pins
    assert mine.paths["my_diode"] == path
    with pytest.raises(SymbolError):
        write_editable_copy(lib, "diode", "resistor", tmp_path)
    with pytest.raises(SymbolError):
        write_editable_copy(lib, "diode", "bad id!", tmp_path)


# -- per-part "show" overrides ----------------------------------------------------
def test_shown_override_round_trip_and_defaults(lib):
    sch = Schematic()
    c = edits.place_component(sch, lib, "lpf", 0, 0)
    assert c.refdes == "X1" and c.to_dict().get("show") is None
    edits.set_properties(sch, c.id, shown={"order": True, "f0": False}, symbols=lib)
    assert c.shown == {"order": True, "f0": False}
    again = type(c).from_dict(json.loads(json.dumps(c.to_dict())))
    assert again.shown == c.shown
    edits.set_properties(sch, c.id, shown={"f0": True}, symbols=lib)
    assert c.shown == {"order": True}


def test_filter_blocks(lib):
    for sid, band in (("lpf", False), ("hpf", False), ("bpf", True), ("bsf", True)):
        sym = lib.get(sid)
        assert sym.category == "Filters" and [p.name for p in sym.pins] == ["in", "out"]
        keys = [p.key for p in sym.props]
        assert ("bw" in keys) == band and {"f0", "order", "type", "z0"} <= set(keys)


# -- text comments ---------------------------------------------------------------
def test_notes_edit_and_round_trip(lib, tmp_path):
    sch = rc_lowpass(lib)
    before = get_writer("spice").write(build_circuit(sch, lib))
    assert "notes" not in sch.to_dict()  # files without comments are unchanged
    n = edits.place_note(sch, "Corner at 1.6 kHz\nC1 is film  ", 100, -80, size=14)
    assert edits.place_note(sch, "   ", 0, 0) is None
    assert (n.text, n.size) == ("Corner at 1.6 kHz\nC1 is film", 14)
    edits.set_note(sch, n.id, size=500)
    assert n.size == 72
    edits.move_items(sch, lib, [], [], 10, 20, note_ids=[n.id])
    assert (n.x, n.y) == (110, -60)
    # comments never reach the netlist
    assert get_writer("spice").write(build_circuit(sch, lib)) == before
    assert not check(sch, lib) or all(n.id not in i.item_ids for i in check(sch, lib))

    path = tmp_path / "noted.schx"
    fileio.save(sch, lib, path)
    loaded, _ = fileio.load(path, lib)
    assert loaded.notes[n.id].to_dict() == n.to_dict()

    clip = edits.copy_items(sch, [], [], [n.id])
    _, _, (new_id,) = edits.paste_items(sch, lib, clip, 0, 100)
    assert new_id != n.id and sch.notes[new_id].y == n.y + 100
    edits.set_note(sch, new_id, text="")  # blank text deletes it
    assert new_id not in sch.notes
    edits.delete_items(sch, [], [], [n.id])
    assert not sch.notes


def test_note_undo(lib):
    doc = Document(lib)
    note = doc.edit("Add text", lambda s: edits.place_note(s, "hello", 0, 0))
    doc.edit("Edit text", lambda s: edits.set_note(s, note.id, text="hello world"))
    assert doc.schematic.notes[note.id].text == "hello world"
    doc.undo()
    assert doc.schematic.notes[note.id].text == "hello"
    doc.undo()
    assert not doc.schematic.notes
