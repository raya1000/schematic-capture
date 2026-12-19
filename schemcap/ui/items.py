"""QGraphicsItems for components, wires and junction dots."""

from __future__ import annotations

import itertools

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsLineItem, QStyleOptionGraphicsItem

from ..core.geometry import orient
from ..core.model import Component, Note, Wire
from ..core.symbols import SymbolDef
from .render import (
    HIGHLIGHT_COLOR,
    LINE_WIDTH,
    PIN_OPEN_COLOR,
    SELECT_COLOR,
    SYMBOL_COLOR,
    TEXT_COLOR,
    TEXT_FONT,
    WIRE_COLOR,
    draw_symbol,
    draw_text,
    graphics_path,
    orientation_transform,
)


def label_lines(comp: Component, sym: SymbolDef) -> list[str]:
    lines: list[str] = []
    if sym.kind == "label":
        return [comp.props.get("net", "")]
    if sym.is_element and comp.refdes:
        lines.append(comp.refdes)
    if sym.tag:
        lines.append(sym.tag)
    for p in sym.props:
        if not comp.is_shown(p):
            continue
        val = comp.props.get(p.key, p.default)
        if not val:
            continue
        if p.key in ("value", "model"):
            lines.append(val)
        else:
            lines.append(f"{p.key}={val}")
    return lines


class ComponentItem(QGraphicsItem):
    kind = "component"

    def __init__(self, comp: Component, sym: SymbolDef, open_pins: set[int] | None = None, ghost: bool = False):
        super().__init__()
        self.ghost = ghost
        if not ghost:
            self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setAcceptHoverEvents(False)
        self.update_from(comp, sym, open_pins or set())

    @property
    def comp_id(self) -> str:
        return self.comp.id

    def update_from(self, comp: Component, sym: SymbolDef, open_pins: set[int]) -> None:
        self.prepareGeometryChange()
        self.comp = comp
        self.sym = sym
        self.open_pins = set(open_pins)
        self.setPos(comp.x, comp.y)
        tf = orientation_transform(comp.rotation, comp.mirror)
        self._body = tf.map(graphics_path(sym))
        self._shape = QPainterPath()
        self._shape.addRect(self._body.boundingRect().adjusted(-3, -3, 3, 3))
        self._lines = label_lines(comp, sym)
        self._label_rect = self._compute_label_rect()
        pins = QRectF()
        for p in sym.pins:
            x, y = orient(p.x, p.y, comp.rotation, comp.mirror)
            pins = pins.united(QRectF(x - 4, y - 4, 8, 8))
        self._bounds = self._body.boundingRect().adjusted(-4, -4, 4, 4).united(pins).united(self._label_rect)
        self.update()

    LABEL_GAP = 4.0

    def _label_layout(self) -> list[tuple[float, float, str, str]]:
        """Place label lines beside the drawn symbol, never on it.

        The symbol file's ``labelAt`` only says which side the labels go
        (after rotation and mirroring); the distance comes from the rotated
        drawing's bounding box, so labels clear the artwork in every
        orientation. Returns (x, centre y, anchor, text) per line.
        """
        if not self._lines:
            return []
        fm = QFontMetricsF(TEXT_FONT)
        step = fm.height()
        n = len(self._lines)
        box = self._body.boundingRect()
        for g in self.sym.graphics:  # upright symbol text counts as artwork too
            if g["type"] == "text":
                x, y = orient(g["at"][0], g["at"][1], self.comp.rotation, self.comp.mirror)
                w = fm.horizontalAdvance(g["text"]) * g.get("size", 9) / 9
                left = x - w / 2 if g.get("anchor", "c") == "c" else (x - w if g.get("anchor") == "r" else x)
                box = box.united(QRectF(left, y - 6, w, 12))
        lx, ly = self.sym.label_at
        ax, ay = orient(lx, ly, self.comp.rotation, self.comp.mirror)
        if abs(lx) >= abs(ly) and abs(ay) > abs(ax):
            ay = -abs(ay)  # a side label turned vertical goes above, by convention
        gap = self.LABEL_GAP
        out = []
        if abs(ax) >= abs(ay) and abs(ax) > 0:
            # beside: vertically centred on the drawing
            x = box.right() + gap if ax > 0 else box.left() - gap
            anchor = "l" if ax > 0 else "r"
            top = box.center().y() - step * n / 2
        else:
            # above or below: centred horizontally
            x = box.center().x()
            anchor = "c"
            top = box.top() - gap - step * n if ay <= 0 else box.bottom() + gap
        for i, text in enumerate(self._lines):
            out.append((x, top + step * (i + 0.5), anchor, text))
        return out

    def label_rects(self) -> list[QRectF]:
        """Rectangles of each label line, in item coordinates."""
        fm = QFontMetricsF(TEXT_FONT)
        rects = []
        for x, cy, anchor, text in self._label_layout():
            w = fm.horizontalAdvance(text)
            left = x - w / 2 if anchor == "c" else (x - w if anchor == "r" else x)
            rects.append(QRectF(left, cy - fm.ascent() / 2 - 1, w, fm.ascent()))
        return rects

    def _compute_label_rect(self) -> QRectF:
        rect = QRectF()
        for r in self.label_rects():
            rect = rect.united(r)
        return rect.adjusted(-2, -2, 2, 2) if not rect.isNull() else rect

    def boundingRect(self) -> QRectF:
        return self._bounds

    def shape(self) -> QPainterPath:
        path = QPainterPath(self._shape)
        if not self._label_rect.isNull():
            path.addRect(self._label_rect)
        return path

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget=None) -> None:
        selected = self.isSelected()
        color = SELECT_COLOR if selected else SYMBOL_COLOR
        if self.ghost:
            painter.setOpacity(0.55)
        draw_symbol(painter, self.sym, self.comp.rotation, self.comp.mirror, color, LINE_WIDTH)
        # labels
        for x, cy, anchor, text in self._label_layout():
            draw_text(painter, x, cy, text, anchor, SELECT_COLOR if selected else TEXT_COLOR)
        # unconnected pin markers
        if self.open_pins and not self.ghost:
            painter.setPen(QPen(PIN_OPEN_COLOR, 1.0))
            painter.setBrush(Qt.NoBrush)
            for p in self.sym.pins:
                if p.number in self.open_pins:
                    x, y = orient(p.x, p.y, self.comp.rotation, self.comp.mirror)
                    painter.drawEllipse(QPointF(x, y), 2.5, 2.5)


class WireItem(QGraphicsLineItem):
    kind = "wire"

    def __init__(self, wire: Wire):
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.highlight = False
        self.update_from(wire)

    @property
    def wire_id(self) -> str:
        return self.wire.id

    def update_from(self, wire: Wire) -> None:
        self.wire = wire
        self.setLine(QLineF(wire.x1, wire.y1, wire.x2, wire.y2))

    def set_highlight(self, on: bool) -> None:
        if on != self.highlight:
            self.highlight = on
            self.update()

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.moveTo(self.line().p1())
        path.lineTo(self.line().p2())
        stroker = QPainterPathStroker()
        stroker.setWidth(8)
        return stroker.createStroke(path)

    def boundingRect(self) -> QRectF:
        return self.shape().boundingRect()

    def paint(self, painter: QPainter, option, widget=None) -> None:
        color = SELECT_COLOR if self.isSelected() else (HIGHLIGHT_COLOR if self.highlight else WIRE_COLOR)
        pen = QPen(color, LINE_WIDTH + (0.8 if self.highlight else 0))
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawLine(self.line())


def note_font(size: int) -> QFont:
    font = QFont(TEXT_FONT)
    font.setPixelSize(max(1, int(size)))
    return font


class NoteItem(QGraphicsItem):
    """A free text comment. Its position is the top-left corner of the text."""

    kind = "note"
    PAD = 2.0

    def __init__(self, note: Note):
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setZValue(2)
        self.update_from(note)

    @property
    def note_id(self) -> str:
        return self.note.id

    def update_from(self, note: Note) -> None:
        self.prepareGeometryChange()
        self.note = note
        self.setPos(note.x, note.y)
        self._font = note_font(note.size)
        fm = QFontMetricsF(self._font)
        self._lines = note.text.split("\n")
        self._step = fm.lineSpacing()
        width = max((fm.horizontalAdvance(t) for t in self._lines), default=0.0)
        self._rect = QRectF(0, 0, max(width, 4.0), self._step * len(self._lines))
        self._ascent = fm.ascent()
        self.update()

    def text_rect(self) -> QRectF:
        return QRectF(self._rect)

    def boundingRect(self) -> QRectF:
        return self._rect.adjusted(-self.PAD - 1, -self.PAD - 1, self.PAD + 1, self.PAD + 1)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self._rect.adjusted(-self.PAD, -self.PAD, self.PAD, self.PAD))
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        selected = self.isSelected()
        painter.setFont(self._font)
        painter.setPen(QPen(SELECT_COLOR if selected else TEXT_COLOR))
        for i, line in enumerate(self._lines):
            painter.drawText(QPointF(0, self._ascent + i * self._step), line)
        if selected:
            painter.setPen(QPen(SELECT_COLOR, 0.6, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self._rect.adjusted(-self.PAD, -self.PAD, self.PAD, self.PAD))


class JunctionItem(QGraphicsItem):
    R = 3.0

    def __init__(self, x: int, y: int):
        super().__init__()
        self.setPos(x, y)
        self.setZValue(5)

    def boundingRect(self) -> QRectF:
        return QRectF(-self.R, -self.R, 2 * self.R, 2 * self.R)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(WIRE_COLOR))
        painter.drawEllipse(QPointF(0, 0), self.R, self.R)


class WirePreviewItem(QGraphicsItem):
    """Dashed rubber-band shown while drawing a wire."""

    def __init__(self):
        super().__init__()
        self.points: list[QPointF] = []
        self.setZValue(10)

    def set_points(self, pts) -> None:
        self.prepareGeometryChange()
        self.points = [QPointF(*p) for p in pts]
        self.update()

    def boundingRect(self) -> QRectF:
        if not self.points:
            return QRectF()
        xs = [p.x() for p in self.points]
        ys = [p.y() for p in self.points]
        return QRectF(min(xs) - 4, min(ys) - 4, max(xs) - min(xs) + 8, max(ys) - min(ys) + 8)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if len(self.points) < 2:
            return
        pen = QPen(QColor(WIRE_COLOR), LINE_WIDTH, Qt.DashLine)
        painter.setPen(pen)
        for a, b in itertools.pairwise(self.points):
            painter.drawLine(a, b)
        painter.setBrush(QBrush(WIRE_COLOR))
        painter.drawEllipse(self.points[-1], 2.5, 2.5)
