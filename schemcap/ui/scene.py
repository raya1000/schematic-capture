"""The schematic canvas: modes, mouse handling and syncing items to the model."""

from __future__ import annotations

import json

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QKeyEvent, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsScene, QGraphicsSceneMouseEvent

from ..core import edits
from ..core.document import Document
from ..core.geometry import Point, point_on_segment, snap_point
from ..core.model import Component, Schematic
from ..core.netlist import extract
from .items import ComponentItem, JunctionItem, NoteItem, WireItem, WirePreviewItem

CLIP_PREFIX = "schemcap-clip:"
PIN_PICK_RADIUS = 5

SELECT, PLACE, WIRE, NOTE = "select", "place", "wire", "note"


class SchematicScene(QGraphicsScene):
    modeChanged = Signal(str)
    statusMessage = Signal(str)
    editRequested = Signal(str)  # component id (double-click)
    noteRequested = Signal(int, int)  # place a text comment here (click in note mode)
    noteEditRequested = Signal(str)  # note id (double-click)
    selectionIdsChanged = Signal()

    def __init__(self, doc: Document, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.setSceneRect(QRectF(-4000, -3000, 8000, 6000))
        self._comp_items: dict[str, ComponentItem] = {}
        self._wire_items: dict[str, WireItem] = {}
        self._note_items: dict[str, NoteItem] = {}
        self._junctions: list[JunctionItem] = []
        self._wire_net: dict[str, int] = {}
        self.mode = SELECT
        # place mode
        self._ghost: ComponentItem | None = None
        self._place_symbol: str | None = None
        self._place_rot = 0
        self._place_mirror = False
        # wire mode
        self._wire_start: Point | None = None
        self._wire_horizontal_first = True
        self._preview = WirePreviewItem()
        self.addItem(self._preview)
        self._last_pos: Point = (0, 0)
        # dragging
        self._drag_origin: Point | None = None
        self._drag_delta: Point = (0, 0)
        doc.subscribe(self.refresh)
        self.selectionChanged.connect(self.selectionIdsChanged)
        self.refresh()

    # -- model -> items ------------------------------------------------------------
    @property
    def lib(self):
        return self.doc.library

    def refresh(self) -> None:
        self.render_schematic(self.doc.schematic)

    def render_schematic(self, sch: Schematic) -> None:
        conn = extract(sch, self.lib)
        open_pins: dict[str, set[int]] = {}
        for cid, pin in conn.unconnected_pins:
            open_pins.setdefault(cid, set()).add(pin)
        self._wire_net = {}
        for i, net in enumerate(conn.nets):
            for wid in net.wire_ids:
                self._wire_net[wid] = i

        for cid in list(self._comp_items):
            if cid not in sch.components:
                self.removeItem(self._comp_items.pop(cid))
        for cid, comp in sch.components.items():
            sym = self.lib.get(comp.symbol_id)
            item = self._comp_items.get(cid)
            if item is None:
                item = ComponentItem(comp, sym, open_pins.get(cid))
                self._comp_items[cid] = item
                self.addItem(item)
            else:
                item.update_from(comp, sym, open_pins.get(cid, set()))

        for wid in list(self._wire_items):
            if wid not in sch.wires:
                self.removeItem(self._wire_items.pop(wid))
        for wid, wire in sch.wires.items():
            item = self._wire_items.get(wid)
            if item is None:
                item = WireItem(wire)
                self._wire_items[wid] = item
                self.addItem(item)
            else:
                item.update_from(wire)

        for nid in list(self._note_items):
            if nid not in sch.notes:
                self.removeItem(self._note_items.pop(nid))
        for nid, note in sch.notes.items():
            item = self._note_items.get(nid)
            if item is None:
                item = NoteItem(note)
                self._note_items[nid] = item
                self.addItem(item)
            else:
                item.update_from(note)

        for j in self._junctions:
            self.removeItem(j)
        self._junctions = [JunctionItem(x, y) for x, y in conn.junctions]
        for j in self._junctions:
            self.addItem(j)

    # -- selection helpers -------------------------------------------------------------
    def selected_ids(self) -> tuple[list[str], list[str], list[str]]:
        """Selected (component ids, wire ids, text comment ids)."""
        comps, wires, notes = [], [], []
        for it in self.selectedItems():
            if isinstance(it, ComponentItem):
                comps.append(it.comp_id)
            elif isinstance(it, WireItem):
                wires.append(it.wire_id)
            elif isinstance(it, NoteItem):
                notes.append(it.note_id)
        return comps, wires, notes

    def select_ids(self, comp_ids=(), wire_ids=(), note_ids=()) -> None:
        self.clearSelection()
        for nid in note_ids:
            if nid in self._note_items:
                self._note_items[nid].setSelected(True)
        for cid in comp_ids:
            if cid in self._comp_items:
                self._comp_items[cid].setSelected(True)
        for wid in wire_ids:
            if wid in self._wire_items:
                self._wire_items[wid].setSelected(True)

    def component_item(self, cid: str) -> ComponentItem | None:
        return self._comp_items.get(cid)

    def note_item(self, nid: str) -> NoteItem | None:
        return self._note_items.get(nid)

    # -- modes -------------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        if mode != PLACE and self._ghost is not None:
            self.removeItem(self._ghost)
            self._ghost = None
            self._place_symbol = None
        if mode != WIRE:
            self._wire_start = None
            self._preview.set_points([])
        self.mode = mode
        self.modeChanged.emit(mode)
        hints = {
            SELECT: "Select: click or drag a box. Drag parts to move. Click a pin end to start a wire.",
            PLACE: "Place: click to drop. R rotate, X mirror, Esc to stop.",
            WIRE: "Wire: click to start and to add bends; end on a pin or wire. Space flips the corner. Esc stops.",
            NOTE: "Text: click where the comment should start. Esc to stop.",
        }
        self.statusMessage.emit(hints[mode])

    def start_place(self, symbol_id: str) -> None:
        self.set_mode(SELECT)
        self.clearSelection()
        self._place_symbol = symbol_id
        self._place_rot = 0
        self._place_mirror = False
        x, y = self._last_pos
        comp = Component(symbol_id=symbol_id, x=x, y=y)
        sym = self.lib.get(symbol_id)
        comp.props = sym.default_props()
        comp.refdes = edits.new_component(self.doc.schematic, self.lib, symbol_id, 0, 0).refdes
        self._ghost = ComponentItem(comp, sym, ghost=True)
        self._ghost.setZValue(20)
        self.addItem(self._ghost)
        self.set_mode(PLACE)

    def start_wire(self) -> None:
        self.set_mode(WIRE)

    def start_note(self) -> None:
        self.set_mode(SELECT)
        self.clearSelection()
        self.set_mode(NOTE)

    def place_note(self, text: str, x: int, y: int, size: int = 10) -> str | None:
        """Add a text comment as one undoable step and select it. Returns its id."""
        note = self.doc.edit("Add text", lambda s: edits.place_note(s, text, x, y, size))
        if note is None:
            return None
        self.select_ids(note_ids=[note.id])
        return note.id

    def edit_note(self, note_id: str, text: str, size: int) -> None:
        if note_id not in self.doc.schematic.notes:
            return
        self.doc.edit("Edit text", lambda s: edits.set_note(s, note_id, text=text, size=size))
        self.select_ids(note_ids=[note_id])

    def cancel(self) -> None:
        """Esc: finish the current wire, else leave the current mode, else clear selection."""
        if self.mode == WIRE and self._wire_start is not None:
            self._wire_start = None
            self._preview.set_points([])
            return
        if self.mode != SELECT:
            self.set_mode(SELECT)
            return
        self.clearSelection()

    def place_at(self, symbol_id: str, pos: QPointF) -> None:
        x, y = snap_point(pos.x(), pos.y())
        comp = self.doc.edit(
            f"Place {self.lib.get(symbol_id).name}",
            lambda s: edits.place_component(s, self.lib, symbol_id, x, y),
        )
        self.select_ids([comp.id])

    # -- commands on the selection ---------------------------------------------------
    def rotate(self) -> None:
        if self.mode == PLACE and self._ghost:
            self._place_rot = (self._place_rot + (-90 if self._place_mirror else 90)) % 360
            self._update_ghost()
            return
        comps, _, _ = self.selected_ids()
        if comps:
            self.doc.edit("Rotate", lambda s: edits.rotate_components(s, self.lib, comps))
            self.select_ids(comps)

    def mirror(self) -> None:
        if self.mode == PLACE and self._ghost:
            self._place_mirror = not self._place_mirror
            if self._place_rot in (90, 270):
                self._place_rot = (self._place_rot + 180) % 360
            self._update_ghost()
            return
        comps, _, _ = self.selected_ids()
        if comps:
            self.doc.edit("Mirror", lambda s: edits.mirror_components(s, self.lib, comps))
            self.select_ids(comps)

    def delete_selection(self) -> None:
        comps, wires, notes = self.selected_ids()
        if comps or wires or notes:
            self.doc.edit("Delete", lambda s: edits.delete_items(s, comps, wires, notes))

    def select_all(self) -> None:
        for it in [*self._comp_items.values(), *self._wire_items.values(), *self._note_items.values()]:
            it.setSelected(True)

    def copy_selection(self) -> bool:
        comps, wires, notes = self.selected_ids()
        if not comps and not wires and not notes:
            return False
        clip = edits.copy_items(self.doc.schematic, comps, wires, notes)
        # Plain text keeps clipboard ownership simple and lets parts be pasted
        # between two running editors.
        QApplication.clipboard().setText(CLIP_PREFIX + json.dumps(clip))
        return True

    def paste(self, offset: Point = (20, 20)) -> None:
        text = QApplication.clipboard().text()
        if not text.startswith(CLIP_PREFIX):
            return
        try:
            clip = json.loads(text[len(CLIP_PREFIX):])
        except ValueError:
            return
        result = self.doc.edit("Paste", lambda s: edits.paste_items(s, self.lib, clip, *offset))
        if result:
            self.select_ids(*result)

    def duplicate(self) -> None:
        if self.copy_selection():
            self.paste()

    # -- ghost --------------------------------------------------------------------------
    def _update_ghost(self) -> None:
        if not self._ghost:
            return
        c = self._ghost.comp
        c.x, c.y = self._last_pos
        c.rotation = self._place_rot
        c.mirror = self._place_mirror
        self._ghost.update_from(c, self._ghost.sym, set())

    # -- wire helpers ------------------------------------------------------------------
    def _wire_route(self, start: Point, end: Point) -> list[Point]:
        if start[0] == end[0] or start[1] == end[1]:
            return [start, end]
        corner = (end[0], start[1]) if self._wire_horizontal_first else (start[0], end[1])
        return [start, corner, end]

    def _is_connection_point(self, p: Point) -> bool:
        sch = self.doc.schematic
        for c in sch.components.values():
            if p in c.pin_positions(self.lib.get(c.symbol_id)).values():
                return True
        return any(point_on_segment(p, w.a, w.b) for w in sch.wires.values())

    def _pin_at(self, pos: QPointF) -> Point | None:
        """A pin end near ``pos`` (used to start wires from select mode)."""
        best, best_d = None, PIN_PICK_RADIUS ** 2
        for c in self.doc.schematic.components.values():
            for p in c.pin_positions(self.lib.get(c.symbol_id)).values():
                d = (p[0] - pos.x()) ** 2 + (p[1] - pos.y()) ** 2
                if d <= best_d:
                    best, best_d = p, d
        return best

    def _commit_wire_to(self, end: Point) -> None:
        start = self._wire_start
        if start is None or end == start:
            return
        pts = self._wire_route(start, end)
        ends_on_something = self._is_connection_point(end)
        self.doc.edit("Draw wire", lambda s: edits.add_wire_path(s, pts, self.lib))
        if ends_on_something:
            self._wire_start = None
            self._preview.set_points([])
        else:
            self._wire_start = end

    def flip_wire_corner(self) -> None:
        self._wire_horizontal_first = not self._wire_horizontal_first
        if self._wire_start is not None:
            self._preview.set_points(self._wire_route(self._wire_start, self._last_pos))

    # -- mouse ------------------------------------------------------------------------------
    def _top_item(self, pos: QPointF):
        for it in self.items(pos, Qt.IntersectsItemShape, Qt.DescendingOrder, QTransform()):
            if isinstance(it, (ComponentItem, WireItem, NoteItem)) and not getattr(it, "ghost", False):
                return it
        return None

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        pos = event.scenePos()
        snapped = snap_point(pos.x(), pos.y())
        self._last_pos = snapped
        if event.button() == Qt.RightButton:
            self.cancel()
            event.accept()
            return
        if event.button() != Qt.LeftButton:
            event.ignore()
            return

        if self.mode == PLACE and self._place_symbol:
            sid = self._place_symbol
            rot, mir = self._place_rot, self._place_mirror
            self.doc.edit(
                f"Place {self.lib.get(sid).name}",
                lambda s: edits.place_component(s, self.lib, sid, snapped[0], snapped[1], rot, mir),
            )
            self._ghost.comp.refdes = edits.new_component(self.doc.schematic, self.lib, sid, 0, 0).refdes
            self._update_ghost()
            event.accept()
            return

        if self.mode == NOTE:
            self.noteRequested.emit(*snapped)
            event.accept()
            return

        if self.mode == WIRE:
            if self._wire_start is None:
                self._wire_start = snapped
                self._preview.set_points([snapped, snapped])
            else:
                self._commit_wire_to(snapped)
            event.accept()
            return

        # SELECT mode
        pin = self._pin_at(pos)
        if pin is not None and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)):
            self.set_mode(WIRE)
            self._wire_start = pin
            self._preview.set_points([pin, pin])
            event.accept()
            return
        item = self._top_item(pos)
        if item is None:
            if not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)):
                self.clearSelection()
            event.ignore()  # lets the view start a rubber-band selection
            return
        if event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier):
            item.setSelected(not item.isSelected())
        elif not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        self._drag_origin = snapped
        self._drag_delta = (0, 0)
        event.accept()

    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        pos = event.scenePos()
        snapped = snap_point(pos.x(), pos.y())
        moved = snapped != self._last_pos
        self._last_pos = snapped
        if self.mode == PLACE:
            if moved:
                self._update_ghost()
            return
        if self.mode == WIRE:
            if self._wire_start is not None and moved:
                self._preview.set_points(self._wire_route(self._wire_start, snapped))
            return
        if self._drag_origin is not None and event.buttons() & Qt.LeftButton:
            delta = (snapped[0] - self._drag_origin[0], snapped[1] - self._drag_origin[1])
            if delta != self._drag_delta:
                self._drag_delta = delta
                comps, wires, notes = self.selected_ids()
                preview = self.doc.schematic.copy()
                edits.move_items(preview, self.lib, comps, wires, *delta, note_ids=notes)
                self.render_schematic(preview)
            return
        if not event.buttons():
            self._hover_highlight(pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._drag_origin is not None and event.button() == Qt.LeftButton:
            delta = self._drag_delta
            self._drag_origin = None
            self._drag_delta = (0, 0)
            if delta != (0, 0):
                comps, wires, notes = self.selected_ids()
                self.doc.edit("Move", lambda s: edits.move_items(s, self.lib, comps, wires, *delta, note_ids=notes))
                self.select_ids(comps, wires, notes)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self.mode == WIRE:
            self._wire_start = None
            self._preview.set_points([])
            event.accept()
            return
        item = self._top_item(event.scenePos())
        if isinstance(item, ComponentItem):
            self.clearSelection()
            item.setSelected(True)
            self.editRequested.emit(item.comp_id)
            event.accept()
            return
        if isinstance(item, NoteItem):
            self.clearSelection()
            item.setSelected(True)
            self.noteEditRequested.emit(item.note_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _hover_highlight(self, pos: QPointF) -> None:
        item = self._top_item(pos)
        net = self._wire_net.get(item.wire_id) if isinstance(item, WireItem) else None
        for wid, wi in self._wire_items.items():
            wi.set_highlight(net is not None and self._wire_net.get(wid) == net)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Space and self.mode == WIRE:
            self.flip_wire_corner()
            event.accept()
            return
        super().keyPressEvent(event)
