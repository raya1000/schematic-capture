# Notes for Claude

- Keep the package layout (`schemcap/core`, `schemcap/ui`, `schemcap/library`,
  `tools/`, `tests/`) as the source of truth; it is meant for further tool
  development and integration into other tools.
- With every code delivery, also build the single-file copy
  (`python tools/build_single_file.py`, which writes `dist/schemcap_app.py`)
  and hand that file to the user alongside the pull request.
  `dist/schemcap_app.py` is committed (the rest of `dist/` is not): commit the
  rebuilt copy in the same pull request. CI runs
  `python tools/build_single_file.py --check` and fails if it is stale.
- Deliverable files start with the text in `tools/header.txt` (file name, date
  and revision filled in by the build script). Raise `__version__` and
  `__date__` in `schemcap/__init__.py` with every delivery.
- If a change adds a new data file or a new way of loading files from the
  package folder, update `tools/build_single_file.py` so the single file still
  carries everything, and keep `tests/test_single_file.py` passing.
- Symbols come from `tools/make_symbols.py`; re-run it after editing it.
- Checks: `ruff check .` and `pytest -q` (ngspice tests need ngspice installed).
