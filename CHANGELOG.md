# Changelog

## 0.12.0 (2026-12-27)
- Rework: split into standard lengths is now globally optimal (fewest pieces,
  then smallest excess, via dynamic programming on a 0.1 m grid) instead of
  locally greedy. Fixes "9 m -> 5+3+3"; the correct split is a single 10 m
  cable. Piece count takes priority over excess, so 28 m now packs as
  15+15 (two cables, 2 m over) rather than 15+10+3 (three cables, exact).

## 0.11.2 (2026-12-27)
- New: "Swap start and target" operator on the active cable, for cables drawn
  from the fixture toward the source. Reverses the waypoint order and swaps
  from/to names including manual overrides.

## 0.11.1 (2026-12-25)
- Fix: defensive register/unregister. Previously a failed re-registration
  (e.g. after Reload Scripts with leftovers from an earlier extension-system
  install) could abort Blender's addon registration pass, which made the
  N-panels of OTHER addons (e.g. BlenderDMX) disappear as well. register()
  now cleans up first; unregister() never raises.

## 0.11.0 (2026-12-25)

ct]