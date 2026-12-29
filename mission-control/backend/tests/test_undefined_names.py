"""A misspelled function name inside a background task is only logged, so nobody sees it.
This finds names that exist nowhere: not in the file, not in Python."""
import builtins
import symtable
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
KNOWN = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__path__", "__package__", "__spec__"}


def _missing(table, top):
    for s in table.get_symbols():
        if s.is_global() and s.is_referenced() and s.get_name() not in top and s.get_name() not in KNOWN:
            yield f"{table.get_name()}: {s.get_name()}"
    for child in table.get_children():
        yield from _missing(child, top)


def _assigned_globals(table):
    for s in table.get_symbols():
        if s.is_declared_global() and s.is_assigned():
            yield s.get_name()
    for child in table.get_children():
        yield from _assigned_globals(child)


def test_no_undefined_names():
    bad = []
    for path in sorted(APP.rglob("*.py")):
        text = path.read_text()
        if "import *" in text:
            continue
        table = symtable.symtable(text, str(path), "exec")
        top = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
        top |= set(_assigned_globals(table))
        bad += [f"{path.relative_to(APP)} {m}" for c in table.get_children() for m in _missing(c, top)]
    assert not bad
