"""Editing operations on a schematic.

Each function mutates the schematic it is given. The UI wraps them in
``Document.edit`` so they become undoable; tests call them directly.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from typing import Any

from .geometry import Point, normalize_rotation, point_on_segment
from .model import Component, Note, Schematic, SymbolSource, Wire, clamp_note_size, new_id
from .refdes import next_refdes


# -- placing ------------------------------------------------------------------
def new_component(sch: Schematic, symbols: SymbolSource, symbol_id: str, x: int, y: int,
                  rotation: int = 0, mirror: bool = False) -> Component:
    """Create a component with default properties and the next free refdes."""
    sym = symbols.get(symbol_id)
    refdes = next_refdes(sch, sym.ref_prefix) if sym.is_element else ""
    return Component(symbol_id=symbol_id, x=x, y=y, rotation=normalize_rotation(rotation),
                     mirror=mirror, refdes=refdes, props=sym.default_props())


def place_component(sch: Schematic, symbols: SymbolSource, symbol_id: str, x: int, y: int,
                    rotation: int = 0, mirror: bool = False) -> Component:
    return sch.add_component(new_component(sch, symbols, symbol_id, x, y, rotation, mirror))


def add_wire_path(sch: Schematic, points: Iterable[Point], symbols: SymbolSource | None = None) -> list[Wire]:
    """Add a polyline as straight segments; zero-length pieces are skipped."""
    pts = list(points)
    added = []
    for a, b in itertools.pairwise(pts):
        w = sch.add_wire(Wire(a[0], a[1], b[0], b[1]))
        if w:
            added.append(w)
    merge_collinear(sch, symbols)
    return added


def merge_collinear(sch: Schematic, symbols: SymbolSource | None = None) -> None:
    """Join wire segments that continue each other in a straight line at a
    point where nothing else connects. Keeps the drawing tidy after edits."""
    changed = True
    while changed:
        changed = False
        ends: dict[Point, list[Wire]] = {}
        for w in sch.wires.values():
            ends.setdefault(w.a, []).append(w)
            ends.setdefault(w.b, []).append(w)
        pins = _all_pin_points(sch, symbols)
        for p, ws in ends.items():
            if len(ws) != 2 or p in pins:
                continue
            if any(point_on_segment(p, o.a, o.b, interior_only=True) for o in sch.wires.values()):
                continue
            w1, w2 = ws
            q1 = w1.b if w1.a == p else w1.a
            q2 = w2.b if w2.a == p else w2.a
            if (q1[0] - p[0]) * (q2[1] - p[1]) - (q1[1] - p[1]) * (q2[0] - p[0]) != 0:
                continue  # not collinear
            if (q1[0] - p[0]) * (q2[0] - p[0]) + (q1[1] - p[1]) * (q2[1] - p[1]) >= 0:
                continue  # folds back on itself
            del sch.wires[w2.id]
            w1.x1, w1.y1, w1.x2, w1.y2 = q1[0], q1[1], q2[0], q2[1]
            changed = True
            break


def _all_pin_points(sch: Schematic, symbols: SymbolSource | None) -> set[Point]:
    pts: set[Point] = set()
    if symbols is None:
        return pts
    for c in sch.components.values():
        pts.update(c.pin_positions(symbols.get(c.symbol_id)).values())
    return pts


# -- text comments ---------------------------------------------------------------
def place_note(sch: Schematic, text: str, x: int, y: int, size: int = 10) -> Note | None:
    """Add a text comment. Blank text adds nothing and returns None."""
    if not text.strip():
        return None
    return sch.add_note(Note(text=text.rstrip(), x=x, y=y, size=clamp_note_size(size)))


def set_note(sch: Schematic, note_id: str, *, text: str | None = None, size: int | None = None) -> None:
    """Change a comment's text or size. Setting blank text deletes the comment."""
    n = sch.notes[note_id]
    if text is not None:
        if not text.strip():
            del sch.notes[note_id]
            return
        n.text = text.rstrip()
    if size is not None:
        n.size = clamp_note_size(size)


# -- moving -----------------------------------------------------------------
def _move_wire_ends(sch: Schematic, moves: dict[Point, Point], skip: set[str]) -> None:
    for w in sch.wires.values():
        if w.id in skip:
            continue
        if w.a in moves:
            w.x1, w.y1 = moves[w.a]
        if w.b in moves:
            w.x2, w.y2 = moves[w.b]


def move_items(sch: Schematic, symbols: SymbolSource, comp_ids: Iterable[str], wire_ids: Iterable[str],
               dx: int, dy: int, *, stretch: bool = True, note_ids: Iterable[str] = ()) -> None:
    """Move components, wires and text comments. Wires attached to moved pins or
    moved wire ends stretch to follow (rubber-banding) unless ``stretch`` is False."""
    comp_ids, wire_ids = set(comp_ids), set(wire_ids)
    if dx == 0 and dy == 0:
        return
    for nid in set(note_ids):
        sch.notes[nid].x += dx
        sch.notes[nid].y += dy
    moves: dict[Point, Point] = {}
    for cid in comp_ids:
        c = sch.components[cid]
        for pos in c.pin_positions(symbols.get(c.symbol_id)).values():
            moves[pos] = (pos[0] + dx, pos[1] + dy)
    for wid in wire_ids:
        w = sch.wires[wid]
        for pos in (w.a, w.b):
            moves[pos] = (pos[0] + dx, pos[1] + dy)
    for cid in comp_ids:
        c = sch.components[cid]
        c.x += dx
        c.y += dy
    for wid in wire_ids:
        w = sch.wires[wid]
        w.x1 += dx
        w.y1 += dy
        w.x2 += dx
        w.y2 += dy
    if stretch:
        _move_wire_ends(sch, moves, skip=wire_ids)
        for wid in [w.id for w in sch.wires.values() if w.is_degenerate]:
            del sch.wires[wid]


def _reorient(sch: Schematic, symbols: SymbolSource, comp_ids: Iterable[str], fn) -> None:
    for cid in comp_ids:
        c = sch.components[cid]
        sym = symbols.get(c.symbol_id)
        old = c.pin_positions(sym)
        fn(c)
        new = c.pin_positions(sym)
        _move_wire_ends(sch, {old[n]: new[n] for n in old if old[n] != new[n]}, skip=set())
    for wid in [w.id for w in sch.wires.values() if w.is_degenerate]:
        del sch.wires[wid]


def rotate_components(sch: Schematic, symbols: SymbolSource, comp_ids: Iterable[str], degrees: int = 90) -> None:
    """Rotate each component about its own origin; attached wire ends follow."""

    def rot(c: Component) -> None:
        # rotating a mirrored part clockwise on screen means the opposite
        # direction in its own (mirrored) frame
        c.rotation = normalize_rotation(c.rotation + (-degrees if c.mirror else degrees))

    _reorient(sch, symbols, comp_ids, rot)


def mirror_components(sch: Schematic, symbols: SymbolSource, comp_ids: Iterable[str]) -> None:
    """Flip each component left-right on screen about its origin."""

    def flip(c: Component) -> None:
        c.mirror = not c.mirror
        # keep the flip horizontal on screen whatever the rotation
        if c.rotation in (90, 270):
            c.rotation = normalize_rotation(c.rotation + 180)

    _reorient(sch, symbols, comp_ids, flip)


# -- deleting -----------------------------------------------------------------
def delete_items(sch: Schematic, comp_ids: Iterable[str], wire_ids: Iterable[str],
                 note_ids: Iterable[str] = ()) -> None:
    for nid in note_ids:
        sch.notes.pop(nid, None)
    for cid in comp_ids:
        sch.components.pop(cid, None)
    for wid in wire_ids:
        sch.wires.pop(wid, None)


# -- properties -------------------------------------------------------------
def set_properties(sch: Schematic, comp_id: str, *, refdes: str | None = None,
                   props: dict[str, str] | None = None, shown: dict[str, bool] | None = None,
                   symbols: SymbolSource | None = None) -> None:
    """Set refdes and property values. ``shown`` maps property keys to whether
    they are drawn next to the symbol; with ``symbols`` given, an entry equal to
    the symbol's own default is dropped so the part follows the symbol again."""
    c = sch.components[comp_id]
    if refdes is not None:
        c.refdes = refdes.strip()
    if props:
        c.props.update({k: str(v) for k, v in props.items()})
    if shown:
        defaults = {p.key: p.show for p in symbols.get(c.symbol_id).props} if symbols else {}
        for k, v in shown.items():
            if defaults.get(k) == bool(v):
                c.shown.pop(k, None)
            else:
                c.shown[k] = bool(v)


# -- clipboard -----------------------------------------------------------------
def copy_items(sch: Schematic, comp_ids: Iterable[str], wire_ids: Iterable[str],
               note_ids: Iterable[str] = ()) -> dict[str, Any]:
    return {
        "format": "schemcap-clip",
        "components": [sch.components[i].to_dict() for i in comp_ids if i in sch.components],
        "wires": [sch.wires[i].to_dict() for i in wire_ids if i in sch.wires],
        "notes": [sch.notes[i].to_dict() for i in note_ids if i in sch.notes],
    }


def paste_items(sch: Schematic, symbols: SymbolSource, clip: dict[str, Any], dx: int, dy: int
                ) -> tuple[list[str], list[str], list[str]]:
    """Paste clipboard content offset by (dx, dy) with new ids and refdes.
    Returns the new (component ids, wire ids, note ids)."""
    new_comps, new_wires, new_notes = [], [], []
    reserved: set[str] = set()
    for cd in clip.get("components", []):
        c = Component.from_dict(cd)
        c.id = new_id()
        c.x += dx
        c.y += dy
        sym = symbols.get(c.symbol_id)
        if sym.is_element:
            c.refdes = next_refdes(sch, sym.ref_prefix, reserved)
            reserved.add(c.refdes)
        sch.add_component(c)
        new_comps.append(c.id)
    for wd in clip.get("wires", []):
        w = Wire.from_dict(wd)
        w.id = new_id()
        w.x1 += dx
        w.y1 += dy
        w.x2 += dx
        w.y2 += dy
        if sch.add_wire(w):
            new_wires.append(w.id)
    for nd in clip.get("notes", []):
        n = Note.from_dict(nd)
        n.id = new_id()
        n.x += dx
        n.y += dy
        sch.add_note(n)
        new_notes.append(n.id)
    return new_comps, new_wires, new_notes
