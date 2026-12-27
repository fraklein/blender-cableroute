#!/usr/bin/env python3
"""Logik-Tests für CableRoute – lauffähig ohne Blender.

cableroute.py importiert bpy auf Modulebene und kann daher nicht headless
importiert werden. Die Tests extrahieren deshalb die reinen Logikfunktionen
per AST und führen sie in einem gemeinsamen Namensraum aus. Alles, was bpy
berührt (Operatoren, Panels, Exporte), bleibt von der manuellen Prüfung in
Blender abgedeckt.

Ausführen:  python3 tests/test_logic.py   (Rückgabecode 0 = alles grün)
"""
import ast
import py_compile
import sys
from itertools import combinations_with_replacement
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "cableroute.py").read_text(encoding="utf-8")

WANTED = {
    "split_lengths",
    "parse_split_override",
    "cable_split_parts",
    "stock_for_type",
    "effective_length",
    "_is_generic_name",
    "format_parts",
}

CONSTANTS = {"GENERIC_PART_NAMES"}


def extract():
    tree = ast.parse(SRC)
    g = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in CONSTANTS
                for t in node.targets):
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         "cableroute.py", "exec"), g)
        if isinstance(node, ast.FunctionDef) and node.name in WANTED:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         "cableroute.py", "exec"), g)
    missing = (WANTED | CONSTANTS) - set(g)
    assert not missing, f"Logikfunktionen/Konstanten fehlen: {missing}"
    return g


def test_compile(g):
    py_compile.compile(str(ROOT / "cableroute.py"), doraise=True)


def test_split_lengths(g):
    sl = g["split_lengths"]
    inv = [15, 10, 5, 3]
    cases = [
        (9.0, inv, [10.0]),        # der Fall, der den Greedy entlarvte
        (3.0, inv, [3.0]),
        (5.0, inv, [5.0]),
        (8.0, inv, [10.0]),
        (10.2, inv, [15.0]),
        (16.0, inv, [15.0, 3.0]),
        (28.0, inv, [15.0, 15.0]),  # Teilezahl schlägt Überhang
        (33.0, inv, [15.0, 15.0, 3.0]),
        (9.0, [5, 3], [5.0, 5.0]),
        (0.4, inv, [3.0]),
        (9.0, [2.5], [2.5] * 4),
    ]
    for needed, inv_, want in cases:
        got = sl(needed, inv_)
        assert got == want, (needed, inv_, got, want)
        assert sum(got) >= needed
    assert sl(0, inv) == [] and sl(7, []) == []
    # Brute-Force-Kreuzcheck: minimale (Teilezahl, Summe) exhaustiv suchen
    for needed in [x / 2 for x in range(1, 81)]:
        best = None
        for k in range(1, 5):
            cands = [c for c in combinations_with_replacement(sorted(inv), k)
                     if sum(c) >= needed]
            if cands:
                best = min(cands, key=lambda c: (k, sum(c)))
                break
        got = sl(needed, inv)
        assert (len(got), round(sum(got), 6)) == (len(best), round(sum(best), 6)), \
            (needed, got, best)


def test_parse_split_override(g):
    psp = g["parse_split_override"]
    assert psp("10") == [10.0]
    assert psp("10 + 5") == [10.0, 5.0]
    assert psp("10, 5") == [10.0, 5.0]
    assert psp("2x10") == [10.0, 10.0]
    assert psp("2x10 + 5.5") == [10.0, 10.0, 5.5]
    assert psp("10 m") == [10.0]
    assert psp("") is None
    assert psp("unsinn") is None
    assert psp("10 + unsinn") is None
    assert psp("0x10") is None


def test_cable_split_parts(g):
    csp = g["cable_split_parts"]

    class Obj:
        def __init__(self, ov):
            self._p = {"split_override": ov}

        def get(self, k, d=None):
            return self._p.get(k, d)

    inv = [15, 10, 5, 3]
    assert csp(Obj(""), 10.2, inv) == [15.0]       # automatisch
    assert csp(Obj("  "), 10.2, inv) == [15.0]     # Leertext = automatisch
    assert csp(Obj("10"), 10.2, inv) == [10.0]     # Override gewinnt
    assert csp(Obj("2x5 + 3"), 12.0, inv) == [5.0, 5.0, 3.0]
    assert csp(Obj("unsinn"), 10.2, inv) == [15.0]  # unparsebar = automatisch


def test_stock_for_type(g):
    sft = g["stock_for_type"]

    class Scene:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    assert sft(Scene(cableroute_stock_strom="4x15, 8x10, 6x5"), "STROM") == \
        {15.0: 4, 10.0: 8, 5.0: 6}
    assert sft(Scene(cableroute_stock_strom=""), "STROM") == {}
    assert sft(Scene(cableroute_stock_strom="unsinn"), "STROM") == {}
    assert sft(Scene(), "GIBTSNICHT") == {}
    assert sft(Scene(cableroute_stock_dmx="2x10 + 5.5"), "DMX") == \
        {10.0: 2, 5.5: 1}


def test_effective_length(g):
    el = g["effective_length"]

    class Obj:
        def __init__(self, tail):
            self._p = {"tail": tail}

        def get(self, k, d=None):
            return self._p.get(k, d)

    assert el(Obj(4.5), 9.0) == 4.5
    assert el(Obj(0), 9.0) == 9.0
    assert el(Obj(None), 9.0) == 9.0
    assert el(Obj("unsinn"), 9.0) == 9.0


def test_generic_names(g):
    gn = g["_is_generic_name"]
    for n in ("Head", "head_1", "Base.002", "Yoke", "clamp", "Body",
              "barrel", "Lens", "PAN"):
        assert gn(n), n
    for n in ("Spot 03", "Wand_Nord", "Leonardo vorne links", "Distro B",
              "Q-12"):
        assert not gn(n), n


def test_format_parts(g):
    fp = g["format_parts"]
    assert fp([10.0, 5.0, 3.0]) == "10 m + 5 m + 3 m"
    assert fp([]) == "–"
    assert fp([2.5]) == "2.5 m"


def main():
    g = extract()
    tests = [
        test_compile,
        test_split_lengths,
        test_parse_split_override,
        test_cable_split_parts,
        test_stock_for_type,
        test_effective_length,
        test_generic_names,
        test_format_parts,
    ]
    failed = 0
    for t in tests:
        try:
            t(g)
            print(f"  ok    {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FEHL  {t.__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} Testgruppen grün")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
