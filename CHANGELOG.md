# Changelog

## 0.11.0 (2026-12-25)
- Segment list in the panel is collapsible (collapsed by default).
- Per-cable override for the split into standard lengths (e.g. "10" or
  "2x10 + 5"); honored by the CSV export and the packing list summary.

## 0.10.x (2026-12-20 to 24)
- From/to names are resolved dynamically: source labels, raycast onto the
  geometry, multi-stage name resolution for BlenderDMX/GDTF part names
  (Head, Base, Yoke, ...), custom property scan.
- Manual overrides for from/to names (from_override/to_override).
- Cable plan reworked: variant A is now a proper wiring diagram (one channel
  per cable, guaranteed spacing), variant B a true ground plan. Compact
  label boxes with a real collision test against cable runs.
- Fix: no ID writes during panel draw (Blender restriction); missing custom
  properties on older cables are added when selected.

## 0.9.x (2026-12-16 to 19)
- Sources (Schuko, CEE, distro, console, stagebox, DMX splitter) with
  automatic IDs, panel list, docking while drawing (Shift bypasses).
- Sources always visible as viewport overlay (labels toggleable), colors by
  signal, dock marker in the preview.
- Labels for cables and sources, shown everywhere.
- Panel structure follows the workflow: settings collapsible on top,
  exports at the bottom.
- Right-click/Enter ends the source placement mode.
- Shift temporarily disables source snapping.

## 0.8.x (2026-12-15)
- Cable plan export as SVG per cable type, variants A and B.

## 0.7.x (2026-12-14/15)
- XLR (audio) cable type, configurable inventory of standard lengths, greedy
  split into standard lengths, CSV column, printable HTML packing list with
  a per-type summary.
- Inventory defaults (Schuko 15/10/5/3, DMX 15/10/5, XLR 20/15/10/6).

## 0.6.0 (2026-12-13)
- M1 complete: click routing (floor runs, vertical drops), lengths with
  slack factor, CSV export, screen-space vertex snapping, panel list with
  from/to, active cable with segment classification.

## 0.3.x (2026-12-12)
- First prototype: click routing, curve with custom properties, IDs.
