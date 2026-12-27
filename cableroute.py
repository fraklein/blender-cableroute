
# SPDX-License-Identifier: GPL-3.0-or-later
# CableRoute – waypoint-based cable planning for Blender
# Copyright (C) 2026 THEAtris

bl_info = {
    "name": "CableRoute",
    "author": "Vibe & Frank Klein (THEAtris)",
    "version": (0, 13, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > CableRoute",
    "description": "Waypoint-basierte Kabelplanung: Kabelverlauf anklicken, Länge berechnen, CSV-Export",
    "category": "Object",
}

import os
import csv
import html
import bpy
import blf
import gpu
from mathutils import Vector
from gpu_extras.batch import batch_for_shader
from bpy_extras import view3d_utils


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------

def raycast_point(context, event):
    """Liefert (Punkt, Objekt, Matrix) unter dem Mauszeiger.

    Erst Raycast gegen alle Objekte der Szene (Raumgeometrie, Traversen,
    BlenderDMX-Fixtures). Wenn nichts getroffen wird, Schnittpunkt mit der
    z=0-Ebene als Fallback (Grundfläche des Raums).
    """
    region = context.region
    rv3d = context.region_data
    coord = (event.mouse_region_x, event.mouse_region_y)
    if region is None or rv3d is None:
        return None, None, None
    view_vector = view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)
    ray_origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
    # CableRoute-Kabel beim Raycast ausblenden: sonst treffen spätere Klicks
    # die bereits gezeichneten (dünnen) Kabel und die Wegpunkte landen im Nirgendwo.
    # Wichtig: Depsgraph ERST NACH dem Ausblenden holen, sonst ist die
    # Sichtbarkeitsänderung noch nicht ausgewertet.
    hidden = []
    for o in bpy.data.objects:
        if o.get("cableroute") and not o.hide_viewport:
            o.hide_viewport = True
            hidden.append(o)
    try:
        depsgraph = context.evaluated_depsgraph_get()
        result, location, _normal, _index, obj, matrix = context.scene.ray_cast(
            depsgraph, ray_origin, view_vector
        )
    finally:
        for o in hidden:
            o.hide_viewport = False
    # Optional: nur selektierte Objekte als Klickziele zulassen
    if result and context.scene.cableroute_selected_only:
        if obj not in context.selected_objects:
            return None, None, None
    if result:
        return location.copy(), obj, matrix
    # Optionaler Fallback: Boden bei z = 0 (Panel-Option, Standard aus)
    if context.scene.cableroute_ground_fallback and view_vector.z < -1e-6:
        t = -ray_origin.z / view_vector.z
        if t > 0:
            return (ray_origin + view_vector * t).copy(), None, None
    return None, None, None


CABLE_COLORS = {
    'STROM': (0.80, 0.10, 0.10, 1.0),
    'DMX': (0.10, 0.30, 0.90, 1.0),
    'XLR': (0.15, 0.60, 0.15, 1.0),
    'AES50': (0.55, 0.25, 0.85, 1.0),
    'SONST': (0.90, 0.80, 0.10, 1.0),
}

CABLE_TYPE_LABELS = {
    'STROM': "Strom",
    'DMX': "DMX",
    'XLR': "XLR (Ton)",
    'AES50': "AES50/Ethernet",
    'SONST': "Sonstiges",
}

SOURCE_TYPE_LABELS = {
    'SCHUKO': "Schuko",
    'CEE16': "CEE 16A",
    'CEE32': "CEE 32A",
    'DREIER': "3-er Dose",
    'DISTRO': "Distro",
    'PULT': "Pult",
    'STAGEBOX': "Stagebox",
    'SPLITTER': "DMX-Splitter",
    'SONSTIGE': "Sonstige",
}

# Zuordnung Quelle -> Signal (bestimmt die Farbe, analog zu den Kabeltypen)
SOURCE_TYPE_SIGNAL = {
    'SCHUKO': 'STROM',
    'CEE16': 'STROM',
    'CEE32': 'STROM',
    'DREIER': 'STROM',
    'DISTRO': 'STROM',
    'PULT': 'SONST',
    'STAGEBOX': 'XLR',
    'SPLITTER': 'DMX',
    'SONSTIGE': 'SONST',
}


def source_color(source_type):
    """Farbe einer Quelle nach Signal: Strom rot, DMX blau, XLR grün, Rest gelb."""
    signal = SOURCE_TYPE_SIGNAL.get(source_type, 'SONST')
    return CABLE_COLORS.get(signal, (0.90, 0.80, 0.10, 1.0))


def ensure_type_material(cable_type):
    """Ein Material pro Kabeltyp, damit Leitungen im Viewport farblich unterscheidbar sind."""
    name = f"CableRoute_{cable_type}"
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = False
        mat.diffuse_color = CABLE_COLORS.get(cable_type, (1.0, 1.0, 1.0, 1.0))
    return mat


def snap_to_vertex(context, obj, matrix, location):
    """Zieht den Trefferpunkt auf den nächsten Vertex des getroffenen Objekts.

    Nur für MESHes und nur wenn ein Vertex im Radius cableroute_snap_dist liegt.
    So landen Stützpunkte präzise an Traversenecken, Positionen etc.
    """
    if not context.scene.cableroute_snap:
        return location.copy()
    if obj is None or obj.type != 'MESH':
        return location.copy()
    max_dist = context.scene.cableroute_snap_dist
    depsgraph = context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    mesh = eval_obj.to_mesh()
    best = None
    best_d = max_dist
    for v in mesh.vertices:
        world = matrix @ v.co
        d = (world - location).length
        if d < best_d:
            best_d = d
            best = world.copy()
    eval_obj.to_mesh_clear()
    return best if best is not None else location.copy()


def screen_space_vertex_snap(context, event):
    """Nächster Vertex im BILDSCHIRMrRaum (wie Blenders Snap-Verhalten).

    Projiziert die Vertices aller sichtbaren Meshes (außer CableRoute-
    Kabeln) in den Screen und wählt den Vertex mit dem kleinsten
    Pixelabstand zum Mauszeiger innerhalb von cableroute_snap_px.
    Gewinnt, was der Nutzer unterm Zeiger SIEHT, nicht was zufällig
    auf dem Sichtstrahl liegt.
    Rückgabe: (Weltpunkt, Objektname) oder (None, '').
    """
    if not context.scene.cableroute_snap:
        return None, ""
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return None, ""
    coord = (event.mouse_region_x, event.mouse_region_y)
    max_px = context.scene.cableroute_snap_px
    depsgraph = context.evaluated_depsgraph_get()
    selected = set(context.selected_objects)
    best = None
    best_name = ""
    best_px = float(max_px)
    for obj in bpy.data.objects:
        if obj.type != 'MESH' or obj.get("cableroute"):
            continue
        if obj.hide_viewport or not obj.visible_get():
            continue
        if context.scene.cableroute_selected_only and obj not in selected:
            continue
        matrix = obj.matrix_world
        # Grober Objekt-Filter: Screen-BBox um Snap-Radius erweitert;
        # Objekte weit neben dem Zeiger werden ohne Vertex-Scan übersprungen.
        xs, ys = [], []
        culled = False
        for corner in obj.bound_box:
            screen = view3d_utils.location_3d_to_region_2d(
                region, rv3d, matrix @ Vector(corner)
            )
            if screen is None:
                culled = True
                break
            xs.append(screen.x)
            ys.append(screen.y)
        if culled:
            continue
        if (
            coord[0] < min(xs) - max_px or coord[0] > max(xs) + max_px
            or coord[1] < min(ys) - max_px or coord[1] > max(ys) + max_px
        ):
            continue
        eval_obj = obj.evaluated_get(depsgraph)
        mesh = eval_obj.to_mesh()
        try:
            for v in mesh.vertices:
                world = matrix @ v.co
                screen = view3d_utils.location_3d_to_region_2d(
                    region, rv3d, world
                )
                if screen is None:
                    continue
                dx = screen.x - coord[0]
                dy = screen.y - coord[1]
                dist_px = (dx * dx + dy * dy) ** 0.5
                if dist_px < best_px:
                    best_px = dist_px
                    best = world.copy()
                    best_name = obj.name
        finally:
            eval_obj.to_mesh_clear()
    return best, best_name


def pick_point(context, event):
    """Kombinierte Punktwahl:
    1. Nächster Vertex im Bildschirmraum (Snap wie Blender)
    2. sonst Raycast-Treffer auf Geometrie (mit Zielfilter und ggf.
       Flächen-Vertex-Snap).
    Rückgabe: (Punkt, Zielname) oder (None, '')."""
    pt, name = screen_space_vertex_snap(context, event)
    if pt is not None:
        return pt, name
    location, obj, matrix = raycast_point(context, event)
    if location is None:
        return None, ""
    if context.scene.cableroute_snap:
        location = snap_to_vertex(context, obj, matrix, location)
    return location, obj.name if obj else "Boden"


def polyline_length(points):
    """Länge einer Punkteliste (Summe der Teilstrecken)."""
    return sum((points[i + 1] - points[i]).length for i in range(len(points) - 1))


def draw_cable_preview(op):
    """Viewport-Overlay während des Zeichnens:
    rote Punkte = gesetzte Wegpunkte, grüner Punkt = Vorschau nächster Stützpunkt,
    orange Linie = bisheriger Verlauf + Vorschausegment. Immer sichtbar (kein Depth-Test).
    """
    pts = op.points
    preview = getattr(op, "_preview", None)
    if not pts and preview is None:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.depth_test_set('NONE')
    coords = [tuple(p) for p in pts]
    if preview is not None:
        coords.append(tuple(preview))
    if len(coords) >= 2:
        batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": coords})
        shader.uniform_float("color", (1.0, 0.55, 0.10, 1.0))
        gpu.state.line_width_set(2.5)
        batch.draw(shader)
    if pts:
        batch = batch_for_shader(shader, 'POINTS', {"pos": [tuple(p) for p in pts]})
        shader.uniform_float("color", (0.90, 0.20, 0.10, 1.0))
        gpu.state.point_size_set(8.0)
        batch.draw(shader)
    if preview is not None:
        batch = batch_for_shader(shader, 'POINTS', {"pos": [tuple(preview)]})
        shader.uniform_float("color", (0.20, 1.00, 0.30, 1.0))
        gpu.state.point_size_set(12.0)
        batch.draw(shader)
    # Andock-Markierung, wenn der Stützpunkt an einer Quelle einrastet
    snapped = getattr(op, "_snapped_source", None)
    if snapped is not None:
        loc = snapped.location
        r = 0.18
        diamond = [
            (loc.x - r, loc.y, loc.z), (loc.x, loc.y, loc.z + r),
            (loc.x + r, loc.y, loc.z), (loc.x, loc.y, loc.z - r),
            (loc.x - r, loc.y, loc.z),
        ]
        batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": diamond})
        shader.uniform_float("color", (0.90, 0.55, 0.10, 1.0))
        gpu.state.line_width_set(3.0)
        batch.draw(shader)
    gpu.state.point_size_set(1.0)
    gpu.state.line_width_set(1.0)
    gpu.state.depth_test_set('LESS_EQUAL')


def draw_active_cable():
    """Highlight des aktuell aktiven Kabels: kräftige Linie + weiße
    Wegpunkt-Marken, immer sichtbar (kein Depth-Test)."""
    obj = bpy.context.active_object
    if not obj or not obj.get("cableroute") or not obj.data.splines:
        return
    pts = [tuple(p.co.xyz) for p in obj.data.splines[0].points]
    if len(pts) < 2:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.depth_test_set('NONE')
    batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": pts})
    shader.uniform_float("color", (0.10, 0.90, 1.00, 0.9))
    gpu.state.line_width_set(4.0)
    batch.draw(shader)
    batch = batch_for_shader(shader, 'POINTS', {"pos": pts})
    shader.uniform_float("color", (1.0, 1.0, 1.0, 1.0))
    gpu.state.point_size_set(10.0)
    batch.draw(shader)
    gpu.state.point_size_set(1.0)
    gpu.state.line_width_set(1.0)
    gpu.state.depth_test_set('LESS_EQUAL')


def draw_source_preview(op):
    """Vorschau-Punkt (orange) beim Platzieren einer Quelle."""
    preview = getattr(op, "_preview", None)
    if preview is None:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.depth_test_set('NONE')
    batch = batch_for_shader(shader, 'POINTS', {"pos": [tuple(preview)]})
    shader.uniform_float("color", (0.90, 0.55, 0.10, 1.0))
    gpu.state.point_size_set(12.0)
    batch.draw(shader)
    gpu.state.point_size_set(1.0)
    gpu.state.depth_test_set('LESS_EQUAL')


def draw_sources_overlay():
    """Quellen im 3D-Viewport: farbiges Quadrat + ID/Typ als Bildschirm-Overlay
    (POST_PIXEL), unabhängig von der Empty-Darstellung. Farbe nach Signal,
    Anzeige per Panel-Option ein-/ausblendbar."""
    context = bpy.context
    if not context.scene.cableroute_show_source_labels:
        return
    region = context.region
    rv3d = context.region_data
    if region is None or rv3d is None:
        return
    sources = [o for o in bpy.data.objects if o.get("cableroute_source")]
    if not sources:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    font_id = 0
    blf.size(font_id, 12)
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('NONE')
    for o in sources:
        screen = view3d_utils.location_3d_to_region_2d(
            region, rv3d, o.location
        )
        if screen is None:
            continue
        x, y = screen.x, screen.y
        color = source_color(o.get("source_type", ""))
        box = [
            (x - 5, y - 5), (x + 5, y - 5), (x + 5, y + 5),
            (x - 5, y + 5), (x - 5, y - 5),
        ]
        batch = batch_for_shader(shader, 'LINE_STRIP', {"pos": box})
        shader.uniform_float("color", color)
        batch.draw(shader)
        text = "{} {}".format(
            o.get("source_id", ""),
            o.get("label", "")
            or SOURCE_TYPE_LABELS.get(o.get("source_type", ""), ""),
        )
        blf.position(font_id, x + 9, y - 4, 0)
        blf.color(font_id, *color)
        blf.draw(font_id, text)
    gpu.state.blend_set('NONE')
    gpu.state.depth_test_set('LESS_EQUAL')


def next_cable_id():
    """Nächste freie Kabel-ID im Format K-01, K-02, ..."""
    existing = [
        o.get("cable_id", "") for o in bpy.data.objects if o.get("cableroute")
    ]
    n = 1
    while f"K-{n:02d}" in existing:
        n += 1
    return f"K-{n:02d}"


def next_source_id():
    """Nächste freie Quellen-ID im Format Q-01, Q-02, ..."""
    existing = [
        o.get("source_id", "") for o in bpy.data.objects if o.get("cableroute_source")
    ]
    n = 1
    while f"Q-{n:02d}" in existing:
        n += 1
    return f"Q-{n:02d}"


def nearest_source(pt, max_dist=0.5):
    """Nächste Quelle im Umkreis von max_dist Metern (um Stützpunkte
    beim Zeichnen an Quellen andocken zu lassen)."""
    best = None
    best_d = max_dist
    for o in bpy.data.objects:
        if not o.get("cableroute_source"):
            continue
        d = (o.location - pt).length
        if d < best_d:
            best_d = d
            best = o
    return best


GENERIC_PART_NAMES = {
    "head", "base", "yoke", "clamp", "body", "barrel", "flag", "lens",
    "pan", "tilt", "arm", "beam", "geometry", "model", "mesh", "cube",
    "plane", "cylinder", "sphere", "cone", "light", "empty",
}


def _is_generic_name(name):
    """True für GDTF-Standardteile (Head, Base, Yoke, Clamp, Body, Head_1,
    Base.002 ...). Ziffern, Punkte, Unterstriche werden ignoriert."""
    n = name.lower()
    for ch in "._- ":
        n = n.replace(ch, "")
    n = "".join(ch for ch in n if not ch.isdigit())
    return n in GENERIC_PART_NAMES


def resolve_hit_name(hit_obj, endpoint):
    """Findet einen sprechenden Namen für die getroffene Geometrie.
    Stufen: 1) Eltern-Kette bis zum ersten nicht-generischen Namen
    (BlenderDMX: Fixture-Name oberhalb von Head/Body/...),
    2) Collections mit sprechendem Namen (Fixture-Collection),
    3) nächstgelegenes sprechendes Objekt im Umkreis (Notnetz).
    Rückgabe: Name oder None."""
    # 1a) Eltern-Kette sammeln, Wurzel zuerst: Custom Properties nach
    #     Patch-/Fixture-Namen durchsuchen (BlenderDMX kann den Namen
    #     aus dem Patch dort ablegen statt im Objektnamen)
    chain = []
    obj = hit_obj
    while obj is not None:
        chain.append(obj)
        obj = obj.parent
    for o in reversed(chain):
        for k in o.keys():
            kl = k.lower()
            if "name" in kl or "fixture" in kl:
                v = o.get(k, "")
                if isinstance(v, str) and v.strip() and not _is_generic_name(v):
                    return v
    # 1b) erster sprechender Objektname in der Kette
    for o in chain:
        if not _is_generic_name(o.name):
            return o.name
    # 2) Collections entlang der Kette
    obj = hit_obj
    while obj is not None:
        for col in getattr(obj, "users_collection", ()):
            if col.name and not _is_generic_name(col.name) \
                    and not col.name.startswith(
                        ("Collection", "DMX", "CableRoute", "Scene")):
                return col.name
        obj = obj.parent
    # 3) Nächstes sprechendes Objekt in der Nähe (Fixture-Wurzel/Empty)
    best = None
    best_d = 2.0
    for o in bpy.data.objects:
        if o.get("cableroute") or o.get("cableroute_source"):
            continue
        if o.type not in ('EMPTY', 'MESH'):
            continue
        if _is_generic_name(o.name):
            continue
        d = (o.location - endpoint).length
        if d < best_d:
            best_d = d
            best = o
    if best is not None:
        return best.name
    return None


def endpoint_display_name(context, cable_obj, at_start):
    """Anschlussname eines Kabelendes, DYNAMISCH ermittelt (bleibt nach
    Edit-Mode-Korrekturen aktuell):
    0. manueller Override (from_override/to_override) – gewinnt immer
    1. nächste Quelle (bis 0,5 m) -> Bezeichnung bzw. 'Q-xx Typ'
    2. Geometrie am Endpunkt (Raycast, mehrstufige Namensauflösung)
    3. beim Zeichnen gespeicherter Name (Fallback)."""
    pts = cable_points(cable_obj)
    key = "from" if at_start else "to"
    override = cable_obj.get(key + "_override", "")
    if override:
        return override
    if not pts:
        return cable_obj.get(key, "?")
    p_end = pts[0] if at_start else pts[-1]
    src = nearest_source(p_end)
    if src is not None:
        lbl = src.get("label", "")
        if lbl:
            return lbl
        return "{} {}".format(
            src.get("source_id", "?"),
            SOURCE_TYPE_LABELS.get(src.get("source_type", ""), ""),
        )
    if len(pts) >= 2:
        prev = pts[1] if at_start else pts[-2]
        direction = p_end - prev
        if direction.length > 1e-6:
            direction.normalize()
            origin = p_end - direction * 0.05
            # WICHTIG: kein Ausblenden von Objekten hier – diese Funktion
            # läuft auch im Panel-Draw, wo Schreiben auf IDs verboten ist.
            # Trifft der Strahl stattdessen ein anderes CableRoute-Kabel,
            # greift der gespeicherte Name als Fallback.
            depsgraph = context.evaluated_depsgraph_get()
            result, _loc, _nrm, _idx, hit_obj, _m = context.scene.ray_cast(
                depsgraph, origin, direction
            )
            if result and hit_obj is not None and not hit_obj.get("cableroute") \
                    and not hit_obj.get("cableroute_source"):
                name = resolve_hit_name(hit_obj, p_end)
                if name:
                    return name
    return cable_obj.get(key, "?")


def ensure_cable_collection():
    """Sammel-Collection 'CableRoute' im Szenen-Root (eine Stelle für alle Kabel)."""
    col = bpy.data.collections.get("CableRoute")
    if col is None:
        col = bpy.data.collections.new("CableRoute")
        bpy.context.scene.collection.children.link(col)
    return col


def ensure_cable_object(context, cable_id, cable_type):
    """Erzeugt das Curve-Objekt für ein neues Kabel (einmalig)."""
    name = f"CableRoute_{cable_id}"
    curve_data = bpy.data.curves.new(name, type='CURVE')
    curve_data.dimensions = '3D'
    curve_data.resolution_u = 24
    curve_data.bevel_depth = 0.012  # Kabel im Viewport sichtbar (M1-Optik)
    obj = bpy.data.objects.new(name, curve_data)
    obj["cableroute"] = True
    obj["cable_id"] = cable_id
    obj["cable_type"] = cable_type
    obj["note"] = ""
    obj["label"] = ""  # freie Bezeichnung (Panel/CSV/Packliste/Verlegeplan)
    obj["tail"] = 0.0  # eigene Leitung des Zielfixtures, wird abgezogen
    obj.color = CABLE_COLORS.get(cable_type, (1.0, 1.0, 1.0, 1.0))
    obj.data.materials.append(ensure_type_material(cable_type))
    ensure_cable_collection().objects.link(obj)
    return obj


def update_curve_points(obj, points):
    """Schreibt die Wegpunkte als Polyline in die Curve."""
    data = obj.data
    data.splines.clear()
    spline = data.splines.new('POLY')
    spline.points.add(max(0, len(points) - 1))
    for i, p in enumerate(points):
        spline.points[i].co = (p.x, p.y, p.z, 1.0)


def cable_points(obj):
    """Liest die aktuellen Wegpunkte aus der Curve (auch nach Edit-Mode-Änderungen)."""
    if not obj.data.splines:
        return []
    return [Vector(p.co.xyz) for p in obj.data.splines[0].points]


def classify_segment(a, b):
    """Klassifiziert ein Teilstück (M1 nur Info; Catenary folgt in M2)."""
    d = b - a
    length = d.length
    if length < 1e-9:
        return "punkt"
    vertical_ratio = abs(d.z) / length
    if vertical_ratio > 0.95:
        return "vertikal"
    if vertical_ratio < 0.05:
        return "horizontal"
    return "diagonal"


def cable_length(obj, slack=1.0):
    """Rohe Länge (Summe der Segmentlängen) und Länge inkl. Schlaffaktor."""
    raw = polyline_length(cable_points(obj))
    return raw, raw * slack


def effective_length(obj, with_slack):
    """Benötigte Leitungslänge abzüglich der eigenen Leitung am Ziel
    (z. B. Leonardo-Scheinwerfer mit ca. 4-5 m Kabel)."""
    try:
        tail = float(obj.get("tail", 0.0))
    except (TypeError, ValueError):
        tail = 0.0
    return max(0.0, with_slack - tail)


def parse_lengths(value):
    """'10, 5, 3' -> [10.0, 5.0, 3.0]. Ungültige Einträge werden ignoriert."""
    lengths = []
    for part in value.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip().lower().rstrip("m").strip()
        if not part:
            continue
        try:
            length = float(part)
        except ValueError:
            continue
        if length > 0:
            lengths.append(length)
    return sorted(set(lengths), reverse=True)


def lengths_for_type(scene, cable_type):
    """Normallängen des Inventars für einen Kabeltyp."""
    if cable_type == 'STROM':
        return parse_lengths(scene.cableroute_lengths_strom)
    if cable_type == 'DMX':
        return parse_lengths(scene.cableroute_lengths_dmx)
    if cable_type == 'XLR':
        return parse_lengths(scene.cableroute_lengths_xlr)
    if cable_type == 'AES50':
        return parse_lengths(scene.cableroute_lengths_aes50)
    return []


def split_lengths(needed, lengths):
    """Zerlegt einen Bedarf in Normallängen: möglichst WENIG Teile,
    bei gleicher Teilezahl minimaler Überhang (dynamische Programmierung
    auf einem 0,1-m-Raster). Der alte Greedy nahm lokal das größte
    gerade passende Teil und lieferte für 9 m '5+3+3' – richtig ist
    '10' (ein Teil, 1 m Reserve). Rückgabe: Liste (absteigend),
    deren Summe >= needed."""
    if not lengths or needed <= 0:
        return []
    usable = sorted({round(float(l) * 10) for l in lengths if float(l) > 0})
    if not usable:
        return []
    scaled = needed * 10.0
    n = int(scaled)
    if scaled - n > 1e-9:
        n += 1
    limit = n + usable[-1]
    INF = 1 << 30
    dp = [INF] * (limit + 1)
    choice = [0] * (limit + 1)
    dp[0] = 0
    for s in range(1, limit + 1):
        best = INF
        best_l = 0
        for l in usable:
            if l > s:
                break
            if dp[s - l] + 1 < best:
                best = dp[s - l] + 1
                best_l = l
        dp[s] = best
        choice[s] = best_l
    # Beste erreichbare Summe >= Bedarf: erst Teilezahl, dann Überhang
    best_s = -1
    for s in range(n, limit + 1):
        if dp[s] < INF and (best_s == -1 or (dp[s], s) < (dp[best_s], best_s)):
            best_s = s
    if best_s == -1:
        # Sicherheitsnetz (mit positiven Längen unerreichbar): kürzeste
        # Länge wiederholen, bis der Bedarf gedeckt ist
        p = usable[0]
        return [p / 10.0] * ((n + p - 1) // p)
    parts = []
    s = best_s
    while s > 0:
        l = choice[s]
        parts.append(l / 10.0)
        s -= l
    parts.sort(reverse=True)
    return parts


def parse_split_override(text):
    """Parst eine manuelle Aufteilung in Längen. Formate:
    '10' oder '10.5' (eine Länge), '10 + 5' oder '10, 5' (Summanden),
    '2x10' (Mehrfach). Punkt als Dezimaltrenner, 'm' wird ignoriert.
    Rückgabe: Liste von Längen oder None, wenn nicht parsebar."""
    parts = []
    for token in text.replace(",", "+").lower().split("+"):
        token = token.replace("m", "").strip()
        if not token:
            continue
        if "x" in token:
            n_str, _, len_str = token.partition("x")
            try:
                n = int(n_str.strip())
                length = float(len_str.strip())
            except ValueError:
                return None
            if n < 1 or n > 100:
                return None
            parts.extend([length] * n)
        else:
            try:
                parts.append(float(token))
            except ValueError:
                return None
    return parts or None


def cable_split_parts(obj, needed, lengths):
    """Aufteilung eines Kabels in Normallängen: manueller Override
    (Custom Property 'split_override', z. B. '10' oder '2x10 + 5')
    gewinnt, sonst automatische Aufteilung. Der Override deckt den Fall
    ab, dass die berechnete Länge knapp über einer Normallänge liegt,
    es aber praktisch passt."""
    ov = obj.get("split_override", "")
    if isinstance(ov, str) and ov.strip():
        parts = parse_split_override(ov)
        if parts:
            return parts
    return split_lengths(needed, lengths)


def stock_for_type(scene, ctype):
    """Lagerbestand als Stueckzaehler {Laenge: Anzahl}. Syntax wie beim
    Aufteilungs-Override: '4x15, 8x10, 6x5' (jede Laenge = ein Kabel).
    Leere oder unparsebare Angabe = nichts im Lager erfasst."""
    prop = {
        "STROM": "cableroute_stock_strom",
        "DMX": "cableroute_stock_dmx",
        "XLR": "cableroute_stock_xlr",
        "AES50": "cableroute_stock_aes50",
    }.get(ctype)
    if not prop:
        return {}
    text = (getattr(scene, prop, "") or "").strip()
    if not text:
        return {}
    parts = parse_split_override(text)
    if not parts:
        return {}
    counts = {}
    for p in parts:
        counts[p] = counts.get(p, 0) + 1
    return counts


def format_parts(parts):
    """[10.0, 5.0, 3.0] -> '10 m + 5 m + 3 m'."""
    if not parts:
        return "–"
    return " + ".join(f"{p:g} m" for p in parts)


# ---------------------------------------------------------------------------
# Operatoren
# ---------------------------------------------------------------------------

class CABLEROUTE_OT_draw(bpy.types.Operator):
    """Kabel zeichnen: Klick setzt Wegpunkt, Rechtsklick/Enter beendet, Esc bricht ab"""
    bl_idname = "cableroute.draw"
    bl_label = "Kabel zeichnen"
    bl_options = {'REGISTER'}

    def invoke(self, context, _event):
        self.points = []
        self.start_name = ""
        self.end_name = ""
        self._snapped_source = None
        self.cable_obj = None
        self._preview = None
        self._draw_handle = bpy.types.SpaceView3D.draw_handler_add(
            draw_cable_preview, (self,), 'WINDOW', 'POST_VIEW'
        )
        # Selektion aufheben, Highlight zurücknehmen
        for o in context.selected_objects:
            o.select_set(False)
        context.view_layer.objects.active = None
        for area in context.window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        self.cable_type = context.scene.cableroute_type
        text = (
            "CableRoute: Klick = Wegpunkt | Shift = Quelle ignorieren | "
            "Rechtsklick/Enter = fertig | Esc = Abbrechen"
        )
        context.area.header_text_set(text)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _remove_draw(self):
        if getattr(self, "_draw_handle", None) is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handle, 'WINDOW')
            self._draw_handle = None

    def modal(self, context, event):
        if context.area is None:
            self._remove_draw()
            return {'CANCELLED'}

        if event.type == 'MOUSEMOVE':
            pt, target = pick_point(context, event)
            self._snapped_source = None
            if pt is not None and not event.shift:
                src = nearest_source(pt)
                if src is not None:
                    pt = src.location.copy()
                    target = src.name
                    self._snapped_source = src
            self._preview = pt
            if pt is not None and self.points:
                seg = (pt - self.points[-1]).length
                total = polyline_length(self.points) + seg
                context.area.header_text_set(
                    f"CableRoute: Ziel {target} | "
                    f"Segment {seg:.2f} m | Gesamt {total:.2f} m | "
                    "Rechtsklick/Enter = fertig | Esc = Abbrechen"
                )
            elif pt is not None:
                context.area.header_text_set(
                    f"CableRoute: Ziel {target} | "
                    "Klick = ersten Wegpunkt setzen | Esc = Abbrechen"
                )
            context.area.tag_redraw()
            return {'PASS_THROUGH'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            pt, target = pick_point(context, event)
            if pt is None:
                self.report(
                    {'WARNING'},
                    "Kein Punkt getroffen (Geometrie nötig; "
                    "Boden-Fallback ggf. im Panel aktivieren)"
                )
                return {'RUNNING_MODAL'}
            src = None if event.shift else nearest_source(pt)
            if src is not None:
                pt = src.location.copy()
                target = src.name
            self.points.append(pt)
            # Start und Ziel automatisch erfassen (Objekt- oder Quellenname)
            if len(self.points) == 1:
                self.start_name = target
            self.end_name = target
            if self.cable_obj is None:
                cable_id = next_cable_id()
                self.cable_obj = ensure_cable_object(context, cable_id, self.cable_type)
                self.cable_obj.select_set(False)
            update_curve_points(self.cable_obj, self.points)
            raw = polyline_length(self.points)
            context.area.header_text_set(
                f"CableRoute {self.cable_obj.get('cable_id', '')}: "
                f"{len(self.points)} Punkte | {raw:.2f} m | "
                "Rechtsklick/Enter = fertig | Esc = Abbrechen"
            )
            context.area.tag_redraw()
            return {'RUNNING_MODAL'}

        if event.type in {'RIGHTMOUSE', 'RET', 'NUMPAD_ENTER', 'SPACE'} and event.value == 'PRESS':
            self._remove_draw()
            context.area.header_text_set(text="")
            if self.cable_obj is None or len(self.points) < 2:
                if self.cable_obj:
                    bpy.data.objects.remove(self.cable_obj, do_unlink=True)
                self.report({'WARNING'}, "Zu wenige Wegpunkte, kein Kabel erzeugt")
                return {'CANCELLED'}
            self.finish(context)
            return {'FINISHED'}

        if event.type == 'ESC' and event.value == 'PRESS':
            self._remove_draw()
            context.area.header_text_set(text="")
            if self.cable_obj:
                bpy.data.objects.remove(self.cable_obj, do_unlink=True)
            self.report({'INFO'}, "Kabelzeichnen abgebrochen")
            return {'CANCELLED'}

        return {'PASS_THROUGH'}

    def finish(self, context):
        raw, with_slack = cable_length(self.cable_obj, context.scene.cableroute_slack)
        self.cable_obj["length_raw"] = round(raw, 3)
        self.cable_obj["length_slack"] = round(with_slack, 3)
        self.cable_obj["from"] = self.start_name
        self.cable_obj["to"] = self.end_name
        segments = [
            classify_segment(self.points[i], self.points[i + 1])
            for i in range(len(self.points) - 1)
        ]
        self.report(
            {'INFO'},
            f"{self.cable_obj.get('cable_id', '')} angelegt: "
            f"{raw:.2f} m roh, {with_slack:.2f} m mit Faktor "
            f"({segments.count('vertikal')}x vertikal, "
            f"{segments.count('horizontal')}x horizontal, "
            f"{segments.count('diagonal')}x diagonal)"
        )


class CABLEROUTE_OT_export(bpy.types.Operator):
    """Kabelliste aller CableRoute-Kabel als CSV exportieren (LibreOffice-tauglich)"""
    bl_idname = "cableroute.export"
    bl_label = "Kabelliste exportieren (CSV)"

    def execute(self, context):
        cables = [o for o in bpy.data.objects if o.get("cableroute")]
        if not cables:
            self.report({'WARNING'}, "Keine CableRoute-Kabel in der Szene")
            return {'CANCELLED'}
        cables.sort(key=lambda o: o.get("cable_id", ""))

        blend_path = bpy.path.abspath("//") if bpy.data.filepath else ""
        if blend_path:
            path = os.path.join(blend_path, "cableroute.csv")
        else:
            path = os.path.join(os.path.expanduser("~"), "cableroute.csv")

        slack = context.scene.cableroute_slack
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow([
                "Kabel-ID", "Bezeichnung", "Typ", "Von", "Nach", "Herkunft",
                "Länge roh (m)",
                f"Länge mit Faktor {slack:.2f} (m)", "Fixture-Leitung (m)",
                "Aufteilung", "Notiz",
            ])
            for obj in cables:
                raw, with_slack = cable_length(obj, slack)
                tail = float(obj.get("tail", 0.0) or 0.0)
                parts = cable_split_parts(
                    obj,
                    effective_length(obj, with_slack),
                    lengths_for_type(context.scene, obj.get("cable_type", "")),
                )
                writer.writerow([
                    obj.get("cable_id", ""),
                    obj.get("label", ""),
                    obj.get("cable_type", ""),
                    endpoint_display_name(context, obj, True),
                    endpoint_display_name(context, obj, False),
                    "Venue" if obj.get("venue") else "Eigen",
                    f"{raw:.2f}".replace(".", ","),
                    f"{with_slack:.2f}".replace(".", ","),
                    f"{tail:.2f}".replace(".", ","),
                    format_parts(parts).replace(".", ","),
                    obj.get("note", ""),
                ])
        self.report({'INFO'}, f"{len(cables)} Kabel exportiert: {path}")
        return {'FINISHED'}


class CABLEROUTE_OT_select_cable(bpy.types.Operator):
    """Ein CableRoute-Kabel selektieren und aktivieren (aus der Panel-Liste)"""
    bl_idname = "cableroute.select_cable"
    bl_label = "Kabel auswählen"
    bl_options = {'REGISTER', 'UNDO'}

    target: bpy.props.StringProperty()

    def execute(self, context):
        obj = bpy.data.objects.get(self.target)
        if obj is None:
            self.report({'WARNING'}, "Kabel nicht mehr vorhanden")
            return {'CANCELLED'}
        # Fehlende Custom Properties nachziehen (ältere Kabel), damit
        # das Panel ohne Fehler darauf zugreifen kann
        for key, default in (("tail", 0.0), ("label", ""), ("note", ""),
                             ("split_override", ""), ("venue", False)):
            if key not in obj:
                obj[key] = default
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        for area in context.window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
        return {'FINISHED'}


class CABLEROUTE_OT_delete_cable(bpy.types.Operator):
    """CableRoute-Kabel löschen (Papierkorb in der Panel-Liste)"""
    bl_idname = "cableroute.delete_cable"
    bl_label = "Kabel löschen"
    bl_options = {'REGISTER', 'UNDO'}

    target: bpy.props.StringProperty()

    def execute(self, context):
        obj = bpy.data.objects.get(self.target)
        if obj is None:
            return {'CANCELLED'}
        name = obj.get("cable_id", obj.name)
        bpy.data.objects.remove(obj, do_unlink=True)
        self.report({'INFO'}, f"{name} geloescht")
        return {'FINISHED'}


class CABLEROUTE_OT_packlist(bpy.types.Operator):
    """Druckbare Packliste (HTML) aller CableRoute-Kabel erzeugen"""
    bl_idname = "cableroute.packlist"
    bl_label = "Packliste (HTML)"

    def execute(self, context):
        scene = context.scene
        slack = scene.cableroute_slack
        cables = [o for o in bpy.data.objects if o.get("cableroute")]
        if not cables:
            self.report({'WARNING'}, "Keine CableRoute-Kabel in der Szene")
            return {'CANCELLED'}
        cables.sort(key=lambda o: o.get("cable_id", ""))

        blend_path = bpy.path.abspath("//") if bpy.data.filepath else ""
        base = blend_path if blend_path else os.path.expanduser("~") + os.sep
        path = os.path.join(base, "cableroute_packliste.html")

        # Aufteilung je Kabel + Zusammenfassung je Typ
        rows = []
        summary = {}
        for obj in cables:
            ctype = obj.get("cable_type", "?")
            raw, with_slack = cable_length(obj, slack)
            tail = float(obj.get("tail", 0.0) or 0.0)
            parts = cable_split_parts(
                obj,
                effective_length(obj, with_slack),
                lengths_for_type(scene, ctype),
            )
            is_venue = bool(obj.get("venue"))
            if not is_venue:
                for p in parts:
                    per_type = summary.setdefault(ctype, {})
                    per_type[p] = per_type.get(p, 0) + 1
            rows.append({
                "id": obj.get("cable_id", "?"),
                "label": obj.get("label", ""),
                "typ": ctype,
                "venue": is_venue,
                "von": endpoint_display_name(context, obj, True),
                "nach": endpoint_display_name(context, obj, False),
                "raw": raw,
                "slack": with_slack,
                "tail": tail,
                "teile": parts,
                "note": obj.get("note", ""),
            })

        def esc(value):
            return html.escape(str(value))

        lines = [
            "<!DOCTYPE html>",
            '<html lang="de"><head><meta charset="utf-8">',
            "<title>CableRoute Packliste</title>",
            "<style>",
            "body { font-family: sans-serif; margin: 2em; }",
            "h1 { font-size: 1.4em; } h2 { font-size: 1.1em; margin-top: 1.5em; }",
            "table { border-collapse: collapse; margin-top: 0.5em; }",
            "th, td { border: 1px solid #999; padding: 4px 10px; text-align: left; }",
            "th { background: #eee; }",
            ".num { text-align: right; }",
            "small { color: #666; }",
            "</style></head><body>",
            "<h1>CableRoute Packliste</h1>",
            f"<small>Schlaffaktor {slack:.2f} | {len(cables)} Kabel</small>",
            "<h2>Zusammenfassung (einpacken!)</h2>",
        ]
        if summary:
            lines.append("<table><tr><th>Typ</th><th>Normallänge</th><th>Anzahl</th></tr>")
            for ctype in sorted(summary):
                for length in sorted(summary[ctype], reverse=True):
                    count = summary[ctype][length]
                    lines.append(
                        f"<tr><td>{esc(CABLE_TYPE_LABELS.get(ctype, ctype))}</td>"
                        f"<td class='num'>{length:g} m</td>"
                        f"<td class='num'>{count}x</td></tr>"
                    )
            lines.append("</table>")
        else:
            lines.append("<p>Keine Normallängen konfiguriert.</p>")

        # Bestand & Beschaffung: Bedarf (nur eigene Kabel) gegen Lagerbestand
        lines.append("<h2>Bestand &amp; Beschaffung</h2>")
        any_stock = any(stock_for_type(scene, ct) for ct in summary)
        if not any_stock:
            lines.append(
                "<p><small>Kein Lagerbestand erfasst (Panel → Einstellungen → "
                "Lagerbestand, z. B. '4x15, 8x10'). Ohne Bestand ist alles "
                "unten als zu beschaffen aufgeführt.</small></p>"
            )
        lines.append(
            "<table><tr><th>Typ</th><th>Länge</th><th>Bedarf</th>"
            "<th>Lager</th><th>Beschaffung / Reserve</th></tr>"
        )
        for ctype in sorted(summary):
            stock = stock_for_type(scene, ctype)
            lengths = sorted(set(list(summary[ctype]) + list(stock)), reverse=True)
            for length in lengths:
                need = summary[ctype].get(length, 0)
                have = stock.get(length, 0)
                if need > have:
                    diff = f"<strong>kaufen/mieten: {need - have}x</strong>"
                elif have > need:
                    diff = f"{have - need}x Reserve"
                else:
                    diff = "OK"
                lines.append(
                    f"<tr><td>{esc(CABLE_TYPE_LABELS.get(ctype, ctype))}</td>"
                    f"<td class='num'>{length:g} m</td>"
                    f"<td class='num'>{need}x</td>"
                    f"<td class='num'>{have}x</td>"
                    f"<td>{diff}</td></tr>"
                )
        lines.append("</table>")

        # Venue-Kabel: liegen vor Ort, nicht einpacken, kein Eigenbedarf
        venue_rows = [r for r in rows if r.get("venue")]
        if venue_rows:
            lines.append("<h2>Vor Ort (Venue-Kabel, nicht einpacken)</h2>")
            lines.append("<table><tr><th>ID</th><th>Von → Nach</th><th>Aufteilung</th></tr>")
            for r in venue_rows:
                lines.append(
                    f"<tr><td>{esc(r['id'])}</td>"
                    f"<td>{esc(r['von'])} → {esc(r['nach'])}</td>"
                    f"<td>{esc(format_parts(r['teile']))}</td></tr>"
                )
            lines.append("</table>")

        dosen = scene.cableroute_dosen
        if dosen > 0:
            lines.append("<h2>Weitere Hardware</h2>")
            lines.append(
                f"<p>3-er Dosen (Schuko-Verteiler inkl. ca. 1,2 m Kabel): {dosen}x</p>"
            )

        lines.append("<h2>Kabel im Einzelnen</h2>")
        lines.append(
            "<table><tr><th>ID</th><th>Typ</th><th>Von</th><th>Nach</th>"
            "<th>Roh (m)</th><th>Mit Faktor (m)</th><th>Fixture (m)</th>"
            "<th>Aufteilung</th><th>Notiz</th></tr>"
        )
        for r in rows:
            id_txt = r["id"] + ((" – " + r["label"]) if r["label"] else "")
            lines.append(
                f"<tr><td>{esc(id_txt)}</td>"
                f"<td>{esc(CABLE_TYPE_LABELS.get(r['typ'], r['typ']))}</td>"
                f"<td>{esc(r['von'])}</td><td>{esc(r['nach'])}</td>"
                f"<td class='num'>{r['raw']:.2f}</td>"
                f"<td class='num'>{r['slack']:.2f}</td>"
                f"<td class='num'>{r['tail']:.2f}</td>"
                f"<td>{esc(format_parts(r['teile']))}</td>"
                f"<td>{esc(r['note'])}</td></tr>"
            )
        lines.append("</table></body></html>")

        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        self.report({'INFO'}, f"Packliste geschrieben: {path}")
        return {'FINISHED'}


# ---------------------------------------------------------------------------
# 2D-Plots (Helfer-Plan)
# ---------------------------------------------------------------------------

PLOT_VARIANT_LABELS = {'A': "Anschlussplan", 'B': "Grundriss"}


def _hex_color(rgba):
    """(r, g, b, a) 0..1 -> '#RRGGBB'."""
    return "#{:02X}{:02X}{:02X}".format(
        int(rgba[0] * 255), int(rgba[1] * 255), int(rgba[2] * 255)
    )


def _cable_2d_points(obj):
    """X/Y-Projektion der Wegpunkte (Draufsicht)."""
    return [(p.x, p.y) for p in cable_points(obj)]


def _orthogonal_path(pts):
    """Rechtwinklige Route: pro Punktelpaar horizontal, dann vertikal;
    kollineare Teilstücke werden zusammengefasst."""
    path = [pts[0]]
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        if abs(x1 - x0) > 1e-6:
            path.append((x1, y0))
        if abs(y1 - y0) > 1e-6:
            path.append((x1, y1))
    out = [path[0]]
    for p in path[1:]:
        if abs(out[-1][0] - p[0]) < 1e-9 and abs(out[-1][1] - p[1]) < 1e-9:
            continue
        if len(out) >= 2:
            ax, ay = out[-2]
            bx, by = out[-1]
            same_col = abs(ax - bx) < 1e-9 and abs(bx - p[0]) < 1e-9
            same_row = abs(ay - by) < 1e-9 and abs(by - p[1]) < 1e-9
            if same_col or same_row:
                out[-1] = p
                continue
        out.append(p)
    return out


def _room_bounds():
    """Vereinigungs-Rechteck aller sichtbaren Meshes (ohne Kabel) in X/Y."""
    xs, ys = [], []
    for o in bpy.data.objects:
        if o.type != 'MESH' or o.get("cableroute"):
            continue
        if o.hide_viewport or not o.visible_get():
            continue
        for corner in o.bound_box:
            w = o.matrix_world @ Vector(corner)
            xs.append(w.x)
            ys.append(w.y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


_LABEL_DIRS = [
    (1, 0), (1, 1), (0, 1), (-1, 1),
    (-1, 0), (-1, -1), (0, -1), (1, -1),
]


def _segment_hits_rect(x1, y1, x2, y2, rx1, ry1, rx2, ry2, pad=1.0):
    """True, wenn das Liniensegment das Rechteck (mit Padding) schneidet
    oder voll in ihm liegt (Liang-Barsky)."""
    rx1 -= pad
    ry1 -= pad
    rx2 += pad
    ry2 += pad
    if (max(x1, x2) < rx1 or min(x1, x2) > rx2
            or max(y1, y2) < ry1 or min(y1, y2) > ry2):
        return False
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - rx1), (dx, rx2 - x1),
                 (-dy, y1 - ry1), (dy, ry2 - y1)):
        if p == 0:
            if q < 0:
                return False
        else:
            r = q / p
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return True


def _place_label(anchor, w, h, placed, segments, page_w, page_h):
    """Überlappungsfreie Label-Position (Greedy): 8 Richtungen x steigende
    Radien, Kollision gegen platzierte Boxen, Kabelsegmente und Blattrand.
    Rückgabe: (x, y, x2, y2) oder None."""
    for radius in (14, 20, 28, 40, 60, 90, 130):
        for dx, dy in _LABEL_DIRS:
            cx = anchor[0] + dx * radius
            cy = anchor[1] + dy * radius
            x = cx - w / 2
            y = cy - h / 2
            if x < 4 or y < 4 or x + w > page_w - 4 or y + h > page_h - 4:
                continue
            box = (x, y, x + w, y + h)
            clash = False
            for b in placed:
                if not (box[2] + 1.5 < b[0] or b[2] + 1.5 < box[0]
                        or box[3] + 1.5 < b[1] or b[3] + 1.5 < box[1]):
                    clash = True
                    break
            if clash:
                continue
            if segments:
                hit = False
                for seg in segments:
                    for i in range(len(seg) - 1):
                        if _segment_hits_rect(
                                seg[i][0], seg[i][1],
                                seg[i + 1][0], seg[i + 1][1],
                                box[0], box[1], box[2], box[3]):
                            hit = True
                            break
                    if hit:
                        break
                if hit:
                    continue
            return box
    return None


def _label_box_size(text, font=2.8):
    """Geschätzte Labelbox-Größe in mm (kompakt)."""
    return 1.8 + len(text) * font * 0.58, font + 2.6


def build_plot_svg(context, cable_type, variant, cables):
    """Erzeugt das SVG eines Planblatts (eine Variante, ein Kabeltyp).
    Rückgabe: SVG-String oder None, wenn nichts zeichenbar ist."""
    scene = context.scene
    slack = scene.cableroute_slack
    page_w, page_h = (297.0, 210.0) if scene.cableroute_plot_format == 'A4' else (420.0, 297.0)
    margin = 15.0
    header_h = 20.0

    data = []
    for obj in cables:
        pts = _cable_2d_points(obj)
        if len(pts) < 2:
            continue
        if variant == 'A':
            pts = _orthogonal_path(pts)
        raw, with_slack = cable_length(obj, slack)
        lbl = obj.get("label", "")
        data.append({
            "pts": pts,
            # Kompakt: ID, Bezeichnung (falls gesetzt), Länge. Von/Nach
            # stehen im CSV und Packliste; hier verdeckt der Schriftkasten
            # sonst die Leitungen, die er beschriftet.
            "label": "{}{}{:.1f} m".format(
                obj.get("cable_id", "?"),
                (" " + lbl + " · ") if lbl else " · ",
                with_slack,
            ),
        })
    if not data:
        return None

    rb = _room_bounds()
    xs = [p[0] for d in data for p in d["pts"]]
    ys = [p[1] for d in data for p in d["pts"]]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    if rb:
        minx = min(minx, rb[0])
        miny = min(miny, rb[1])
        maxx = max(maxx, rb[2])
        maxy = max(maxy, rb[3])
    spanx = max(maxx - minx, 0.5)
    spany = max(maxy - miny, 0.5)
    usable_w = page_w - 2 * margin
    usable_h = page_h - 2 * margin - header_h
    scale = min(usable_w / spanx, usable_h / spany)

    def X(x):
        return margin + (x - minx) * scale

    def Y(y):
        return margin + header_h + (maxy - y) * scale

    color = _hex_color(CABLE_COLORS.get(cable_type, (0.2, 0.2, 0.2, 1.0)))
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="{:.0f}mm" height="{:.0f}mm" '
        'viewBox="0 0 {:.0f} {:.0f}" font-family="DejaVu Sans, sans-serif">'.format(
            page_w, page_h, page_w, page_h),
        '<rect x="0" y="0" width="{:.0f}" height="{:.0f}" fill="#FFFFFF"/>'.format(page_w, page_h),
    ]
    title = scene.cableroute_plot_title or bpy.path.basename(bpy.data.filepath) or "CableRoute"
    parts.append(
        '<text x="{:.0f}" y="{:.0f}" font-size="7" font-weight="bold" fill="#111111">'
        'Kabel-Verlegeplan · {} · {} ({})</text>'.format(
            margin, margin + 6,
            CABLE_TYPE_LABELS.get(cable_type, cable_type), title,
            PLOT_VARIANT_LABELS.get(variant, variant),
        )
    )
    if rb:
        parts.append(
            '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" fill="none" '
            'stroke="#999999" stroke-width="0.6"/>'.format(
                X(rb[0]), Y(rb[3]), (rb[2] - rb[0]) * scale, (rb[3] - rb[1]) * scale)
        )
    # Quellen als kleine Quadrate mit Beschriftung (Farbe nach Signal)
    for o in bpy.data.objects:
        if not o.get("cableroute_source"):
            continue
        sx, sy = X(o.location.x), Y(o.location.y)
        src_hex = _hex_color(source_color(o.get("source_type", "")))
        parts.append(
            '<rect x="{:.1f}" y="{:.1f}" width="3" height="3" fill="{}"/>'.format(
                sx - 1.5, sy - 1.5, src_hex)
        )
        parts.append(
            '<text x="{:.1f}" y="{:.1f}" font-size="3" fill="{}">{}</text>'.format(
                sx + 2.5, sy + 1.0, src_hex,
                html.escape("{} {}".format(
                    o.get("source_id", ""),
                    o.get("label", "")
                    or SOURCE_TYPE_LABELS.get(o.get("source_type", ""), ""),
                )),
            )
        )
    for d in data:
        p = " ".join("{:.1f},{:.1f}".format(X(px), Y(py)) for px, py in d["pts"])
        parts.append(
            '<polyline points="{}" fill="none" stroke="{}" stroke-width="1.6" '
            'stroke-linejoin="round"/>'.format(p, color)
        )
    # Labels: Kabel mit vielen Wegpunkten zuerst (brauchen die besten Plätze)
    data.sort(key=lambda d: -len(d["pts"]))
    segments = [
        [(X(px), Y(py)) for px, py in d["pts"]] for d in data
    ]
    placed = []
    for d in data:
        mid = d["pts"][len(d["pts"]) // 2]
        anchor = (X(mid[0]), Y(mid[1]))
        w, h = _label_box_size(d["label"])
        box = _place_label(anchor, w, h, placed, segments, page_w, page_h)
        if box is None:
            # Notfall: wenigstens nicht andere Schriftkästen verdecken
            box = _place_label(anchor, w, h, placed, None, page_w, page_h)
        if box is None:
            continue
        placed.append(box)
        bx, by = box[0], box[1]
        parts.append(
            '<line x1="{:.1f}" y1="{:.1f}" x2="{:.1f}" y2="{:.1f}" stroke="#666666" '
            'stroke-width="0.4" stroke-dasharray="2 1.5"/>'.format(
                anchor[0], anchor[1], bx + w / 2, by + h / 2)
        )
        parts.append(
            '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" fill="#FFFFFF" '
            'stroke="{}" stroke-width="0.7"/>'.format(bx, by, w, h, color)
        )
        parts.append(
            '<text x="{:.1f}" y="{:.1f}" font-size="3.5" fill="{}">{}</text>'.format(
                bx + 1.5, by + h - 2.2, color, html.escape(d["label"]))
        )
    # Maßstabsbalken (schöne runde Meterzahl)
    for m in (1, 2, 5, 10, 20, 50, 100):
        if m * scale >= 60.0:
            break
    y_bar = page_h - 10.0
    parts.append(
        '<line x1="{:.1f}" y1="{:.1f}" x2="{:.1f}" y2="{:.1f}" stroke="#111111" '
        'stroke-width="0.8"/>'.format(margin, y_bar, margin + m * scale, y_bar)
    )
    parts.append(
        '<text x="{:.1f}" y="{:.1f}" font-size="4" fill="#111111">{} m</text>'.format(
            margin + m * scale + 3, y_bar + 1.5, m)
    )
    parts.append('</svg>')
    return "\n".join(parts)


def build_wiring_svg(context, cable_type, cables):
    """Anschlussplan (Variante A): stark abstrahiertes Verdrahtungsdiagramm.
    Anschlüsse links (Quellen/Start), Ziele rechts, jede Leitung bekommt
    ihren eigenen vertikalen Kanal -> nebeneinanderliegende Leitungen
    haben garantiert Abstand, Beschriftung liegt im Kanal und verdeckt
    nichts. Keine Raumgeometrie, keine Maßstabsbezüge."""
    scene = context.scene
    slack = scene.cableroute_slack
    page_w, page_h = (297.0, 210.0) if scene.cableroute_plot_format == 'A4' else (420.0, 297.0)
    margin = 15.0
    header_h = 20.0

    items = []
    for obj in cables:
        raw, with_slack = cable_length(obj, slack)
        items.append({
            "id": obj.get("cable_id", "?"),
            "label": obj.get("label", ""),
            "von": endpoint_display_name(context, obj, True),
            "nach": endpoint_display_name(context, obj, False),
            "len": with_slack,
        })
    if not items:
        return None

    # Eindeutige Anschlusspunkte links/rechts (in Reihenfolge des Auftretens)
    left_names, right_names = [], []
    for it in items:
        if it["von"] not in left_names:
            left_names.append(it["von"])
        if it["nach"] not in right_names:
            right_names.append(it["nach"])
    left_row = {n: i for i, n in enumerate(left_names)}
    right_row = {n: i for i, n in enumerate(right_names)}

    n_rows = max(len(left_names), len(right_names), 1)
    top = margin + header_h
    usable_h = page_h - 2 * margin - header_h
    row_h = usable_h / n_rows
    box_h = min(row_h * 0.72, 11.0)
    font = min(box_h * 0.40, 3.4)

    col_w = 68.0
    left_x = margin
    right_x = page_w - margin - col_w
    field_x0 = left_x + col_w + 5.0
    field_x1 = right_x - 5.0
    field_w = field_x1 - field_x0
    max_chars = max(int(col_w / (font * 0.58)), 8)

    color = _hex_color(CABLE_COLORS.get(cable_type, (0.2, 0.2, 0.2, 1.0)))
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="{:.0f}mm" height="{:.0f}mm" '
        'viewBox="0 0 {:.0f} {:.0f}" font-family="DejaVu Sans, sans-serif">'.format(
            page_w, page_h, page_w, page_h),
        '<rect x="0" y="0" width="{:.0f}" height="{:.0f}" fill="#FFFFFF"/>'.format(page_w, page_h),
    ]
    title = scene.cableroute_plot_title or bpy.path.basename(bpy.data.filepath) or "CableRoute"
    parts.append(
        '<text x="{:.0f}" y="{:.0f}" font-size="7" font-weight="bold" fill="#111111">'
        'Kabel-Verlegeplan · {} · {} (Anschlussplan)</text>'.format(
            margin, margin + 6,
            CABLE_TYPE_LABELS.get(cable_type, cable_type), title,
        )
    )

    def trunc(name):
        return name if len(name) <= max_chars else name[: max_chars - 1] + "…"

    def row_center(i):
        return top + row_h * (i + 0.5)

    # Anschlussboxen links
    for name, i in left_row.items():
        y = row_center(i)
        parts.append(
            '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" fill="none" '
            'stroke="#444444" stroke-width="0.7"/>'.format(left_x, y - box_h / 2, col_w, box_h)
        )
        parts.append(
            '<text x="{:.1f}" y="{:.1f}" font-size="{:.1f}" fill="#222222">{}</text>'.format(
                left_x + 2, y + font * 0.36, font, html.escape(trunc(name)))
        )
    # Anschlussboxen rechts
    for name, i in right_row.items():
        y = row_center(i)
        parts.append(
            '<rect x="{:.1f}" y="{:.1f}" width="{:.1f}" height="{:.1f}" fill="none" '
            'stroke="#444444" stroke-width="0.7"/>'.format(right_x, y - box_h / 2, col_w, box_h)
        )
        parts.append(
            '<text x="{:.1f}" y="{:.1f}" font-size="{:.1f}" fill="#222222">{}</text>'.format(
                right_x + 2, y + font * 0.36, font, html.escape(trunc(name)))
        )

    # Leitungen: jede im eigenen vertikalen Kanal
    exits = {}
    for it in items:
        exits[it["von"]] = exits.get(it["von"], 0) + 1
    seen = {}
    for idx, it in enumerate(items):
        k = seen.get(it["von"], 0)
        seen[it["von"]] = k + 1
        ys = row_center(left_row[it["von"]]) + (k - (exits[it["von"]] - 1) / 2.0) * 2.4
        ye = row_center(right_row[it["nach"]])
        x_ch = field_x0 + field_w * (idx + 1) / (len(items) + 1)
        pts = [
            (left_x + col_w, ys),
            (x_ch, ys),
            (x_ch, ye),
            (right_x, ye),
        ]
        p = " ".join("{:.1f},{:.1f}".format(px, py) for px, py in pts)
        parts.append(
            '<polyline points="{}" fill="none" stroke="{}" stroke-width="1.5" '
            'stroke-linejoin="round"/>'.format(p, color)
        )
        # Verbindungspunkte
        parts.append(
            '<circle cx="{:.1f}" cy="{:.1f}" r="1.1" fill="{}"/>'.format(
                left_x + col_w, ys, color)
        )
        parts.append(
            '<circle cx="{:.1f}" cy="{:.1f}" r="1.1" fill="{}"/>'.format(
                right_x, ye, color)
        )
        # Beschriftung vertikal im eigenen Kanal (kann niemanden verdecken)
        txt = "{}{}{:.1f} m".format(
            it["id"],
            (" " + it["label"]) if it["label"] else "",
            it["len"],
        )
        mid_y = (ys + ye) / 2
        parts.append(
            '<text x="{:.1f}" y="{:.1f}" font-size="2.8" fill="{}" '
            'transform="rotate(-90 {:.1f} {:.1f})">{}</text>'.format(
                x_ch + 1.1, mid_y + 1.0, color, x_ch + 1.1, mid_y + 1.0,
                html.escape(txt))
        )
    parts.append('</svg>')
    return "\n".join(parts)


class CABLEROUTE_OT_plot(bpy.types.Operator):
    """Verlegeplan als SVG exportieren (pro Kabeltyp und Variante ein Blatt)"""
    bl_idname = "cableroute.plot"
    bl_label = "Verlegeplan (SVG)"

    def execute(self, context):
        scene = context.scene
        variants = []
        if scene.cableroute_plot_variant in ('A', 'AB'):
            variants.append('A')
        if scene.cableroute_plot_variant in ('B', 'AB'):
            variants.append('B')
        blend_path = bpy.path.abspath("//") if bpy.data.filepath else ""
        base = blend_path if blend_path else os.path.expanduser("~") + os.sep
        groups = {}
        for o in bpy.data.objects:
            if o.get("cableroute"):
                groups.setdefault(o.get("cable_type", "?"), []).append(o)
        if not groups:
            self.report({'WARNING'}, "Keine CableRoute-Kabel in der Szene")
            return {'CANCELLED'}
        written = []
        for ctype in sorted(groups):
            for variant in variants:
                if variant == 'A':
                    svg = build_wiring_svg(context, ctype, groups[ctype])
                else:
                    svg = build_plot_svg(context, ctype, 'B', groups[ctype])
                if svg is None:
                    continue
                path = os.path.join(
                    base,
                    "cableroute_verlegeplan_{}_{}.svg".format(
                        ctype.lower(), variant.lower()
                    ),
                )
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(svg)
                written.append(os.path.basename(path))
        if not written:
            self.report({'WARNING'}, "Keine Kabel mit mindestens 2 Wegpunkten")
            return {'CANCELLED'}
        self.report({'INFO'}, "{} Verlegeplan-Blätter geschrieben: {}".format(
            len(written), ", ".join(written)))
        return {'FINISHED'}


class CABLEROUTE_OT_add_source(bpy.types.Operator):
    """Quelle (Steckdose, Distro, Pult, Splitter etc.) im Raum platzieren.
    Klick platziert, weitere Klicks weitere Quellen, Esc beendet."""
    bl_idname = "cableroute.add_source"
    bl_label = "Quelle setzen"
    bl_options = {'REGISTER', 'UNDO'}

    def invoke(self, context, _event):
        self.source_type = context.scene.cableroute_source_type
        self._preview = None
        self._draw_handler = bpy.types.SpaceView3D.draw_handler_add(
            draw_source_preview, (self,), 'WINDOW', 'POST_VIEW'
        )
        context.area.header_text_set(
            "CableRoute Quelle: Klick = platzieren (weitere Klicks = weitere Quellen) | "
            "Rechtsklick/Esc = Ende"
        )
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        end_keys = (
            (event.type == 'ESC' and event.value == 'PRESS')
            or (event.type == 'RIGHTMOUSE' and event.value == 'PRESS')
            or (event.type in {'RETKEY', 'NUMPAD_ENTER', 'SPACE'} and event.value == 'PRESS')
        )
        if end_keys:
            context.area.header_text_set(text="")
            bpy.types.SpaceView3D.draw_handler_remove(self._draw_handler, 'WINDOW')
            context.area.tag_redraw()
            return {'FINISHED'}
        if event.type == 'MOUSEMOVE':
            pt, _target = pick_point(context, event)
            self._preview = pt
            context.area.tag_redraw()
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            pt, _target = pick_point(context, event)
            if pt is None:
                self.report({'WARNING'}, "Kein Punkt getroffen")
                return {'RUNNING_MODAL'}
            sid = next_source_id()
            type_label = SOURCE_TYPE_LABELS.get(self.source_type, self.source_type)
            name = f"Quelle_{type_label.replace(' ', '_')}_{sid}"
            empty = bpy.data.objects.new(name, None)
            empty.empty_display_type = 'PLAIN_AXES'
            empty.empty_display_size = 0.3
            empty.location = pt
            empty["cableroute_source"] = True
            empty["source_id"] = sid
            empty["source_type"] = self.source_type
            empty["label"] = ""
            ensure_cable_collection().objects.link(empty)
            self.report({'INFO'}, f"Quelle {sid} ({type_label}) platziert")
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}


class CABLEROUTE_OT_select_source(bpy.types.Operator):
    """Eine Quelle selektieren (aus der Panel-Liste)"""
    bl_idname = "cableroute.select_source"
    bl_label = "Quelle auswählen"
    bl_options = {'REGISTER', 'UNDO'}

    target: bpy.props.StringProperty()

    def execute(self, context):
        obj = bpy.data.objects.get(self.target)
        if obj is None:
            return {'CANCELLED'}
        if "label" not in obj:
            obj["label"] = ""
        for o in context.selected_objects:
            o.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {'FINISHED'}


class CABLEROUTE_OT_delete_source(bpy.types.Operator):
    """Eine Quelle löschen (Papierkorb in der Panel-Liste)"""
    bl_idname = "cableroute.delete_source"
    bl_label = "Quelle löschen"
    bl_options = {'REGISTER', 'UNDO'}

    target: bpy.props.StringProperty()

    def execute(self, context):
        obj = bpy.data.objects.get(self.target)
        if obj is None:
            return {'CANCELLED'}
        sid = obj.get("source_id", obj.name)
        bpy.data.objects.remove(obj, do_unlink=True)
        self.report({'INFO'}, f"Quelle {sid} geloescht")
        return {'FINISHED'}


class CABLEROUTE_OT_set_endpoint(bpy.types.Operator):
    """Von oder Nach eines Kabels manuell überschreiben (z. B. mit dem
    Patch-Namen eines BlenderDMX-Fixtures, wenn die automatische
    Namenserkennung ihn nicht findet). Leere Eingabe = wieder automatisch."""
    bl_idname = "cableroute.set_endpoint"
    bl_label = "Anschluss überschreiben"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty(name="Anschlussname")
    # intern: Von (an) oder Nach (aus) – wird von den beiden Buttons gesetzt
    at_start: bpy.props.BoolProperty(default=True, options={'HIDDEN'})

    def execute(self, context):
        obj = context.active_object
        if not obj or not obj.get("cableroute"):
            self.report({'WARNING'}, "Kein Kabel aktiv")
            return {'CANCELLED'}
        key = "from_override" if self.at_start else "to_override"
        obj[key] = self.name.strip()
        return {'FINISHED'}

    def invoke(self, context, _event):
        obj = context.active_object
        key = "from_override" if self.at_start else "to_override"
        self.name = obj.get(key, "") if obj else ""
        return context.window_manager.invoke_props_dialog(self)


class CABLEROUTE_OT_swap_ends(bpy.types.Operator):
    """Start und Ziel des Kabels tauschen: dreht die Reihenfolge der
    Wegpunkte und vertauscht Von/Nach samt manueller Overrides. Für den
    Fall, dass ein Kabel vom Scheinwerfer zur Quelle gezeichnet wurde."""
    bl_idname = "cableroute.swap_ends"
    bl_label = "Start und Ziel tauschen"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (obj is not None and obj.get("cableroute")
                and len(cable_points(obj)) >= 2)

    def execute(self, context):
        obj = context.active_object
        spline = obj.data.splines[0]
        coords = [p.co.copy() for p in spline.points]
        for p, co in zip(spline.points, reversed(coords)):
            p.co = co
        for a, b in (("from", "to"), ("from_override", "to_override")):
            va, vb = obj.get(a, ""), obj.get(b, "")
            obj[a], obj[b] = vb, va
        return {'FINISHED'}


class CABLEROUTE_OT_set_split(bpy.types.Operator):
    """Aufteilung in Normallängen manuell überschreiben, wenn die
    berechnete Länge knapp über einer Normallänge liegt und es praktisch
    trotzdem passt. Formate: '10', '10 + 5' oder '2x10'. Leere Eingabe =
    wieder automatisch."""
    bl_idname = "cableroute.set_split"
    bl_label = "Aufteilung überschreiben"
    bl_options = {'REGISTER', 'UNDO'}

    split: bpy.props.StringProperty(
        name="Aufteilung (m)",
        description="z. B. '10' oder '2x10 + 5'",
    )

    def execute(self, context):
        obj = context.active_object
        if not obj or not obj.get("cableroute"):
            self.report({'WARNING'}, "Kein Kabel aktiv")
            return {'CANCELLED'}
        value = self.split.strip()
        if value and parse_split_override(value) is None:
            self.report({'WARNING'}, f"Unverständliche Aufteilung: '{value}'")
            return {'CANCELLED'}
        obj["split_override"] = value
        return {'FINISHED'}

    def invoke(self, context, _event):
        obj = context.active_object
        self.split = obj.get("split_override", "") if obj else ""
        return context.window_manager.invoke_props_dialog(self)


class CABLEROUTE_OT_set_label(bpy.types.Operator):
    """Bezeichnung für das aktive Kabel oder die aktive Quelle setzen"""
    bl_idname = "cableroute.set_label"
    bl_label = "Bezeichnen"
    bl_options = {'REGISTER', 'UNDO'}

    label: bpy.props.StringProperty(
        name="Bezeichnung",
        description="Freier Name, z. B. 'LED-Traverse links' oder 'Steckdose Hintertür'",
    )

    def execute(self, context):
        obj = context.active_object
        if not obj or not (obj.get("cableroute") or obj.get("cableroute_source")):
            self.report({'WARNING'}, "Kein Kabel und keine Quelle aktiv")
            return {'CANCELLED'}
        obj["label"] = self.label
        return {'FINISHED'}

    def invoke(self, context, _event):
        obj = context.active_object
        self.label = obj.get("label", "") if obj else ""
        return context.window_manager.invoke_props_dialog(self)


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

class CABLEROUTE_PT_panel(bpy.types.Panel):
    bl_label = "CableRoute"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'CableRoute'

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        v = bl_info["version"]
        layout.label(text=f"CableRoute v{v[0]}.{v[1]}.{v[2]}", icon='PLUGIN')

        # --- Einstellungen & Inventar (wegklappbar, wird selten geändert) ---
        row = layout.row(align=True)
        row.prop(
            scene, "cableroute_show_settings",
            text="Einstellungen & Inventar",
            icon='TRIA_DOWN' if scene.cableroute_show_settings else 'TRIA_RIGHT',
            emboss=False,
        )
        if scene.cableroute_show_settings:
            box = layout.box()
            col = box.column(align=True)
            col.prop(scene, "cableroute_slack")
            col.prop(scene, "cableroute_snap")
            if scene.cableroute_snap:
                col.prop(scene, "cableroute_snap_px")
            col.prop(scene, "cableroute_selected_only")
            col.prop(scene, "cableroute_ground_fallback")
            inv = box.box()
            inv.label(text="Inventar (Normallängen in m):")
            inv.prop(scene, "cableroute_lengths_strom")
            inv.prop(scene, "cableroute_lengths_dmx")
            inv.prop(scene, "cableroute_lengths_xlr")
            inv.prop(scene, "cableroute_lengths_aes50")
            inv.prop(scene, "cableroute_dosen")
            inv.label(text="Lagerbestand (Stück, z. B. '4x15, 8x10, 6x5'):")
            inv.prop(scene, "cableroute_stock_strom")
            inv.prop(scene, "cableroute_stock_dmx")
            inv.prop(scene, "cableroute_stock_xlr")
            inv.prop(scene, "cableroute_stock_aes50")

        # Quellen (Steckdosen, Distro, Pult, Splitter, ...)
        qbox = layout.box()
        qbox.label(text="Quellen:", icon='OUTLINER_OB_EMPTY')
        qbox.prop(scene, "cableroute_show_source_labels")
        qbox.prop(scene, "cableroute_source_type")
        qbox.operator("cableroute.add_source", icon='ADD')
        sources = sorted(
            [o for o in bpy.data.objects if o.get("cableroute_source")],
            key=lambda o: o.get("source_id", ""),
        )
        for o in sources:
            qrow = qbox.row(align=True)
            qop = qrow.operator(
                "cableroute.select_source",
                text="{} {}".format(
                    o.get("source_id", "?"),
                    o.get("label", "")
                    or SOURCE_TYPE_LABELS.get(
                        o.get("source_type", ""), o.get("source_type", "?")
                    ),
                ),
                icon='RADIOBUT_OFF',
            )
            qop.target = o.name
            qdel = qrow.operator("cableroute.delete_source", text="", icon='TRASH')
            qdel.target = o.name

        # --- Zeichnen ---
        col = layout.column(align=True)
        col.prop(scene, "cableroute_type")
        layout.operator("cableroute.draw", icon='GREASEPENCIL')

        # Liste aller Kabel (klickbar: selektiert das Kabel)
        cables = sorted(
            [o for o in bpy.data.objects if o.get("cableroute")],
            key=lambda o: o.get("cable_id", ""),
        )
        if cables:
            box = layout.box()
            box.label(text="Kabel in der Szene:", icon='OUTLINER_OB_CURVE')
            for o in cables:
                raw, _ = cable_length(o)
                is_active = (o == context.active_object)
                row = box.row(align=True)
                op = row.operator(
                    "cableroute.select_cable",
                    text=(
                        f"{'> ' if is_active else ''}"
                        f"{o.get('cable_id', '?')} "
                        f"{o.get('label', '') or o.get('cable_type', '?')} "
                        f"{raw:.2f} m"
                    ),
                    icon='RADIOBUT_ON' if is_active else 'RADIOBUT_OFF',
                )
                op.target = o.name
                del_op = row.operator(
                    "cableroute.delete_cable", text="", icon='TRASH'
                )
                del_op.target = o.name

        # Info zum aktiven Kabel
        obj = context.active_object
        if obj and obj.get("cableroute"):
            box = layout.box()
            box.label(text=f"Aktiv: {obj.get('cable_id', '?')} ({obj.get('cable_type', '?')})")
            box.label(
                text="Von: {} → Nach: {}".format(
                    endpoint_display_name(context, obj, True),
                    endpoint_display_name(context, obj, False),
                )
            )
            box.label(text=f"Bezeichnung: {obj.get('label', '') or '(keine)'}")
            box.operator("cableroute.set_label", icon='TEXT')
            box.operator("cableroute.swap_ends", icon='ARROW_LEFTRIGHT')
            row = box.row(align=True)
            opv = row.operator("cableroute.set_endpoint", text="Von überschreiben")
            opv.at_start = True
            opn = row.operator("cableroute.set_endpoint", text="Nach überschreiben")
            opn.at_start = False
            raw, with_slack = cable_length(obj, scene.cableroute_slack)
            box.label(text=f"Rohe Länge: {raw:.2f} m")
            box.label(text=f"Mit Faktor: {with_slack:.2f} m")
            box.prop(obj, '["tail"]', text="Fixture-Leitung (m)")
            box.prop(obj, '["venue"]', text="Kabel gehört der Venue")
            parts = cable_split_parts(
                obj, effective_length(obj, with_slack),
                lengths_for_type(scene, obj.get("cable_type", "")),
            )
            ov = str(obj.get("split_override", "") or "")
            box.label(
                text="Aufteilung: {}{}".format(
                    format_parts(parts) or "–",
                    " (überschrieben)" if ov.strip() else "",
                )
            )
            box.operator("cableroute.set_split", icon='PRESET')
            pts = cable_points(obj)
            if len(pts) >= 2:
                srow = box.row(align=True)
                srow.prop(
                    scene, "cableroute_show_segments",
                    text=f"Segmente ({len(pts) - 1})",
                    icon='TRIA_DOWN' if scene.cableroute_show_segments else 'TRIA_RIGHT',
                    emboss=False,
                )
                if scene.cableroute_show_segments:
                    for i in range(min(len(pts) - 1, 15)):
                        seg_len = (pts[i + 1] - pts[i]).length
                        box.label(
                            text=f"  {i + 1}: {seg_len:.2f} m "
                            f"({classify_segment(pts[i], pts[i + 1])})"
                        )
            box.prop(obj, '["note"]', text="Notiz")
        elif obj and obj.get("cableroute_source"):
            sbox = layout.box()
            sbox.label(text="Aktive Quelle: {} ({})".format(
                obj.get("source_id", "?"),
                SOURCE_TYPE_LABELS.get(obj.get("source_type", ""), "?"),
            ))
            sbox.label(text="Bezeichnung: {}".format(
                obj.get("label", "") or "(keine)"))
            sbox.operator("cableroute.set_label", icon='TEXT')
        else:
            layout.label(text="Kabel selektieren für Details", icon='INFO')
            layout.label(text="Bearbeiten: Tab im Edit-Mode")

        # --- Export (ganz unten: kommt im Workflow am Ende) ---
        box = layout.box()
        box.label(text="Export:")
        row = box.row(align=True)
        row.operator("cableroute.export", icon='TEXT')
        row.operator("cableroute.packlist", icon='WORDWRAP_ON')
        vbox = box.box()
        vbox.label(text="Verlegeplan:")
        vbox.prop(scene, "cableroute_plot_variant")
        vbox.prop(scene, "cableroute_plot_format")
        vbox.prop(scene, "cableroute_plot_title")
        vbox.operator("cableroute.plot", icon='IMAGE')


# ---------------------------------------------------------------------------
# Registrierung
# ---------------------------------------------------------------------------

classes = (
    CABLEROUTE_OT_draw,
    CABLEROUTE_OT_export,
    CABLEROUTE_OT_packlist,
    CABLEROUTE_OT_plot,
    CABLEROUTE_OT_add_source,
    CABLEROUTE_OT_select_source,
    CABLEROUTE_OT_delete_source,
    CABLEROUTE_OT_select_cable,
    CABLEROUTE_OT_delete_cable,
    CABLEROUTE_OT_set_label,
    CABLEROUTE_OT_set_endpoint,
    CABLEROUTE_OT_set_split,
    CABLEROUTE_OT_swap_ends,
    CABLEROUTE_PT_panel,
)

_ACTIVE_DRAW_HANDLE = None
_SOURCES_DRAW_HANDLE = None


def register():
    # Defensiv: halb aufgeraeumte Zustaende (Reload Scripts, Geister-Installation
    # aus dem Extension-System) vorher aufraeumen. Wirft register() sonst,
    # bricht Blender die Registrierung ALLE Addons ab (dann verschwinden
    # auch fremde N-Panels, z. B. BlenderDMX).
    unregister()
    bpy.types.Scene.cableroute_type = bpy.props.EnumProperty(
        name="Kabeltyp",
        items=[
            ('STROM', "Strom", "Speisestrom / Verlängerung"),
            ('DMX', "DMX", "Datenleitung / DMX"),
            ('XLR', "XLR (Ton)", "Audio / Tonstrecke"),
            ('AES50', "AES50/Ethernet", "AES50, Dante, Ethernet"),
            ('SONST', "Sonstiges", "Netz, Video, etc."),
        ],
        default='STROM',
    )
    bpy.types.Scene.cableroute_lengths_strom = bpy.props.StringProperty(
        name="Schuko/Strom (m)",
        description="Verfügbare Normallängen, durch Komma getrennt",
        default="15, 10, 5, 3",
    )
    bpy.types.Scene.cableroute_lengths_dmx = bpy.props.StringProperty(
        name="DMX (m)",
        description="Verfügbare Normallängen, durch Komma getrennt",
        default="15, 10, 5",
    )
    bpy.types.Scene.cableroute_lengths_xlr = bpy.props.StringProperty(
        name="XLR/NF (m)",
        description="Verfügbare Normallängen, durch Komma getrennt",
        default="20, 15, 10, 6",
    )
    bpy.types.Scene.cableroute_lengths_aes50 = bpy.props.StringProperty(
        name="AES50/Ethernet (m)",
        description="Verfügbare Normallängen, durch Komma getrennt (noch zu erfassen)",
        default="",
    )
    bpy.types.Scene.cableroute_stock_strom = bpy.props.StringProperty(
        name="Lager Strom (Stück)",
        description="Eigene Stromkabel im Lager, z. B. '4x15, 8x10, 6x5' (leer = nichts erfasst)",
        default="",
    )
    bpy.types.Scene.cableroute_stock_dmx = bpy.props.StringProperty(
        name="Lager DMX (Stück)",
        description="Eigene DMX-Kabel im Lager, z. B. '6x10, 4x5' (leer = nichts erfasst)",
        default="",
    )
    bpy.types.Scene.cableroute_stock_xlr = bpy.props.StringProperty(
        name="Lager XLR (Stück)",
        description="Eigene XLR-Kabel im Lager, z. B. '8x10, 6x6' (leer = nichts erfasst)",
        default="",
    )
    bpy.types.Scene.cableroute_stock_aes50 = bpy.props.StringProperty(
        name="Lager AES50/Ethernet (Stück)",
        description="Eigene Ethernet/AES50-Kabel im Lager, z. B. '4x20' (leer = nichts erfasst)",
        default="",
    )
    bpy.types.Scene.cableroute_dosen = bpy.props.IntProperty(
        name="3-er Dosen",
        description="Anzahl Schuko-Verteiler (3-fach, ca. 1,2 m Kabel hinten dran) für die Packliste",
        default=0,
        min=0,
    )
    bpy.types.Scene.cableroute_plot_variant = bpy.props.EnumProperty(
        name="Variante",
        items=[
            ('AB', "A + B", "Schaltplan und Grundriss-Plan"),
            ('A', "A: Schaltplan", "Orthogonalisierte, stark abstrahierte Läufe"),
            ('B', "B: Grundriss", "Raumtreue X/Y-Projektion der Läufe"),
        ],
        default='AB',
    )
    bpy.types.Scene.cableroute_plot_format = bpy.props.EnumProperty(
        name="Blattformat",
        items=[
            ('A4', "A4 quer", "297 x 210 mm"),
            ('A3', "A3 quer", "420 x 297 mm"),
        ],
        default='A4',
    )
    bpy.types.Scene.cableroute_show_settings = bpy.props.BoolProperty(
        name="Einstellungen",
        description="Einstellungen und Inventar im Panel ein-/ausklappen",
        default=False,
    )
    bpy.types.Scene.cableroute_show_segments = bpy.props.BoolProperty(
        name="Segmente",
        description="Segmentliste des aktiven Kabels im Panel ein-/ausklappen",
        default=False,
    )
    bpy.types.Scene.cableroute_plot_title = bpy.props.StringProperty(
        name="Titel",
        description="Kopfzeile der Planblätter (leer = Dateiname der .blend)",
        default="",
    )
    bpy.types.Scene.cableroute_show_source_labels = bpy.props.BoolProperty(
        name="Labels im Viewport",
        description="Quell-Markierungen mit ID und Typ im 3D-Viewport anzeigen",
        default=True,
    )
    bpy.types.Scene.cableroute_source_type = bpy.props.EnumProperty(
        name="Quellentyp",
        items=[
            ('SCHUKO', "Schuko", "230 V Schuko-Steckdose"),
            ('CEE16', "CEE 16A", "400 V 16 A Dose"),
            ('CEE32', "CEE 32A", "400 V 32 A Dose"),
            ('DREIER', "3-er Dose", "Schuko-Verteiler 3-fach (ca. 1,2 m Kabel)"),
            ('DISTRO', "Distro", "Stromverteiler"),
            ('PULT', "Pult", "Licht-/Tonpult"),
            ('STAGEBOX', "Stagebox", "Stagebox / Audio-Patch"),
            ('SPLITTER', "DMX-Splitter", "DMX-Splitter"),
            ('SONSTIGE', "Sonstige", "weitere Quelle"),
        ],
        default='SCHUKO',
    )
    bpy.types.Scene.cableroute_selected_only = bpy.props.BoolProperty(
        name="Nur selektierte Objekte",
        description="Klickziele auf die aktuell selektierten Objekte beschränken "
        "(Raycast trifft sonst ggf. Geometrie dahinter)",
        default=False,
    )
    bpy.types.Scene.cableroute_ground_fallback = bpy.props.BoolProperty(
        name="Boden-Fallback (z=0)",
        description="Punkt auch ohne Geometrie auf die z=0-Ebene setzen (leerer Raum)",
        default=False,
    )
    bpy.types.Scene.cableroute_snap = bpy.props.BoolProperty(
        name="Auf Vertices snappen",
        description="Stützpunkte auf den nächsten Vertex des getroffenen Objekts ziehen",
        default=True,
    )
    bpy.types.Scene.cableroute_snap_px = bpy.props.IntProperty(
        name="Snap-Radius (Pixel)",
        description="Pixelradius um den Zeiger, in dem der nächste Vertex gesnappt wird",
        default=15,
        min=1,
        soft_max=60,
    )
    bpy.types.Scene.cableroute_snap_dist = bpy.props.FloatProperty(
        name="Flächen-Snap-Radius",
        description="Maximaler Abstand (m), ab dem ein Vertex als Stützpunkt übernommen wird",
        default=0.30,
        min=0.01,
        soft_max=2.0,
        precision=2,
    )
    bpy.types.Scene.cableroute_slack = bpy.props.FloatProperty(
        name="Schlaffaktor",
        description="Aufschlag auf die Rohlänge (Reserven, Schleifen, Erfahrungswert)",
        default=1.15,
        min=1.0,
        soft_max=2.0,
        precision=2,
    )
    for cls in classes:
        bpy.utils.register_class(cls)
    global _ACTIVE_DRAW_HANDLE
    _ACTIVE_DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(
        draw_active_cable, (), 'WINDOW', 'POST_VIEW'
    )
    global _SOURCES_DRAW_HANDLE
    _SOURCES_DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(
        draw_sources_overlay, (), 'WINDOW', 'POST_PIXEL'
    )


SCENE_PROPS = (
    "cableroute_type",
    "cableroute_lengths_strom",
    "cableroute_lengths_dmx",
    "cableroute_lengths_xlr",
    "cableroute_lengths_aes50",
    "cableroute_dosen",
    "cableroute_stock_strom",
    "cableroute_stock_dmx",
    "cableroute_stock_xlr",
    "cableroute_stock_aes50",
    "cableroute_plot_variant",
    "cableroute_plot_format",
    "cableroute_show_settings",
    "cableroute_show_segments",
    "cableroute_plot_title",
    "cableroute_show_source_labels",
    "cableroute_source_type",
    "cableroute_selected_only",
    "cableroute_ground_fallback",
    "cableroute_snap",
    "cableroute_snap_px",
    "cableroute_snap_dist",
    "cableroute_slack",
)


def unregister():
    """Raeumt auf, ohne jemals zu werfen: ein Fehler hier wuerde Blender
    dazu bringen, die Registrierung weiterer Addons abzubrechen."""
    global _ACTIVE_DRAW_HANDLE
    if _ACTIVE_DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_ACTIVE_DRAW_HANDLE, 'WINDOW')
        except Exception:
            pass
        _ACTIVE_DRAW_HANDLE = None
    global _SOURCES_DRAW_HANDLE
    if _SOURCES_DRAW_HANDLE is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_SOURCES_DRAW_HANDLE, 'WINDOW')
        except Exception:
            pass
        _SOURCES_DRAW_HANDLE = None
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass  # war nicht registriert (halb durchgefuehrter Reload)
    for name in SCENE_PROPS:
        if hasattr(bpy.types.Scene, name):
            try:
                delattr(bpy.types.Scene, name)
            except AttributeError:
                pass


if __name__ == "__main__":
    register()
