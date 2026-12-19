"""Schematic document model: placed components and wire segments.

Nets are never stored. They are derived by :mod:`schemcap.core.netlist`.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from .geometry import Point, normalize_rotation, orient
from .symbols import SymbolDef


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class SymbolSource(Protocol):
    def get(self, sid: str) -> SymbolDef: ...


@dataclass
class Component:
    symbol_id: str
    x: int
    y: int
    refdes: str = ""
    rotation: int = 0
    mirror: bool = False
    props: dict[str, str] = field(default_factory=dict)
    id: str = field(default_factory=new_id)
    # Per-part override of which properties are drawn next to the symbol
    # (property key -> shown). Keys not listed follow the symbol's "show" flag.
    shown: dict[str, bool] = field(default_factory=dict)

    def pin_position(self, sym: SymbolDef, number: int) -> Point:
        p = sym.pin(number)
        dx, dy = orient(p.x, p.y, self.rotation, self.mirror)
        return self.x + int(dx), self.y + int(dy)

    def pin_positions(self, sym: SymbolDef) -> dict[int, Point]:
        return {p.number: self.pin_position(sym, p.number) for p in sym.pins}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "symbol": self.symbol_id,
            "at": [self.x, self.y],
            "rotation": self.rotation,
            "mirror": self.mirror,
            "refdes": self.refdes,
            "props": dict(self.props),
            **({"show": dict(self.shown)} if self.shown else {}),
        }

    def is_shown(self, prop) -> bool:
        """Whether property ``prop`` (a PropDef) is drawn in the schematic."""
        return self.shown.get(prop.key, prop.show)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Component:
        return cls(
            id=d["id"],
            symbol_id=d["symbol"],
            x=int(d["at"][0]),
            y=int(d["at"][1]),
            rotation=normalize_rotation(int(d.get("rotation", 0))),
            mirror=bool(d.get("mirror", False)),
            refdes=d.get("refdes", ""),
            props={k: str(v) for k, v in d.get("props", {}).items()},
            shown={str(k): bool(v) for k, v in d.get("show", {}).items()},
        )


@dataclass
class Wire:
    """A straight wire segment. A drawn wire with bends is several segments."""

    x1: int
    y1: int
    x2: int
    y2: int
    id: str = field(default_factory=new_id)

    @property
    def a(self) -> Point:
        return self.x1, self.y1

    @property
    def b(self) -> Point:
        return self.x2, self.y2

    @property
    def is_degenerate(self) -> bool:
        return self.a == self.b

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "points": [[self.x1, self.y1], [self.x2, self.y2]]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Wire:
        (x1, y1), (x2, y2) = d["points"]
        return cls(int(x1), int(y1), int(x2), int(y2), id=d["id"])


@dataclass
class Note:
    """A free text comment on the sheet. It has no electrical meaning.

    ``(x, y)`` is the top-left corner of the first line; ``size`` is the text
    height in scene units (component labels use 9). Text may span several lines.
    """

    text: str
    x: int
    y: int
    size: int = 10
    id: str = field(default_factory=new_id)

    MIN_SIZE = 4
    MAX_SIZE = 72

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "at": [self.x, self.y], "size": self.size}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Note:
        return cls(
            text=str(d.get("text", "")),
            x=int(d["at"][0]),
            y=int(d["at"][1]),
            size=clamp_note_size(d.get("size", 10)),
            id=d["id"],
        )


def clamp_note_size(size: Any) -> int:
    return max(Note.MIN_SIZE, min(Note.MAX_SIZE, int(size)))


@dataclass
class Schematic:
    title: str = "Untitled"
    components: dict[str, Component] = field(default_factory=dict)
    wires: dict[str, Wire] = field(default_factory=dict)
    directives: str = ""
    model_files: list[str] = field(default_factory=list)
    notes: dict[str, Note] = field(default_factory=dict)

    # -- editing helpers -------------------------------------------------
    def add_component(self, comp: Component) -> Component:
        self.components[comp.id] = comp
        return comp

    def add_wire(self, wire: Wire) -> Wire | None:
        if wire.is_degenerate:
            return None
        self.wires[wire.id] = wire
        return wire

    def add_note(self, note: Note) -> Note:
        self.notes[note.id] = note
        return note

    def copy(self) -> Schematic:
        return copy.deepcopy(self)

    # -- serialisation -----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "components": [c.to_dict() for c in self.components.values()],
            "wires": [w.to_dict() for w in self.wires.values()],
            "directives": self.directives,
            "modelFiles": list(self.model_files),
            # left out when empty so files without comments stay as they were
            **({"notes": [n.to_dict() for n in self.notes.values()]} if self.notes else {}),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Schematic:
        sch = cls(
            title=d.get("title", "Untitled"),
            directives=d.get("directives", ""),
            model_files=list(d.get("modelFiles", [])),
        )
        for cd in d.get("components", []):
            sch.add_component(Component.from_dict(cd))
        for wd in d.get("wires", []):
            sch.add_wire(Wire.from_dict(wd))
        for nd in d.get("notes", []):
            sch.add_note(Note.from_dict(nd))
        return sch
