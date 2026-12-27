# CableRoute

**Waypoint-based cable planning in Blender, for one-off gigs and small productions.**

CableRoute answers the question that stands in the room before every guest
performance: which cables do we need to bring, in which lengths, and where do
they run? Cables are not maintained as spreadsheet rows, but clicked into the
room model along the actual geometry. The add-on computes the resulting length
including a slack factor, splits the demand into the standard lengths you
actually own, and exports a packing list and printable cable plans.

Developed by THEAtris (Frankfurt am Main, Germany) for our own touring
practice; free software under GPL-3.0-or-later.

## Features

- **Draw cables by clicking**: waypoints snap onto the room geometry
  (raycast), with vertex snapping and automatic docking onto power sources
  (hold Shift to bypass). Corrections work as usual in Edit Mode; lengths
  and names update dynamically.
- **Cable types**: power (Schuko), DMX, XLR (audio), AES50/Ethernet,
  miscellaneous; each type gets its own viewport color and inventory of
  standard lengths.
- **Sources**: Schuko sockets, CEE 16A, CEE 32A, 3-way splitters, power
  distro, consoles, stageboxes and DMX splitters as markers in the room;
  cable ends dock automatically within a 0.5 m radius.
- **Speaking names**: from/to names are resolved dynamically (source label,
  geometry, BlenderDMX fixtures via the parent chain); per-cable overrides
  for labels and from/to names.
- **Honest lengths**: raw length, slack factor, deductible fixture tail;
  greedy split into standard lengths, overridable per cable.
- **Exports**: cable list (CSV), packing list (printable HTML), and a cable
  plan as SVG in two variants: **wiring diagram** (sources on the left,
  targets on the right, one channel per cable) and **ground plan** (true
  top-down projection with collision-free labels).

## Installation

**Development / fast iteration:**

    mkdir -p ~/.config/blender/5.2/scripts/addons/
    cp cableroute.py ~/.config/blender/5.2/scripts/addons/

Then enable it once in Blender (Preferences → Add-ons → CableRoute).
To update: overwrite the file and reload scripts (Blender menu: System →
Reload Scripts).

**For the stage**: zip `cableroute.py` and install it via
Preferences → Add-ons → Install.

Tested with Blender 5.2 (LTS) on Linux; runs alongside BlenderDMX in the
same scene.

## Usage in brief

1. In the N-panel (CableRoute tab), pick a source type and place sockets,
   distro, consoles in the room (right-click to finish).
2. Pick a cable type, hit *Draw cable*, click from source to target.
   Right-click/Enter finishes the cable.
3. Set labels and overrides (from/to, split) on the active cable.
4. Export at the bottom of the panel: CSV, packing list (HTML),
   cable plan (SVG).

## Language

The UI is German (the add-on is built for German stage practice; "Quelle",
"Verlegeplan" etc. are the terms our crew uses on stage). Localization via
Blender's translation system is on the roadmap; pull requests welcome.


## Development

The pure logic (cable split, override parsing, stock counting) is covered by
headless tests that do not require Blender:

    python3 tests/test_logic.py

The same tests run automatically on every push via GitHub Actions.
The Blender-facing parts (operators, panels, exporters) are verified manually
in Blender.

## License

GPL-3.0-or-later, see [LICENSE](LICENSE).
