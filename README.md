# Schematic Capture

A desktop schematic editor for drawing circuits and exporting netlists for
simulation. Pick parts from a symbol list, drop them on the canvas, wire them by
clicking pin to pin, edit values and reference designators, then export a SPICE
netlist or a JSON circuit description for a custom Python solver.

Written in Python with Qt (PySide6). Licensed under the GNU GPL v3 or later.

## Install and run

Python 3.11 or later is required.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
schemcap                         # or: python -m schemcap [file.schx]
```

Try `examples/rc_lowpass.schx` and `examples/quarter_wave.schx`.

### Single-file copy for sharing

[`dist/schemcap_app.py`](dist/schemcap_app.py) is the whole app in one file: every module plus the
symbol library. It is standalone: copy it anywhere on its own, no other
schemcap files or download from GitHub needed. Someone with Python 3.11+ needs
only PySide6 to run it (the netlister needs only Python):

```bash
pip install PySide6
python schemcap_app.py [file.schx]                 # editor
python schemcap_app.py netlist circuit.schx -f json  # command-line netlister
```

It is kept in the repository, so it can be downloaded straight from GitHub
(open the file and use the download button). It is generated from the package:
after changing anything under `schemcap/`, rebuild it with
`python tools/build_single_file.py` and commit it with the change. CI fails when
the committed copy no longer matches the package
(`python tools/build_single_file.py --check` runs the same test locally). The
package under `schemcap/` stays the code to edit.

Every build starts with the text in `tools/header.txt`, with the file name,
date and revision filled in. Raise `__version__` and `__date__` in
`schemcap/__init__.py` with every delivery; they are the only place to change.

## Using the editor

| Task | How |
| --- | --- |
| Place a part | Click it in the Symbols list (or drag it onto the canvas), then click to drop. Keeps placing until Esc. |
| Rotate / mirror | R / X, while placing or with parts selected |
| Draw a wire | W, or click on a pin end. Click to add bends, finish on a pin or wire. Space flips the corner. |
| Move | Drag parts or a box-selection; attached wires stretch to follow |
| Select | Click, Shift-click, or drag a box on empty canvas |
| Delete | Del or Backspace |
| Undo / redo | Ctrl+Z / Ctrl+Y |
| Copy / paste / duplicate | Ctrl+C / Ctrl+V / Ctrl+D (pasted parts get new designators) |
| Add a text comment | T (Place > Text Comment), click where the text should start, type it (several lines are fine) and pick a size. Ctrl+Enter finishes. Comments move, copy, delete and export like parts; they never reach the netlist. |
| Change a comment | Double-click it (or Edit > Edit Text). Clearing the text deletes it. |
| Edit properties | Double-click a part for its pop-up editor, or use the Properties panel. Tick a property to show its value on the schematic. |
| Renumber parts | Edit > Annotate (top to bottom, left to right) |
| Zoom / pan | Mouse wheel, middle-drag; F fits everything |
| Check the circuit | F7 (Netlist > Run Checks) |
| Preview netlists | F8 |
| Export | File > Export SPICE netlist / JSON circuit / SVG / PDF / PNG |
| Simulate an RF system | F9 (Simulate > Simulate): writes the JSON circuit and opens the [RF system simulator](https://github.com/raya1000/rf-system-simulator) viewer |

Shortcuts for common parts: G ground, L net label, Shift+R resistor, C capacitor.

### Connection rules

- Wires connect at their end points. A wire ending on the middle of another wire
  makes a T-junction (a dot is drawn).
- A pin connects when a wire ends on it, or when it touches another pin.
- Wires that only cross, or pass over a pin, do not connect. Unconnected pins
  show a small red circle. View > Wire Crossings chooses how such crossings
  are drawn: as a plain crossing (the default), or with a small half-circle hop
  on the vertical or on the horizontal wire. The choice is remembered and also
  applies to exported images.
- Ground symbols are net `0`. Net labels and power symbols with the same name
  are connected.

## Netlist output

Two writers are built in; more can be added in `schemcap/core/writers.py`.

- **SPICE** (`.cir`): readable by ngspice, LTspice and Xyce. Each symbol carries
  its own SPICE template. Simulation directives typed in the Simulation panel
  are copied in. Model files listed there become `.include` lines.
- **JSON circuit** (`.json`): the neutral description the custom Python solver
  reads. Every part is included, including RF parts that have no SPICE
  equivalent (microstrip, coupled lines, couplers, S-parameter blocks,
  attenuators, ideal transformers, baluns, filter blocks and S1P to S8P blocks). See
  [docs/circuit-format.md](docs/circuit-format.md).

From the command line, or from the solver's Python code:

```bash
schemcap-netlist circuit.schx                    # SPICE to stdout
schemcap-netlist circuit.schx -f json -o out.json
schemcap-netlist circuit.schx --check            # exit code 1 on errors
```

```python
from schemcap.core import fileio
from schemcap.core.netlist import build_circuit
from schemcap.core.symbols import load_builtin_library

lib = load_builtin_library()
sch, _ = fileio.load("circuit.schx", lib)
circuit = build_circuit(sch, lib)        # elements, nets, props, directives
```

### Simulate (RF system simulator)

Simulate > Simulate (F9) runs the checks, writes the JSON circuit next to the
schematic (`circuit.schx` gives `circuit.json`; an unsaved schematic goes to a
temp folder), and opens the RF system simulator's viewer on it in a separate
window: block diagram with clickable nets, time and spectrum plots, the RF
budget, and constellation and eye diagrams. Pressing F9 again rewrites the
file, and the open viewer re-runs by itself.

**Subsystems.** The blocks under Subsystems stand for another schematic, so a
front end or an IF strip can be drawn once and used several times. Set `file` to
the schematic (`if_strip.schx`, relative to this one), and inside it put net
labels that match the block's pins: `in`, `out`, `lo`. `params` changes values
for one copy, for example `A1.gain=20 X1.f0=10.7Meg`. Simulate also writes the
JSON of every saved sub-schematic. For other pin names, make a custom symbol
that has a `file` property.

**Changing values in the simulator.** Clicking a block in the simulator's
window shows its parameters, and "Save to schematic" there writes changed values
to the `.schx` file. The open schematic takes them over at once as one undoable
step, and unsaved work here is kept. If the file changed in any other way,
schemcap asks before reloading it.

The simulator is a separate program, so schemcap works without it. There are
two ways to get it:

- **One file:** download
  [`rfsim_app.py`](https://github.com/raya1000/rf-system-simulator/blob/main/dist/rfsim_app.py)
  into the same folder as `schemcap_app.py`, and install its libraries into the
  Python that runs schemcap: `pip install numpy scipy matplotlib pyqtgraph`.
- **Installed package**, in a Python of your choice:

  ```bash
  pip install "rfsim[viewer] @ git+https://github.com/raya1000/rf-system-simulator"
  ```

An installed package in the Python that runs schemcap is used first, then the
file. If neither is there, Simulate asks for the location: `rfsim_app.py` in
another folder, or a Python that has the package (for example the simulator's
`.venv\Scripts\python.exe`). Change it later with Simulate > Simulator
Location; a location chosen there always wins.

## Symbol library

139 US-style symbols in `schemcap/library/`, one JSON file each: passives,
sources, controlled sources, semiconductors (including a diode bridge, SCR, diac and triac), an ideal op-amp, switch, ground,
power and net labels, 13 RF parts, 5 mixers (single-ended, fully differential, or differential on
one of RF, LO or IF), S-parameter blocks for 1 to 8 ports
(S1P to S8P, under their own S-Parameters heading), lowpass, highpass, bandpass and bandstop
filter blocks (under Filters), logic parts, and system blocks (under System) for a
future system simulator: IQ modulator, BER meter, noise generator, pulse shaper,
bitstream generator, math operation, delay, frequency shift, attenuator, slicer,
functional block and DQPSK encoder. System blocks have no SPICE line.
For the RF system simulator there is also an RF amplifier, combiners with 2, 3 or 4 inputs
(all exported as type `combiner`), an audio file source, and AM, DSB, SSB, FM and PM
modulators and envelope, product, FM and PM detectors (under Modulation).
There are also a phase-locked loop (`pll`) and an automatic gain control (`agc`), each with a control voltage pin.
For digital modulation there is a digital modulator (`dig_mod`), a digital demodulator (`dig_demod`)
and a propagation channel (`channel`); a property left blank is exported as an empty string and
means "not set". To add a symbol, drop a JSON file in
that folder; see [docs/symbol-format.md](docs/symbol-format.md).

The **Logic** heading has AND, NAND, OR, NOR, XOR and XNOR gates in 2-, 3- and
4-input versions, a buffer, an inverter, an inverter with differential (complementary) outputs, Schmitt buffer and Schmitt inverter, and D, SR
and JK flip-flops (rising-edge clocked, with Q and Q̄ outputs). They simulate
in ngspice through its XSPICE digital models: each part reads its inputs
against a threshold and drives its outputs from 0 V to a set high level, with a
set delay, all editable in the Properties panel. Other SPICE programs do not
read these lines.
`tools/make_symbols.py` generated the starter set and can rebuild it.

### Your own symbols

The Library menu has a symbol editor and a few file helpers:

| Menu item | What it does |
| --- | --- |
| New Symbol… | Opens the symbol editor on a blank symbol |
| Edit Symbol… | Opens a symbol in the editor. A built-in symbol is edited as a copy under a new id (`<id>_custom`); your own symbols are edited in place |
| New Symbol from Copy (JSON)… | Copies a symbol (the one picked in the Symbols list is offered first) to your symbol folder under a new id and the **Custom** heading, then opens the JSON file in your text editor |
| Edit Symbol File (JSON)… | Opens one of your own symbol files |
| Reload Symbols (F5) | Re-reads the symbol folders after you save a symbol file |
| Open Symbol Folder | Opens `Documents/schemcap/symbols`, which is always loaded |
| Add / Remove Symbol Folder… | Loads more folders, for example a shared team library |

**The symbol editor.** Draw with the Line (L), Polygon (G), Rectangle (R),
Circle (C), Arc (A) and Text (T) tools on a snap grid of 1, 2, 5 or 10; add pins
with the Pin tool (P), which always uses the 10-unit grid. In Select (S), click
or box-select items, drag to move, drag the square handles to reshape, and
double-click text or a pin to edit it. Del deletes; Ctrl+Z / Ctrl+Y undo and
redo; F fits the view; mouse wheel zooms and middle-drag pans. The side tabs set
the name, category, reference prefix and label side, the pin names and numbers,
the editable properties, and the SPICE template, with a live preview of the
netlist line. The editor checks the symbol as you go (pins on the grid, every
`{nN}` matching a pin, every `{key}` matching a property) and saves it to your
symbol folder; the library reloads straight away.

**Importing DXF artwork.** *Import DXF…* (Ctrl+I) in the symbol editor brings in
a symbol drawn in another tool. A preview shows the artwork at a suggested scale
(a 0.1 inch pin pitch becomes one grid step) with pins at the ends of its leads;
change the scale or rotation, or leave the pins out, then import. The shapes
arrive selected and are ordinary symbol graphics: move, reshape, fill or delete
them, fill in the SPICE template, and save. Lines, arcs, circles, polylines,
solid fills, text and blocks are read from ASCII DXF files; ellipses, splines and
curved polylines are converted. Attributes, dimensions and pattern fills are left
out, and the preview says so. For a binary DXF or a DWG, export an ASCII DXF first.

Symbols in your folders override built-in ones with the same id. The file
format is in [docs/symbol-format.md](docs/symbol-format.md).

**Existing schematics keep their symbols.** Every schematic file saves a copy
of each symbol it uses. If a symbol has changed in the library since the file
was saved, the schematic keeps its saved version and says so when opened; parts
you place afterwards use the library's current version. The same holds inside
an open schematic when you reload symbols. Netlists still report the original
symbol id.

## Project layout

```
schemcap/core/     model, geometry, symbols, netlist extraction, writers, files (no Qt)
schemcap/ui/       Qt editor: canvas, palette, property panel, main window
schemcap/library/  symbol files
tests/             core, UI (pytest-qt), ngspice and single-file tests
tools/             symbol generator, single-file builder
```

## Development

```bash
pytest -q          # 200 tests; ngspice tests are skipped if ngspice is missing
ruff check .
```

On Linux without a display, set `QT_QPA_PLATFORM=offscreen`.
