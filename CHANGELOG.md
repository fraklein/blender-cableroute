# Changelog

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