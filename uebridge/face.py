"""Face rig: the game's morph targets as MotionBuilder shapes on the rig's meshes, plus preview-only pupil shapes; the face
control board (controls, fine-detail properties, its picture) and the relation constraint that previews the shapes from it.

Config: the project config's "face" block (meshes, match_tolerance_cm, pupil_preview, show_meshes, hide_meshes) and the
controls file it names. Maths that needs no scene lives in face_math. Qt is imported only by paint_board.

Board: <name>_follow (Position constraint from follow_joint + Rotation constraint from orient_joint, no offsets)
       > <name> (local = offset_cm, scale) > face_<control>_ZERO (local = pos) > face_<control>_CTRL (value = local T / range)
       > <ctrl> (fine-detail number properties) and <name>_picture (the painted plane).

Shape facts (run-verified, MotionBuilder 2025): FBGeometry.ShapeAdd / ShapeInit / ShapeSetDiffPoint write a shape; the
model gets an animatable double property named like the shape (0..100, 100 = full shape) after GeometryEnd + an Evaluate.
Shapes and properties survive FileSave + FileOpen. ShapeGetDiffPointAsList always returns False headless, so read shapes
back from a saved file with read_fbx_meshes.
"""
import math
import os
import time
from contextlib import contextmanager
from typing import Callable, Dict, List, Optional, Tuple

from uebridge import BridgeError
from uebridge import camera
from uebridge import face_math as fm
from uebridge import scene as sc
from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

STAMP_PROP = "uebridge_face_source"
DELTA_EPS_CM = 1e-6
GRID_CELL_CM = 0.5
DEFAULT_TOLERANCE_CM = 0.001
DEFAULT_ZERO_TOLERANCE = 1e-4  # face.zero_tolerance: |value| at or below this counts as 0 for the export
GENERIC_HINT = "export the game mesh with its morph targets first"
PREVIEW_PREFIXES = ("eyeLookX_", "eyeLookY_", "pupilSize_")


# MARK: Game meshes (FBX SDK)

def read_fbx_meshes(path: str) -> List[dict]:
    """Every mesh node of an FBX file: [{"node": name, "base": [(x, y, z)], "shapes": {channel name: {vertex index:
    (dx, dy, dz)}}}], positions and deltas in world space, Y-up cm (the rig's space)."""
    import fbx  # FBX SDK Python module; ships with MotionBuilder's Python
    mgr = fbx.FbxManager.Create()
    try:
        ios = fbx.FbxIOSettings.Create(mgr, fbx.IOSROOT)
        mgr.SetIOSettings(ios)
        imp = fbx.FbxImporter.Create(mgr, "")
        if not imp.Initialize(path, -1, ios):
            raise BridgeError("The FBX SDK cannot open %s" % path)
        scene = fbx.FbxScene.Create(mgr, "uebridge_face")
        ok = imp.Import(scene)
        imp.Destroy()
        if not ok:
            raise BridgeError("The FBX SDK cannot read %s" % path)
        fbx.FbxAxisSystem.MayaYUp.ConvertScene(scene)
        out = []
        blend = fbx.FbxDeformer.EDeformerType.eBlendShape

        def walk(node):
            mesh = node.GetMesh()
            if mesh is not None:
                g = node.EvaluateGlobalTransform()
                cps = mesh.GetControlPoints()
                base = []
                for c in cps:
                    v = g.MultT(c)
                    base.append((v[0], v[1], v[2]))
                shapes = {}
                for di in range(mesh.GetDeformerCount(blend)):
                    bs = mesh.GetDeformer(di, blend)
                    for ci in range(bs.GetBlendShapeChannelCount()):
                        ch = bs.GetBlendShapeChannel(ci)
                        if ch.GetTargetShapeCount() < 1:
                            continue
                        # Only the full (last) target: in-between targets inside one channel are not used by the game.
                        scp = ch.GetTargetShape(ch.GetTargetShapeCount() - 1).GetControlPoints()
                        deltas = {}
                        for i in range(min(len(scp), len(cps))):
                            w = g.MultT(scp[i])
                            d = (w[0] - base[i][0], w[1] - base[i][1], w[2] - base[i][2])
                            if abs(d[0]) > DELTA_EPS_CM or abs(d[1]) > DELTA_EPS_CM or abs(d[2]) > DELTA_EPS_CM:
                                deltas[i] = d
                        shapes[str(ch.GetName())] = deltas
                out.append({"node": str(node.GetName()), "base": base, "shapes": shapes})
            for i in range(node.GetChildCount()):
                walk(node.GetChild(i))

        walk(scene.GetRootNode())
        return out
    finally:
        mgr.Destroy()


def read_game_mesh(path: str, hint: Optional[str] = None) -> dict:
    """{"base": [(x, y, z)], "shapes": {name: {vertex index: (dx, dy, dz)}}} of the largest mesh in the game's export."""
    if not os.path.isfile(path):
        raise BridgeError("Game face mesh not found: %s (%s)" % (path.replace("\\", "/"), hint or GENERIC_HINT))
    meshes = read_fbx_meshes(path)
    if not meshes:
        raise BridgeError("%s has no mesh" % path.replace("\\", "/"))
    best = max(meshes, key=lambda m: len(m["base"]))
    return {"base": best["base"], "shapes": best["shapes"]}


# MARK: Geometry helpers

class _Grid:
    """Nearest-point lookup in a uniform grid (cell GRID_CELL_CM; finds anything within one cell)."""

    def __init__(self, pts):
        self.pts = pts
        self.cells: Dict[tuple, list] = {}
        for i, p in enumerate(pts):
            self.cells.setdefault(self._key(p), []).append(i)

    @staticmethod
    def _key(p):
        return (int(math.floor(p[0] / GRID_CELL_CM)), int(math.floor(p[1] / GRID_CELL_CM)),
                int(math.floor(p[2] / GRID_CELL_CM)))

    def nearest(self, p) -> Tuple[float, int]:
        c = self._key(p)
        best, bi = float("inf"), -1
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for i in self.cells.get((c[0] + dx, c[1] + dy, c[2] + dz), ()):
                        q = self.pts[i]
                        d = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2
                        if d < best:
                            best, bi = d, i
        return (math.sqrt(best) if bi >= 0 else float("inf")), bi


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _unit(a):
    n = math.sqrt(_dot(a, a))
    return _scale(a, 1.0 / n) if n > 1e-12 else None


def _model_matrix(model) -> list:
    m = FBMatrix()
    model.GetMatrix(m)
    return sc.matrix_to_list(m)


def _world_points(model, fb: list) -> list:
    """Rest vertex positions in world space. fb[4*c + r] = M[r][c] (camera_math)."""
    geo = model.Geometry
    out = []
    for i in range(geo.VertexCount()):
        v = geo.VertexGet(i)
        out.append(tuple(fb[r] * v[0] + fb[4 + r] * v[1] + fb[8 + r] * v[2] + fb[12 + r] for r in range(3)))
    return out


def _to_local(fb_inv: list, d) -> tuple:
    return tuple(fb_inv[r] * d[0] + fb_inv[4 + r] * d[1] + fb_inv[8 + r] * d[2] for r in range(3))


def _inverse(model) -> list:
    m = FBMatrix()
    model.GetMatrix(m)
    inv = FBMatrix()
    FBMatrixInverse(inv, m)
    return sc.matrix_to_list(inv)


# MARK: Scene lookup

def _ns(character) -> str:
    if character is None:
        return ""
    if isinstance(character, str):
        character = sc.find_character(character)
    ln = character.LongName if character is not None else ""
    return ln[:ln.rfind(":") + 1] if ":" in ln else ""


def _find_mesh(name: str, ns: str = ""):
    """The mesh model named `name` (namespace `ns` preferred); cameras are not meshes."""
    hits = [c for c in FBSystem().Scene.Components
            if isinstance(c, FBModel) and not isinstance(c, FBCamera) and c.Name == name and c.Geometry is not None]
    for c in hits:
        if c.LongName == ns + name:
            return c
    return hits[0] if hits else None


def _find_any(name: str, ns: str = ""):
    hits = [c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.Name == name]
    for c in hits:
        if c.LongName == ns + name:
            return c
    return hits[0] if hits else None


def _shape_names(model) -> List[str]:
    g = model.Geometry
    return [g.ShapeGetName(i) for i in range(g.ShapeGetCount())]


def _stamp(path: str, count: int) -> str:
    return "%s|%d|%d" % (os.path.basename(path), int(os.path.getmtime(path)), count)


def _set_stamp(model, text: str) -> None:
    p = model.PropertyList.Find(STAMP_PROP)
    if p is None:
        p = model.PropertyCreate(STAMP_PROP, FBPropertyType.kFBPT_charptr, "String", False, True, None)
        if p is None:
            raise BridgeError("Could not create property '%s' on %s" % (STAMP_PROP, model.LongName))
    p.Data = text


def _get_stamp(model) -> Optional[str]:
    p = model.PropertyList.Find(STAMP_PROP)
    return str(p.Data) if p is not None else None


# MARK: Pupil preview

def _pupil_disk(model, material: str) -> Optional[List[int]]:
    """Vertex indices of the largest connected component whose polygons all use `material` (None if there is none)."""
    mats = [m.Name for m in model.Materials]
    if material not in mats:
        return None
    geo = model.Geometry
    n = geo.VertexCount()
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    polys = []
    for pi in range(geo.PolygonCount()):
        idx = [geo.PolygonVertexIndex(pi, k) for k in range(geo.PolygonVertexCount(pi))]
        mid = geo.PolygonMaterialIdGet(pi)
        polys.append((idx, mats[mid] if 0 <= mid < len(mats) else None))
        for k in idx[1:]:
            a, b = find(idx[0]), find(k)
            if a != b:
                parent[a] = b
    used: Dict[int, set] = {}
    for idx, mname in polys:
        used.setdefault(find(idx[0]), set()).add(mname)
    comps: Dict[int, list] = {}
    for v in range(n):
        comps.setdefault(find(v), []).append(v)
    cands = [vs for r, vs in comps.items() if used.get(r) == {material}]
    return max(cands, key=len) if cands else None


def _extent(pts, verts, axis) -> float:
    vals = [_dot(pts[v], axis) for v in verts]
    return max(vals) - min(vals)


def _plane_normal(pts: list, c) -> Optional[tuple]:
    """Best-fit plane normal (sign arbitrary): cross of the two largest axes of the points' covariance, found by power
    iteration with deflation. CRITICAL: the summed polygon normals of the rig's pupil island came out ~0 (run), so that
    simpler fit cannot be used."""
    cov = [[0.0] * 3 for _ in range(3)]
    for p in pts:
        d = _sub(p, c)
        for r in range(3):
            for k in range(3):
                cov[r][k] += d[r] * d[k]

    def dominant(m):
        v = max(m, key=lambda row: _dot(row, row))
        v = _unit(tuple(v)) or (1.0, 0.0, 0.0)
        lam = 0.0
        for _ in range(100):
            w = tuple(_dot(m[r], v) for r in range(3))
            lam = math.sqrt(_dot(w, w))
            if lam < 1e-15:
                return None, 0.0
            v = _scale(w, 1.0 / lam)
        return v, lam

    e1, l1 = dominant(cov)
    if e1 is None:
        return None
    defl = [[cov[r][k] - l1 * e1[r] * e1[k] for k in range(3)] for r in range(3)]
    e2, _ = dominant(defl)
    if e2 is None:
        return None
    return _unit(_cross(e1, e2))


def _pupil_shapes(model, entry: dict) -> Tuple[Optional[list], str]:
    """[(name, {vertex: world delta})] for eyeLookX / eyeLookY / pupilSize of `entry`, or (None, reason)."""
    disk = _pupil_disk(model, entry.get("material", ""))
    if not disk:
        return None, "no island made only of material '%s'" % entry.get("material")
    fb = _model_matrix(model)
    pts = _world_points(model, fb)
    c = tuple(sum(pts[v][k] for v in disk) / len(disk) for k in range(3))
    normal = _plane_normal([pts[v] for v in disk], c)
    if normal is None:
        return None, "the pupil island has no plane"
    up = _unit(_sub((0.0, 1.0, 0.0), _scale(normal, normal[1])))
    if up is None:
        return None, "the pupil faces straight up or down"
    right = _cross(up, normal)
    # The rig faces +Z with +Y up, so the character's right is world -X.
    if right[0] > 0:
        right = _scale(right, -1.0)
    travel = float(entry.get("travel_cm", 1.0))
    size = float(entry.get("size_scale", 0.3))
    side = entry.get("side", "")
    grow = {}
    for v in disk:
        d = _sub(pts[v], c)
        d = _sub(d, _scale(normal, _dot(d, normal)))
        grow[v] = _scale(d, size)
    return [("eyeLookX_" + side, {v: _scale(right, travel) for v in disk}),
            ("eyeLookY_" + side, {v: _scale(up, travel) for v in disk}),
            ("pupilSize_" + side, grow)], "%d pupil vertices, normal (%.3f, %.3f, %.3f), %.3f cm thick, %.3f cm wide" % (
        len(disk), normal[0], normal[1], normal[2], _extent(pts, disk, normal), _extent(pts, disk, right))


# MARK: Shapes

# Shapes other features keep on the same meshes (view.py's head-hide shape). _write_shapes replaces ALL shapes of a mesh,
# so every writer goes through _write_planned, which adds the kept extras back and restores their values.
# Entry: (names(cfg) -> [shape names], shapes(cfg, model, ns) -> [(name, {vertex: LOCAL offset})]); shapes returns []
# for a mesh that does not carry them yet (update_shapes never adds an extra shape, it only keeps it).
EXTRA_SHAPES: List[Tuple[Callable[[dict], List[str]], Callable[[dict, object, str], list]]] = []
# Callables () -> set of model LongNames another feature keeps hidden: update_shapes' show_meshes does not show them.
KEEP_HIDDEN: List[Callable[[], set]] = []
_EXTRA_MODULES = ("uebridge.view",)


def register_extra_shapes(names: Callable[[dict], List[str]], shapes: Callable[[dict, object, str], list]) -> None:
    if not any(n is names for n, _ in EXTRA_SHAPES):
        EXTRA_SHAPES.append((names, shapes))


def _load_extras() -> None:
    """Imports the modules that register extra shapes, so a writer never drops them because nobody imported them yet."""
    import importlib
    for name in _EXTRA_MODULES:
        try:
            importlib.import_module(name)
        except ImportError:
            pass


def extra_shape_names(cfg: dict) -> set:
    """Names of shapes that belong to other features (never driven by the face relation, never face curves)."""
    _load_extras()
    out = set()
    for names, _ in EXTRA_SHAPES:
        try:
            out.update(names(cfg))
        except Exception:  # noqa: BLE001 - a broken provider must not stop the face tools
            pass
    return out


def _write_shapes(model, shapes: List[Tuple[str, Dict[int, tuple]]], local: frozenset = frozenset()) -> None:
    """Replaces every shape of the model's geometry with `shapes` (deltas in world cm, converted to local here; shapes named
    in `local` are already in the mesh's local space). Callers go through _write_planned (it keeps the extras)."""
    inv = _inverse(model)
    geo = model.Geometry
    # CRITICAL: without GeometryBegin/End the model's shape properties appear only after a save + reopen (run-verified).
    geo.GeometryBegin()
    try:
        geo.ShapeClearAll()
        for name, deltas in shapes:
            idx = geo.ShapeAdd(name)
            geo.ShapeInit(idx, len(deltas), False)
            for k, (vi, d) in enumerate(sorted(deltas.items())):
                lx, ly, lz = d if name in local else _to_local(inv, d)
                geo.ShapeSetDiffPoint(idx, k, vi, FBVertex(lx, ly, lz, 0.0))
    finally:
        geo.GeometryEnd()


def _face_block(cfg: dict) -> dict:
    face = cfg.get("face")
    if not isinstance(face, dict):
        raise BridgeError("The project config has no face block")
    return face


def _plan_shapes(cfg: dict, ns: str, only: Optional[set] = None) -> Tuple[dict, List[str]]:
    """{scene mesh name: (model, [(shape, world deltas)], game file path)} + report lines. `only`: limit to these scene
    meshes (and skip the whole-entry check for moving vertices on no scene mesh)."""
    face = _face_block(cfg)
    root = cfg.get("root", "")
    tol = float(face.get("match_tolerance_cm", DEFAULT_TOLERANCE_CM))
    if tol >= GRID_CELL_CM:
        raise BridgeError("face.match_tolerance_cm must be below %.1f cm" % GRID_CELL_CM)
    mesh_dir = os.path.join(root, face.get("mesh_dir", ""))
    hint = face.get("export_hint")
    lines: List[str] = []
    planned: Dict[str, Tuple[object, list, str]] = {}  # scene mesh name -> (model, shapes, game file path)

    for entry in face.get("meshes") or []:
        names = [n for n in entry.get("scene_meshes") or [] if only is None or n in only]
        if not names:
            continue
        path = os.path.join(mesh_dir, entry.get("file", ""))
        game = read_game_mesh(path, hint)
        fname = os.path.basename(path)
        ggrid = _Grid(game["base"])
        found_pts = []
        for name in names:
            model = _find_mesh(name, ns)
            if model is None:
                lines.append("%s: not in the scene, skipped" % name)
                continue
            pts = _world_points(model, _model_matrix(model))
            found_pts.extend(pts)
            mapping = []
            for p in pts:
                d, gi = ggrid.nearest(p)
                mapping.append(gi if d <= tol else -1)
            unmatched = sum(1 for g in mapping if g < 0)
            shapes = []
            for sname in sorted(game["shapes"]):
                deltas = game["shapes"][sname]
                mine = {vi: deltas[gi] for vi, gi in enumerate(mapping) if gi >= 0 and gi in deltas}
                if mine:
                    shapes.append((sname, mine))
            planned[name] = (model, shapes, path)
            lines.append("%s: %d shapes from %s, %d / %d vertices matched" % (name, len(shapes), fname,
                                                                                len(pts) - unmatched, len(pts)))
            if unmatched:
                lines.append("WARNING %s: %d vertices found no vertex of %s within %g cm"
                             % (name, unmatched, fname, tol))
        if found_pts and only is None:
            moving = set()
            for deltas in game["shapes"].values():
                moving.update(deltas)
            sgrid = _Grid(found_pts)
            lost = sum(1 for gi in moving if sgrid.nearest(game["base"][gi])[0] > tol)
            if lost:
                lines.append("WARNING %s: %d moving vertices are on no scene mesh of this entry (%s)"
                             % (fname, lost, ", ".join(entry.get("scene_meshes") or [])))

    for pp in face.get("pupil_preview") or []:
        name = pp.get("scene_mesh", "")
        if only is not None and name not in only:
            continue
        if name not in planned:
            model = _find_mesh(name, ns)
            if model is None:
                lines.append("%s: not in the scene, no pupil preview" % name)
                continue
            planned[name] = (model, [], "")
        model, shapes, path = planned[name]
        extra, why = _pupil_shapes(model, pp)
        if extra is None:
            lines.append("WARNING %s: no pupil preview shapes (%s)" % (name, why))
            continue
        planned[name] = (model, [s for s in shapes if s[0] not in {e[0] for e in extra}] + extra, path)
        lines.append("%s: pupil preview shapes %s (%s)" % (name, ", ".join(e[0] for e in extra), why))
    return planned, lines


def _write_planned(cfg: dict, ns: str, planned: dict, extra: Optional[Dict[str, list]] = None) -> List[str]:
    """Writes planned game shapes + the extras each mesh keeps (EXTRA_SHAPES) + `extra` {mesh name: [(name, local deltas)]}.
    Game shapes are stamped (when they have a game file) and made animated; extras keep their value and animated flag."""
    _load_extras()
    lines: List[str] = []
    kept_values: Dict[str, Dict[str, float]] = {}
    for name, (model, shapes, path) in planned.items():
        ext: Dict[str, dict] = {}
        for _names, provider in EXTRA_SHAPES:
            try:
                for sname, deltas in provider(cfg, model, ns) or []:
                    ext[sname] = deltas
            except Exception as e:  # noqa: BLE001
                lines.append("WARNING %s: an extra shape could not be rebuilt (%s); it is dropped" % (name, e))
        for sname, deltas in (extra or {}).get(name, []):
            ext[sname] = deltas
        game_names = {s[0] for s in shapes}
        ext = {k: v for k, v in ext.items() if k not in game_names}
        values = {}
        for sname in ext:
            p = model.PropertyList.Find(sname)
            if p is not None:
                values[sname] = float(p.Data)
        kept_values[name] = values
        before = _shape_names(model)
        _write_shapes(model, list(shapes) + sorted(ext.items()), frozenset(ext))
        if path:
            _set_stamp(model, _stamp(path, len(shapes)))
        after = [s[0] for s in shapes] + sorted(ext)
        lines.append("%s: %s" % (name, "same %d shapes as before" % len(after) if before == after
                                 else "was %d shapes, now %d" % (len(before), len(after))))
    FBSystem().Scene.Evaluate()
    for name, (model, shapes, _) in planned.items():
        missing = []
        for sname, _ in shapes:
            p = model.PropertyList.Find(sname)
            if p is None:
                missing.append(sname)
            elif not p.IsAnimated():
                p.SetAnimated(True)  # a relation constraint can only drive an animated property
        for sname, v in kept_values[name].items():
            p = model.PropertyList.Find(sname)
            if p is None:
                missing.append(sname)
            else:
                p.Data = v
        if missing:
            lines.append("WARNING %s: no property for shapes %s" % (name, ", ".join(missing)))
    return lines


def update_shapes(cfg: dict, character=None) -> List[str]:
    """Writes the game's shapes (and the pupil preview shapes) onto the configured scene meshes. Idempotent; shapes of other
    features (EXTRA_SHAPES) on those meshes are kept with their values.
    Returns report lines; problems that leave a mesh without shapes are lines starting with WARNING."""
    face = _face_block(cfg)
    ns = _ns(character)
    planned, lines = _plan_shapes(cfg, ns)
    lines += _write_planned(cfg, ns, planned)

    kept_hidden = set()
    for fn in KEEP_HIDDEN:
        try:
            kept_hidden.update(fn())
        except Exception:  # noqa: BLE001
            pass
    for key, show in (("show_meshes", True), ("hide_meshes", False)):
        for name in face.get(key) or []:
            m = _find_any(name, ns)
            if m is not None and bool(m.Show) != show:
                if show and m.LongName in kept_hidden:
                    lines.append("%s: kept hidden (first-person view is on)" % name)
                    continue
                m.Show = show
                lines.append("%s: %s" % (name, "shown" if show else "hidden"))
    return lines


def rewrite_mesh_shapes(cfg: dict, model, ns: str = "", extra: Optional[list] = None) -> List[str]:
    """Rewrites one mesh's shapes without losing any: its game shapes (only when update_shapes wrote them before; recomputed
    the same way and stamped again, so shapes_status does not change), the extras it keeps and `extra` [(name, local
    deltas)]. Raises BridgeError when its game shapes cannot be rebuilt (the write would delete them)."""
    planned: dict = {}
    lines: List[str] = []
    if _get_stamp(model) and isinstance(cfg.get("face"), dict):
        planned, lines = _plan_shapes(cfg, ns, only={model.Name})
    if model.Name not in planned:
        planned = {model.Name: (model, [], "")}
    return lines + _write_planned(cfg, ns, planned, {model.Name: list(extra or [])})


def shapes_status(cfg: dict, character=None) -> List[str]:
    """One line per configured scene mesh: no shapes yet / up to date (N shapes) / the game file is newer. Never raises."""
    try:
        face = cfg.get("face")
        if not isinstance(face, dict):
            return ["The project config has no face block"]
        ns = _ns(character)
        mesh_dir = os.path.join(cfg.get("root", ""), face.get("mesh_dir", ""))
        lines = []
        for entry in face.get("meshes") or []:
            path = os.path.join(mesh_dir, entry.get("file", ""))
            for name in entry.get("scene_meshes") or []:
                try:
                    model = _find_mesh(name, ns)
                    if model is None:
                        lines.append("%s: not in the scene" % name)
                        continue
                    stamp = _get_stamp(model)
                    count = model.Geometry.ShapeGetCount()
                    if not stamp or count == 0:
                        lines.append("%s: no shapes yet" % name)
                        continue
                    if not os.path.isfile(path):
                        lines.append("%s: %d shapes, but the game file %s is missing" % (name, count, path))
                        continue
                    parts = stamp.split("|")
                    if len(parts) != 3 or parts[0] != os.path.basename(path):
                        lines.append("%s: shapes from another file (run Add / update face)" % name)
                    elif int(os.path.getmtime(path)) > int(parts[1]):
                        lines.append("%s: the game file is newer (run Add / update face)" % name)
                    else:
                        lines.append("%s: up to date (%d shapes)" % (name, count))
                except Exception as e:  # noqa: BLE001 - status must never raise
                    lines.append("%s: cannot check (%s)" % (name, e))
        return lines
    except Exception as e:  # noqa: BLE001
        return ["Face status failed: %s" % e]


# MARK: Board names

BOARD_STAMP = "uebridge_face_board"  # string property on the board root; its value is the fine control's short name
CTRL_SIZE = 60.0  # marker Size: 100 = 2 cm across (bounding box +-1 cm, run-measured), so 60 = 1.2 cm in board cm
FINE_CTRL_SIZE = 100.0
NULL_SIZE = 1.0
PICTURE_Z_CM = -0.2
# FBModelPlane (run-measured): 200 x 200 cm in its local XZ plane, normal +Y, UV u along +X and v along -Z; local rotation
# (90, 0, 0) turns it to face +Z with v along +Y.
PLANE_SIZE_CM = 200.0
PLANE_ROT = (90.0, 0.0, 0.0)
BIG = 1.0e6
LOOKS = {"2d": "kFBMarkerLookSphere", "v": "kFBMarkerLookCube", "h": "kFBMarkerLookCube"}


def _character_of(character):
    if character is None or isinstance(character, str):
        return sc.find_character(character)
    return character


def _board_names(board: dict, ns: str) -> dict:
    name = board.get("name") or "face_board"
    return {"root": ns + name, "follow": ns + name + "_follow", "position": ns + name + "_follow_position",
            "rotation": ns + name + "_follow_rotation", "relation": ns + name + "_relation",
            "picture": ns + name + "_picture", "material": name + "_picture_material",
            "texture": name + "_picture_texture", "shader": name + "_picture_shader",
            "ctrl": ns + (board.get("ctrl") or "face_CTRL")}


def _zero_name(ns: str, control: str) -> str:
    return "%sface_%s_ZERO" % (ns, control)


def _ctrl_name(ns: str, control: str) -> str:
    return "%sface_%s_CTRL" % (ns, control)


def _by_name(items, name: str):
    for x in items:
        if x.Name == name or x.LongName == name:
            return x
    return None


# MARK: Board helpers

def _vec_close(a, b, tol: float = 1e-6) -> bool:
    return max(abs(float(x) - float(y)) for x, y in zip(a, b)) <= tol


def _new_child(cls, long_name: str, parent, size=None):
    """camera._new_model + zeroed pivots. CRITICAL: a model parented before it was evaluated can keep pivot offsets and sit
    elsewhere with the same local values (camera rig, run-observed)."""
    m = camera._new_model(cls, long_name, parent, size)
    for name in camera._PIVOT_PROPS:
        p = m.PropertyList.Find(name)
        if p is not None:
            p.Data = FBVector3d(0, 0, 0)
    return m


_KINDS = {"t": FBModelTransformationType.kModelTranslation, "r": FBModelTransformationType.kModelRotation,
          "s": FBModelTransformationType.kModelScaling}
_ATTR = {"t": "Translation", "r": "Rotation", "s": "Scaling"}


def _set_local(m, **values) -> List[str]:
    """Sets local t / r / s that differ; returns what changed."""
    changed = []
    for key, v in values.items():
        if not _vec_close(list(getattr(m, _ATTR[key])), v):
            m.SetVector(FBVector3d(*v), _KINDS[key], False)
            changed.append(_ATTR[key])
    return changed


def _set_prop(m, name: str, value) -> bool:
    p = m.PropertyList.Find(name)
    if p is None:
        return False
    if isinstance(value, float) and abs(float(p.Data) - value) <= 1e-9:
        return False
    if not isinstance(value, float) and p.Data == value:
        return False
    p.Data = value
    return True


def _ensure_follow_con(kind: str, long_name: str, obj, source, rep) -> None:
    """Position / Rotation constraint without Snap (zero offset): `obj` takes `source`'s global position / rotation."""
    con = camera._find_constraint(long_name)
    if con is not None:
        refs_ok = (con.ReferenceGetCount(0) == 1 and con.ReferenceGetCount(1) == 1 and
                   con.ReferenceGet(0, 0).LongName == obj.LongName and con.ReferenceGet(1, 0).LongName == source.LongName)
        if refs_ok:
            if not con.Active:
                con.Active = True
                rep["updated"].append(long_name + " (active)")
            else:
                rep["unchanged"].append(long_name)
            return
        con.Active = False
        con.FBDelete()
    con = FBConstraintManager().TypeCreateConstraint(kind)
    if con is None:
        raise BridgeError("Could not create a %s constraint" % kind)
    con.Name = long_name
    con.ReferenceAdd(0, obj)
    con.ReferenceAdd(1, source)
    con.Active = True
    rep["created"].append("%s (%s from %s)" % (long_name, kind, source.LongName))


def _lock_transform(m, kind: str) -> List[str]:
    """Locks what a control must not do: rotation and scaling entirely, Z translation and the axis its kind has not.
    Locks refuse script writes and keys too (run: Translation member-locked on X/Z kept 0 through Translation =,
    SetVector and keys) and survive a save; the translation limits (_set_limits) then bound the axes that do move."""
    changed = []
    tr = m.PropertyList.Find("Lcl Translation")
    want = (kind == "v", kind == "h", True)
    for i, locked in enumerate(want):
        if bool(tr.IsMemberLocked(i)) != locked:
            tr.SetMemberLocked(i, locked)
            changed.append("lock T%s" % "XYZ"[i])
    for pname in ("Lcl Rotation", "Lcl Scaling"):
        p = m.PropertyList.Find(pname)
        if not p.IsLocked():
            p.SetLocked(True)
            changed.append("lock " + pname)
    return changed


def _set_limits(m, limits) -> bool:
    """Translation limits; limits = ((xmin, xmax), (ymin, ymax)), Z is 0. CRITICAL: only through PropertyList (the
    model has no Python attributes of these names; assigning one just adds a Python attribute). Run: limits clamp the
    evaluated (global) position and keyed values, but a direct Translation write reads back unclamped, so readers clamp
    again (face_math.control_value, the relation's side boxes)."""
    (xl, xh), (yl, yh) = limits
    want = {"TranslationActive": True, "TranslationMin": (xl, yl, 0.0), "TranslationMax": (xh, yh, 0.0)}
    for a in "XYZ":
        want["TranslationMin" + a] = True
        want["TranslationMax" + a] = True
    changed = False
    for name, v in want.items():
        p = m.PropertyList.Find(name)
        if p is None:
            raise BridgeError("%s has no property %s" % (m.LongName, name))
        if isinstance(v, tuple):
            if not _vec_close(list(p.Data), v):
                p.Data = FBVector3d(*v)
                changed = True
        elif bool(p.Data) != v:
            p.Data = v
            changed = True
    return changed


def _marker_look(m, look_name: str, color, size: float) -> List[str]:
    changed = []
    look = getattr(FBMarkerLook, look_name)
    if m.Look != look:
        m.Look = look
        changed.append("look")
    if not _vec_close(list(m.Color), color):
        m.Color = FBColor(*color)
        changed.append("color")
    if abs(m.Size - size) > 1e-6:
        m.Size = size
        changed.append("size")
    return changed


# MARK: Board

def _ensure_board(spec: dict, n: dict, ns: str, rep: Dict[str, list]):
    b = spec["board"]
    scene = FBSystem().Scene
    head = _find_any(b.get("follow_joint", ""), ns)
    orient = _find_any(b.get("orient_joint", ""), ns)
    for key, m in (("follow_joint", head), ("orient_joint", orient)):
        if m is None:
            raise BridgeError("The face board's %s '%s' is not in the scene" % (key, b.get(key)))

    follow = camera._find_model(n["follow"])
    if follow is None:
        follow = _new_child(FBModelNull, n["follow"], None, NULL_SIZE)
        follow.Show = False
        rep["created"].append(n["follow"])
    else:
        rep["unchanged"].append(n["follow"])
    scene.Evaluate()
    _ensure_follow_con("Position", n["position"], follow, head, rep)
    _ensure_follow_con("Rotation", n["rotation"], follow, orient, rep)
    scene.Evaluate()

    offset = [float(v) for v in b.get("offset_cm", (0.0, 0.0, 0.0))]
    s = float(b.get("scale", 1.0))
    root = camera._find_model(n["root"])
    if root is None:
        root = _new_child(FBModelNull, n["root"], follow, NULL_SIZE)
        rep["created"].append(n["root"])
        new_root = True
    else:
        new_root = False
    changed = []
    if root.Parent is None or root.Parent.LongName != follow.LongName:
        root.Parent = follow
        changed.append("parent")
    changed += _set_local(root, t=offset, r=(0.0, 0.0, 0.0), s=(s, s, s))
    p = root.PropertyList.Find(BOARD_STAMP)
    if p is None:
        p = root.PropertyCreate(BOARD_STAMP, FBPropertyType.kFBPT_charptr, "String", False, True, None)
    if str(p.Data) != n["ctrl"].split(":")[-1]:
        p.Data = n["ctrl"].split(":")[-1]
        changed.append("stamp")
    if not new_root:
        rep["updated" if changed else "unchanged"].append(n["root"] + (" (%s)" % ", ".join(changed) if changed else ""))
    scene.Evaluate()

    _ensure_fine_ctrl(spec, n, root, rep)
    dr = float(b.get("default_range", 2.0))
    colors = b.get("colors") or {}
    known = set()
    for c in spec["controls"]:
        known.add(c["name"])
        zname, cname = _zero_name(ns, c["name"]), _ctrl_name(ns, c["name"])
        pos = [float(v) for v in c.get("pos", (0.0, 0.0))] + [0.0]
        zero = camera._find_model(zname)
        if zero is None:
            zero = _new_child(FBModelNull, zname, root, NULL_SIZE)
            _set_local(zero, t=pos, r=(0.0, 0.0, 0.0), s=(1.0, 1.0, 1.0))
            rep["created"].append(zname)
        else:
            ch = []
            if zero.Parent is None or zero.Parent.LongName != root.LongName:
                zero.Parent = root
                ch.append("parent")
            ch += _set_local(zero, t=pos, r=(0.0, 0.0, 0.0), s=(1.0, 1.0, 1.0))
            rep["updated" if ch else "unchanged"].append(zname + (" (%s)" % ", ".join(ch) if ch else ""))
        mk = camera._find_model(cname)
        if mk is None:
            mk = _new_child(FBModelMarker, cname, zero, CTRL_SIZE)
            mk.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelTranslation, False)
            created = True
        else:
            created = False
        ch = []
        if mk.Parent is None or mk.Parent.LongName != zero.LongName:
            mk.Parent = zero  # the control's own translation and keys are never touched
            ch.append("parent")
        color = colors.get(c.get("color"), (1.0, 1.0, 1.0))
        ch += _marker_look(mk, LOOKS[c["kind"]], color, CTRL_SIZE)
        if _set_limits(mk, fm.control_limits(c, dr)):
            ch.append("limits")
        ch += _lock_transform(mk, c["kind"])
        if created:
            rep["created"].append(cname)
        else:
            rep["updated" if ch else "unchanged"].append(cname + (" (%s)" % ", ".join(ch) if ch else ""))
    for child in list(root.Children):
        if child.Name.startswith("face_") and child.Name.endswith("_ZERO") and child.Name[5:-5] not in known:
            rep["unchanged"].append("%s (not in the controls file, left alone with its keys)" % child.LongName)
    scene.Evaluate()
    return root


def _fine_ranges(spec: dict) -> List[Tuple[str, Tuple[float, float]]]:
    """Every number property of the fine control: the fine curves, then the extra curves (no shape, no relation box)."""
    return ([(c, spec["ranges"][c]) for c in spec["fine"]] +
            [(e["name"], e["range"]) for e in spec.get("extra_curves") or []])


def _ensure_fine_ctrl(spec: dict, n: dict, root, rep: Dict[str, list]) -> None:
    lay = fm.picture_layout(spec)
    pos = list(lay["ctrl_pos"]) + [0.0]
    ctrl = camera._find_model(n["ctrl"])
    if ctrl is None:
        ctrl = _new_child(FBModelMarker, n["ctrl"], root, FINE_CTRL_SIZE)
        _set_local(ctrl, t=pos, r=(0.0, 0.0, 0.0), s=(1.0, 1.0, 1.0))
        ctrl.Look = FBMarkerLook.kFBMarkerLookBox
        ctrl.Color = FBColor(0.85, 0.85, 0.85)
        _lock_transform(ctrl, "none")
        rep["created"].append(n["ctrl"])
    else:
        ch = []
        if ctrl.Parent is None or ctrl.Parent.LongName != root.LongName:
            ctrl.Parent = root
            ch.append("parent")
        ch += _set_local(ctrl, t=pos)
        rep["updated" if ch else "unchanged"].append(n["ctrl"] + (" (%s)" % ", ".join(ch) if ch else ""))
    for name, (lo, hi) in _fine_ranges(spec):
        label = "%s.%s" % (n["ctrl"], name)
        p = ctrl.PropertyList.Find(name)
        if p is None:
            p = ctrl.PropertyCreate(name, FBPropertyType.kFBPT_double, "Number", True, True, None)
            if p is None:
                raise BridgeError("Could not create property '%s' on %s" % (name, n["ctrl"]))
            p.SetMin(lo)
            p.SetMax(hi)
            p.Data = 0.0
            p.SetAnimated(True)
            rep["created"].append(label)
            continue
        ch = []
        if abs(p.GetMin() - lo) > 1e-9 or abs(p.GetMax() - hi) > 1e-9:
            p.SetMin(lo)
            p.SetMax(hi)
            ch.append("range")
        if not p.IsAnimated():
            # A key-less user property loses the animated flag on save (run-observed); the relation needs it.
            p.SetAnimated(True)
        rep["updated" if ch else "unchanged"].append(label + (" (%s)" % ", ".join(ch) if ch else ""))
    fine = {name for name, _ in _fine_ranges(spec)}
    for p in ctrl.PropertyList:
        if p.IsUserProperty() and p.Name not in fine and p.Name != BOARD_STAMP:
            rep["unchanged"].append("%s.%s (not a fine curve of the spec, left alone)" % (n["ctrl"], p.Name))


# MARK: Preview relation

def _node(nodes, name: str):
    for x in nodes.Nodes:
        if x.Name == name:
            return x
    return None


class _Expr:
    """Builds number maths in a relation constraint. An operand is an animation out node or a plain float (constants are
    folded in Python). Results are memoised by input identity, so one out node fans out to every reader."""

    COLS = {"sender": 0, "v2n": 1, "side": 2, "sum": 3, "clamp": 4, "alias": 5, "stage": 6, "x100": 7, "receiver": 8}

    def __init__(self, rel):
        self.rel = rel
        self.boxes = 0
        self.links = 0
        self.rows: Dict[int, int] = {}
        self.memo: dict = {}
        self.bounds: Dict[int, Tuple[float, float]] = {}
        self.keep: list = []  # keeps node wrappers alive so id() stays unique

    def place(self, box, col: str) -> None:
        c = self.COLS[col]
        row = self.rows.get(c, 0)
        self.rows[c] = row + 1
        try:
            self.rel.SetBoxPosition(box, 40 + c * 380, 40 + row * 90)
        except Exception:  # noqa: BLE001 - layout only
            pass

    def box(self, group: str, name: str, col: str):
        b = self.rel.CreateFunctionBox(group, name)
        if b is None:
            raise BridgeError("The relation constraint has no function box %s / %s" % (group, name))
        self.boxes += 1
        self.place(b, col)
        return b

    def connect(self, src, dst) -> None:
        if src is None or dst is None or not FBConnect(src, dst):
            raise BridgeError("Relation: could not connect %s -> %s" % (getattr(src, "Name", src), getattr(dst, "Name", dst)))
        self.links += 1

    def feed(self, box, inp: str, operand) -> None:
        node = _node(box.AnimationNodeInGet(), inp)
        if node is None:
            raise BridgeError("Relation: box %s has no input %s" % (box.Name, inp))
        if isinstance(operand, (int, float)):
            node.WriteData([float(operand)])
        else:
            self.connect(operand, node)

    def out(self, box, name: str = "Result"):
        node = _node(box.AnimationNodeOutGet(), name)
        self.keep.append(node)
        return node

    def so(self, x, scale: float, offset: float, lo: float, hi: float, col: str):
        """clamp(x * scale + offset, lo, hi) (the 'Scale And Offset (Number)' box ALWAYS clamps: Clamp Min = Max = 0 gives
        0, run-verified)."""
        if isinstance(x, (int, float)):
            return min(max(x * scale + offset, lo), hi)
        key = ("so", id(x), scale, offset, lo, hi)
        if key not in self.memo:
            b = self.box("Number", "Scale And Offset (Number)", col)
            self.feed(b, "X", x)
            self.feed(b, "Scale Factor", scale)
            self.feed(b, "Offset", offset)
            self.feed(b, "Clamp Max", hi)
            self.feed(b, "Clamp Min", lo)
            o = self.out(b)
            self.bounds[id(o)] = (lo, hi)
            self.memo[key] = o
        return self.memo[key]

    def clamp(self, x, lo: float, hi: float, col: str = "clamp"):
        if not isinstance(x, (int, float)):
            bl, bh = self.bounds.get(id(x), (-BIG, BIG))
            if bl >= lo and bh <= hi:
                return x
        return self.so(x, 1.0, 0.0, lo, hi, col)

    def sum(self, items: list, col: str = "sum"):
        nodes = [x for x in items if not isinstance(x, (int, float))]
        const = sum(float(x) for x in items if isinstance(x, (int, float)))
        if not nodes:
            return const
        if len(nodes) == 1 and const == 0.0:
            return nodes[0]
        pending = nodes + ([const] if const else [])
        while len(pending) > 1:
            chunk, pending = pending[:10], pending[10:]
            b = self.box("Number", "Sum 10 numbers", col)
            for slot, op in zip("abcdefghij", chunk):
                self.feed(b, slot, op)
            pending.insert(0, self.out(b))
        return pending[0]

    def sub(self, a, b, col: str = "stage"):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return float(a) - float(b)
        key = ("sub", id(a), id(b), a if isinstance(a, float) else None, b if isinstance(b, float) else None)
        if key not in self.memo:
            box = self.box("Number", "Subtract (a - b)", col)
            self.feed(box, "a", a)
            self.feed(box, "b", b)
            self.memo[key] = self.out(box)
        return self.memo[key]


def _shaped_meshes(cfg: dict, ns: str) -> list:
    face = cfg.get("face") or {}
    names: List[str] = []
    for e in face.get("meshes") or []:
        names += [x for x in e.get("scene_meshes") or [] if x not in names]
    names += [p.get("scene_mesh") for p in face.get("pupil_preview") or [] if p.get("scene_mesh") not in names]
    out = []
    for name in names:
        m = _find_mesh(name, ns)
        if m is not None and m.Geometry.ShapeGetCount() > 0:
            out.append(m)
    return out


def _build_relation(spec: dict, cfg: dict, n: dict, ns: str, root, rep: Dict[str, list]) -> dict:
    """The preview: every shape property = face_math.shape_weights(curve_values(controls, fine)) x 100, live."""
    dr = float(spec["board"].get("default_range", 2.0))
    ranges = spec["ranges"]
    rel = FBConstraintRelation(n["relation"])
    ex = _Expr(rel)

    # Senders: each control's local translation (one Vector to Number per control) and the fine properties.
    axis_out: Dict[str, Dict[str, object]] = {}
    for c in spec["controls"]:
        mk = camera._find_model(_ctrl_name(ns, c["name"]))
        src = rel.SetAsSource(mk)
        src.UseGlobalTransforms = False  # out node "Lcl Translation"
        ex.place(src, "sender")
        v2n = ex.box("Converters", "Vector to Number", "v2n")
        ex.connect(_node(src.AnimationNodeOutGet(), "Lcl Translation"), _node(v2n.AnimationNodeInGet(), "V"))
        axis_out[c["name"]] = {"x": ex.out(v2n, "X"), "y": ex.out(v2n, "Y")}
    ctrl = camera._find_model(n["ctrl"])
    fine_out: Dict[str, object] = {}
    if spec["fine"]:
        fsrc = rel.SetAsSource(ctrl)
        ex.place(fsrc, "sender")
        outs = fsrc.AnimationNodeOutGet()
        for name in spec["fine"]:
            node = _node(outs, name)
            if node is None:
                rep["notes"].append("WARNING %s.%s is not animated; the preview ignores it" % (n["ctrl"], name))
            else:
                ex.keep.append(node)
                fine_out[name] = node

    # Per curve: sum of side * gain over every control side naming it (+ its fine property), clamped to its range.
    # One box per side and gain: clamp(lclT * sign * gain / range) between 0 and gain == clamp(side, 0, 1) * gain.
    terms: Dict[str, list] = {}
    for c in spec["controls"]:
        rng = fm.control_range(c, dr)
        for axis, sides in c["axes"].items():
            for side, items in sides.items():
                sign = 1.0 if side == "pos" else -1.0
                for curve, gain in items:
                    lo, hi = (0.0, gain) if gain >= 0 else (gain, 0.0)
                    terms.setdefault(curve, []).append(ex.so(axis_out[c["name"]][axis], sign * gain / rng, 0.0, lo, hi,
                                                             "side"))
    curve_memo: dict = {}

    def curve(cn: str):
        if cn not in curve_memo:
            items = list(terms.get(cn, []))
            if cn in fine_out:
                items.append(fine_out[cn])
            lo, hi = ranges.get(cn, (0.0, 1.0))
            curve_memo[cn] = ex.clamp(ex.sum(items), lo, hi)
        return curve_memo[cn]

    alias_memo: dict = {}

    def with_alias(cn: str):
        """The curve plus every alias that targets it, clamped after each (face_math.shape_weights)."""
        if cn not in alias_memo:
            v = curve(cn)
            for alias, targets in spec["aliases"].items():
                if cn in targets:
                    a = curve(alias)
                    if isinstance(a, float) and a == 0.0:
                        continue
                    lo, hi = ranges.get(cn, (0.0, 1.0))
                    v = ex.clamp(ex.sum([v, a], "alias"), lo, hi, "alias")
            alias_memo[cn] = v
        return alias_memo[cn]

    def key_weight(cn: str, shape: str):
        """Piecewise-linear weight of in-between key `shape` of curve `cn` (face_math.stage_keys / _interpolate)."""
        keys = fm.stage_keys(spec, cn)
        pts = [0.0] + [p for _, p in keys]
        k = 1 + [s for s, _ in keys].index(shape)
        v = with_alias(cn)
        d0 = pts[k] - pts[k - 1]
        a = ex.so(v, 1.0 / d0, -pts[k - 1] / d0, 0.0, 1.0, "stage")
        if k == len(keys):
            return a
        d1 = pts[k + 1] - pts[k]
        return ex.sub(a, ex.so(v, 1.0 / d1, -pts[k] / d1, 0.0, 1.0, "stage"))

    def weight(shape: str, have: set):
        if shape in spec["aliases"]:
            return 0.0
        for e in spec["in_betweens"]:
            stages = [s for s, _ in e["stages"]]
            if shape == e["curve"] or shape in stages:
                active = e["curve"] in have and all(s in have for s in stages)
                if active:
                    return key_weight(e["curve"], shape)
                return 0.0 if shape in stages else with_alias(shape)
        return with_alias(shape) if shape in ranges else 0.0

    meshes = _shaped_meshes(cfg, ns)
    others = extra_shape_names(cfg)  # another feature's shapes: neither driven nor set to 0 here
    driven = 0
    for mesh in meshes:
        shapes = [s for s in _shape_names(mesh) if s not in others]
        have = set(shapes)
        dst = rel.ConstrainObject(mesh)
        ex.place(dst, "receiver")
        ins = dst.AnimationNodeInGet()
        for s in shapes:
            w = weight(s, have)
            prop = mesh.PropertyList.Find(s)
            if isinstance(w, float):
                if prop is not None:
                    prop.Data = w * 100.0
                continue
            target = _node(ins, s)
            if target is None:
                rep["notes"].append("WARNING %s.%s is not animated; the preview cannot drive it" % (mesh.Name, s))
                continue
            ex.connect(ex.so(w, 100.0, 0.0, -BIG, BIG, "x100"), target)
            driven += 1
    rel.Active = True
    stats = {"boxes": ex.boxes, "links": ex.links, "senders": len(spec["controls"]) + (1 if fine_out else 0),
             "receivers": len(meshes), "driven": driven}
    rep["notes"].append("%s: %d function boxes, %d connections, %d shape properties driven on %d meshes"
                        % (n["relation"], stats["boxes"], stats["links"], driven, len(meshes)))
    return stats


# MARK: Picture

BG_RGB = (36, 37, 41)
OUTLINE_RGB = (92, 94, 102)
TEXT_RGB = (220, 221, 226)
CAP_RGB = (160, 162, 170)
TITLE_CM, LABEL_CM, CAP_CM = 1.2, 1.0, 0.85  # font pixel heights in board cm (checked on a painted PNG)
_qt_app = None


def paint_board(spec: dict, path: str) -> Tuple[int, int]:
    """Paints the board picture (PNG) from the spec: every control's travel area, rest cross, label and side words. The
    picture's centre is board (0, 0); face_math.picture_layout gives its size. Returns (width_px, height_px)."""
    global _qt_app
    from PySide6 import QtCore, QtGui  # only here: the rest of this module runs without Qt
    if QtGui.QGuiApplication.instance() is None:
        _qt_app = QtGui.QGuiApplication([])
    lay = fm.picture_layout(spec)
    ppc, w, h = lay["px_per_cm"], lay["width_px"], lay["height_px"]
    hw, hh = lay["width_cm"] / 2, lay["height_cm"] / 2
    b = spec["board"]
    dr = float(b.get("default_range", 2.0))
    colors = b.get("colors") or {}

    def pt(x, y):
        return QtCore.QPointF((x + hw) * ppc, (hh - y) * ppc)

    def rect(x0, x1, y0, y1):
        return QtCore.QRectF(pt(x0, y1), pt(x1, y0))

    def font(size_cm, bold=False):
        f = QtGui.QFont("Arial")
        f.setPixelSize(max(6, int(round(size_cm * ppc))))
        f.setBold(bold)
        return f

    AL = QtCore.Qt.AlignmentFlag
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_ARGB32)
    img.fill(QtGui.QColor(*BG_RGB))
    p = QtGui.QPainter(img)
    try:
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        p.setPen(QtGui.QPen(QtGui.QColor(*OUTLINE_RGB), 0.1 * ppc))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect(-hw + 0.4, hw - 0.4, -hh + 0.4, hh - 0.4), 1.2 * ppc, 1.2 * ppc)
        p.setFont(font(TITLE_CM, True))
        p.setPen(QtGui.QColor(*TEXT_RGB))
        p.drawText(rect(-hw, hw, hh - 2.2, hh - 0.8), int(AL.AlignHCenter | AL.AlignVCenter), "FACE")
        cx, cy = lay["ctrl_pos"]
        p.setFont(font(CAP_CM))
        p.setPen(QtGui.QColor(*CAP_RGB))
        p.drawText(rect(cx - 6.0, cx - 1.0, cy - 1.0, cy + 1.0), int(AL.AlignRight | AL.AlignVCenter),
                   str(b.get("ctrl") or "face_CTRL"))

        for c in spec["controls"]:
            x0, x1, y0, y1 = fm.control_area(c, dr)
            px, py = (float(v) for v in c.get("pos", (0.0, 0.0)))
            col = [int(round(255 * min(max(float(v), 0.0), 1.0))) for v in colors.get(c.get("color"), (1, 1, 1))]
            fill = QtGui.QColor(col[0], col[1], col[2], 45)
            p.setPen(QtGui.QPen(QtGui.QColor(*col), 0.12 * ppc))
            p.setBrush(fill)
            r = rect(x0, x1, y0, y1)
            rad = min(0.5, (x1 - x0) / 2, (y1 - y0) / 2) * ppc
            p.drawRoundedRect(r, rad, rad)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.setPen(QtGui.QPen(QtGui.QColor(*TEXT_RGB), 0.06 * ppc))
            t = 0.4
            p.drawLine(pt(px - t, py), pt(px + t, py))
            p.drawLine(pt(px, py - t), pt(px, py + t))
            caps = c.get("caps") or {}
            p.setFont(font(CAP_CM))
            p.setPen(QtGui.QColor(*CAP_RGB))
            ch = CAP_CM * 1.3
            if caps.get("up"):
                p.drawText(rect(px - 5, px + 5, y1 + 0.1, y1 + 0.1 + ch), int(AL.AlignHCenter | AL.AlignBottom), caps["up"])
            below = min(y0, py - t) - 0.1  # a one-way slider ends at its rest cross
            if caps.get("down"):
                p.drawText(rect(px - 5, px + 5, below - ch, below), int(AL.AlignHCenter | AL.AlignTop), caps["down"])
                below -= ch
            if caps.get("left"):
                p.drawText(rect(x0 - 6.2, x0 - 0.2, py - ch / 2, py + ch / 2), int(AL.AlignRight | AL.AlignVCenter),
                           caps["left"])
            if caps.get("right"):
                p.drawText(rect(x1 + 0.2, x1 + 6.2, py - ch / 2, py + ch / 2), int(AL.AlignLeft | AL.AlignVCenter),
                           caps["right"])
            p.setFont(font(LABEL_CM, True))
            p.setPen(QtGui.QColor(*TEXT_RGB))
            p.drawText(rect(px - 5, px + 5, below - LABEL_CM * 1.4, below), int(AL.AlignHCenter | AL.AlignTop),
                       str(c.get("label") or c["name"]).upper())
    finally:
        p.end()
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    if not img.save(path, "PNG"):
        raise BridgeError("Could not write the board picture %s" % path)
    return w, h


def _ensure_picture(spec: dict, n: dict, root, rep: Dict[str, list]):
    """Paints the picture and shows it on a plane behind the controls (not pickable, not transformable)."""
    scene = FBSystem().Scene
    path = spec["picture_path"]
    w, h = paint_board(spec, path)
    lay = fm.picture_layout(spec)
    plane = camera._find_model(n["picture"])
    created = plane is None
    if created:
        plane = _new_child(FBModelPlane, n["picture"], root)
    ch = []
    if plane.Parent is None or plane.Parent.LongName != root.LongName:
        plane.Parent = root
        ch.append("parent")
    ch += _set_local(plane, t=(0.0, 0.0, PICTURE_Z_CM), r=PLANE_ROT,
                     s=(lay["width_cm"] / PLANE_SIZE_CM, 1.0, lay["height_cm"] / PLANE_SIZE_CM))
    for prop in ("Pickable", "Transformable", "Casts Shadows", "Receive Shadows"):
        if _set_prop(plane, prop, False):
            ch.append(prop)

    tex = _by_name(scene.Textures, n["texture"])
    if tex is None:
        tex = FBTexture(path)
        tex.Name = n["texture"]
        ch.append("texture")
    mat = _by_name(scene.Materials, n["material"])
    if mat is None:
        mat = FBMaterial(n["material"])
        ch.append("material")
    if mat.GetTexture(FBMaterialTextureType.kFBMaterialTextureDiffuse) is None:
        mat.SetTexture(tex, FBMaterialTextureType.kFBMaterialTextureDiffuse)
    mat.Diffuse = FBColor(1.0, 1.0, 1.0)
    mat.Ambient = FBColor(1.0, 1.0, 1.0)
    if not any(m.Name == mat.Name for m in plane.Materials):
        plane.Materials.append(mat)
    shader = _by_name(scene.Shaders, n["shader"])
    if shader is None:
        # Unverified headless (no viewer): the flat shader should show the texture without scene lights.
        shader = FBShaderManager().CreateShader("FlatShader")
        if shader is not None:
            shader.Name = n["shader"]
            ch.append("shader")
    if shader is not None and not any(s.Name == shader.Name for s in plane.Shaders):
        plane.Shaders.append(shader)
    plane.Show = True
    if created:
        rep["created"].append("%s (%d x %d px, %.1f x %.1f board cm)" % (n["picture"], w, h, lay["width_cm"],
                                                                          lay["height_cm"]))
    else:
        rep["updated" if ch else "unchanged"].append(n["picture"] + (" (%s)" % ", ".join(ch) if ch else ""))
    rep["notes"].append("picture: %s" % path.replace("\\", "/"))
    return plane


# MARK: Face rig

def ensure_face_rig(cfg: dict, character=None) -> Dict[str, list]:
    """Idempotent get-or-create of the face board, its preview relation and picture (shapes first, via update_shapes).
    The controls' own translation and keys and existing fine properties are never touched; the relation is rebuilt.
    Returns {"created", "updated", "unchanged", "shapes" (update_shapes lines), "notes"}."""
    t0 = time.time()
    spec = fm.load_spec(cfg)
    ch = _character_of(character)
    ns = _ns(ch)
    n = _board_names(spec["board"], ns)
    rep: Dict[str, list] = {"created": [], "updated": [], "unchanged": [], "shapes": [], "notes": []}
    old = camera._find_constraint(n["relation"])
    if old is not None:
        old.Active = False
        old.FBDelete()
    rep["shapes"] = update_shapes(cfg, ch)
    root = _ensure_board(spec, n, ns, rep)
    _build_relation(spec, cfg, n, ns, root, rep)
    _ensure_picture(spec, n, root, rep)
    FBSystem().Scene.Evaluate()
    rep["notes"].append("ensure_face_rig took %.2f s" % (time.time() - t0))
    return rep


def find_face_rig(character=None) -> Optional[dict]:
    """The board's parts: {"root", "follow", "position", "rotation", "ctrl", "controls" {name: marker}, "zeros" {name: null},
    "relation", "picture", "material", "texture", "shader"} (missing parts None), or None when there is no board.
    Found by the stamp on the board root, so no config is needed; the root in the character's namespace wins."""
    ns = _ns(_character_of(character))
    roots = [c for c in FBSystem().Scene.Components
             if isinstance(c, FBModelNull) and c.PropertyList.Find(BOARD_STAMP) is not None]
    if not roots:
        return None
    root = next((r for r in roots if r.LongName.startswith(ns) and ":" not in r.LongName[len(ns):]), roots[0])
    rns = root.LongName[:-len(root.Name)] if root.LongName.endswith(root.Name) else ""
    n = _board_names({"name": root.Name, "ctrl": str(root.PropertyList.Find(BOARD_STAMP).Data)}, rns)
    scene = FBSystem().Scene
    out = {"root": root, "follow": root.Parent, "position": camera._find_constraint(n["position"]),
           "rotation": camera._find_constraint(n["rotation"]), "relation": camera._find_constraint(n["relation"]),
           "ctrl": None, "picture": None, "controls": {}, "zeros": {},
           "material": _by_name(scene.Materials, n["material"]), "texture": _by_name(scene.Textures, n["texture"]),
           "shader": _by_name(scene.Shaders, n["shader"])}
    for child in root.Children:
        if child.LongName == n["ctrl"]:
            out["ctrl"] = child
        elif child.LongName == n["picture"]:
            out["picture"] = child
        elif child.Name.startswith("face_") and child.Name.endswith("_ZERO"):
            name = child.Name[5:-5]
            out["zeros"][name] = child
            mk = next((g for g in child.Children if g.Name == "face_%s_CTRL" % name), None)
            if mk is not None:
                out["controls"][name] = mk
    return out


def remove_face_rig(character=None) -> List[str]:
    """Deletes the board, its constraints, picture and relation. The meshes and their shapes stay."""
    p = find_face_rig(character)
    removed: List[str] = []
    if p is None:
        return removed
    for key in ("relation", "position", "rotation"):
        con = p[key]
        if con is not None:
            con.Active = False
            removed.append(con.LongName)
            con.FBDelete()
    pic = p["picture"]
    if pic is not None:
        for s in list(pic.Shaders):
            pic.Shaders.remove(s)
    for key in ("shader", "material"):
        if p[key] is not None:
            removed.append(p[key].Name)
            p[key].FBDelete()
    tex = p["texture"]
    if tex is not None:
        clip = tex.Video
        removed.append(tex.Name)
        tex.FBDelete()
        if clip is not None:
            clip.FBDelete()
    models = list(p["controls"].values()) + list(p["zeros"].values()) + [p["ctrl"], pic, p["root"]]
    fol = p["follow"]
    if fol is not None and fol.Name.endswith("_follow"):
        models.append(fol)
    for m in models:
        if m is not None:
            removed.append(m.LongName)
            m.FBDelete()
    FBSystem().Scene.Evaluate()
    return removed


# MARK: Reading the board

def read_controls(spec: dict, character=None, parts=None) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """(controls_xy, fine) as the scene shows them now, ready for face_math.curve_values: each control's local translation
    / range clamped to its limits (face_math.control_value), each fine and extra property's value. Controls missing from
    the scene are left out. parts: find_face_rig's result (pass it when reading many frames). CRITICAL: evaluate the frame
    first (Goto + Scene.Evaluate); right after a property became animated the first read can return the old value."""
    parts = parts or find_face_rig(character)
    if parts is None:
        raise BridgeError("The scene has no face board (run Add / update face)")
    dr = float(spec["board"].get("default_range", 2.0))
    xy: Dict[str, Tuple[float, float]] = {}
    for c in spec["controls"]:
        mk = parts["controls"].get(c["name"])
        if mk is not None:
            t = mk.Translation
            xy[c["name"]] = fm.control_value(c, dr, float(t[0]), float(t[1]))
    fine: Dict[str, float] = {}
    if parts["ctrl"] is not None:
        for name, _ in _fine_ranges(spec):
            prop = parts["ctrl"].PropertyList.Find(name)
            if prop is not None:
                fine[name] = float(prop.Data)
    return xy, fine


# MARK: Animator actions

@contextmanager
def _base_layer():
    """The current take's base layer (0) is current inside the block; the animator's layer is restored afterwards.
    CRITICAL: reading a curve (FCurve, Nodes[i], Keys) while a NON-base layer is current CREATES an empty curve there,
    which changes what the take evaluates to and is saved with the scene (see scene.snapshot)."""
    take = FBSystem().CurrentTake
    layer = take.GetCurrentLayer() if take is not None else 0
    if layer != 0:
        take.SetCurrentLayer(0)
    try:
        yield
    finally:
        if layer != 0:
            take.SetCurrentLayer(layer)


def reset_controls(character=None) -> List[str]:
    """Every board control's translation and every number property of the fine control to 0 at the current frame. A
    property's curves that already have keys on the BASE layer of the current take get a 0 key there; nothing else is
    keyed, and the animator's current layer is left as it was. Returns what was changed ([] when nothing was off 0)."""
    parts = find_face_rig(character)
    if parts is None:
        raise BridgeError("The scene has no face board (run Add / update face)")
    now = FBTime(FBSystem().LocalTime)
    props = [(mk.LongName, mk.Translation, True) for mk in parts["controls"].values()]
    if parts["ctrl"] is not None:
        for p in parts["ctrl"].PropertyList:
            if p.IsUserProperty() and p.Name != BOARD_STAMP and isinstance(p.Data, float):
                props.append(("%s.%s" % (parts["ctrl"].LongName, p.Name), p, False))
    changed = []
    with _base_layer():
        for label, prop, vector in props:
            keyed = [fc for fc in sc._fcurves(prop) if fc is not None and len(fc.Keys)]
            old = [float(v) for v in prop.Data] if vector else [float(prop.Data)]
            if all(abs(v) < 1e-9 for v in old) and not keyed:
                continue
            prop.Data = FBVector3d(0.0, 0.0, 0.0) if vector else 0.0
            for fc in keyed:
                fc.KeyAdd(now, 0.0)
            changed.append(label + (" (keyed)" if keyed else ""))
    FBSystem().Scene.Evaluate()
    return changed


def select_controls(character=None) -> int:
    """Selects the board's control markers and the fine control, nothing else (so a key hits all of them). Returns the count."""
    parts = find_face_rig(character)
    if parts is None:
        raise BridgeError("The scene has no face board (run Add / update face)")
    want = list(parts["controls"].values()) + ([parts["ctrl"]] if parts["ctrl"] is not None else [])
    names = {m.LongName for m in want}
    for m in sc._selected_models():
        if m.LongName not in names:
            m.Selected = False
    for m in want:
        m.Selected = True
    return len(want)


# MARK: Export

def _keyed_channels(spec: dict, parts: dict) -> Tuple[Dict[str, Tuple[bool, bool]], set]:
    """({control: (x has keys, y has keys)}, {fine / extra property with keys}) on the BASE layer of the current take.
    The animator's current layer is left as it was (reads on another layer would create curves, see _base_layer)."""
    def has_keys(fc):
        return fc is not None and len(fc.Keys) > 0
    ctrls = {}
    fine = set()
    with _base_layer():
        for name, mk in parts["controls"].items():
            fcs = sc._fcurves(mk.Translation)
            ctrls[name] = (len(fcs) > 0 and has_keys(fcs[0]), len(fcs) > 1 and has_keys(fcs[1]))
        if parts["ctrl"] is not None:
            for name, _ in _fine_ranges(spec):
                prop = parts["ctrl"].PropertyList.Find(name)
                if prop is not None and any(has_keys(fc) for fc in sc._fcurves(prop)):
                    fine.add(name)
    return ctrls, fine


def _keyed_elsewhere(props: Dict[str, list]) -> set:
    """{name} of props ({name: [property]}) with keys on the base layer of ANOTHER take. Switches takes (base layer of
    each, see _base_layer) and restores the current take; the caller restores the frame."""
    sysm = FBSystem()
    cur = sysm.CurrentTake
    found = set()
    try:
        for t in sysm.Scene.Takes:
            if t is cur or t.Name == cur.Name or len(found) == len(props):
                continue
            sysm.CurrentTake = t
            with _base_layer():
                for name, plist in props.items():
                    if name not in found and any(fc is not None and len(fc.Keys) for p in plist for fc in sc._fcurves(p)):
                        found.add(name)
    finally:
        sysm.CurrentTake = cur
    return found


def _unkeyed_note(parts: dict, keyed_xy, keyed_fine, xy, fine, tol: float, cap: int = 6) -> Optional[str]:
    """The one line for an animator who posed the face without keying it: controls / properties off 0 at the first
    sampled frame that have no keys in this take nor in any other take. None when there are none.
    Runs: an animated property without keys keeps its own value per take (set while that take is current, or copied
    with it; read right after a take switch it is stale until an Evaluate). One keyed in ANOTHER take can show that
    take's value here (a clean take exported after a keyed one showed its look), so it is not reported. Board controls
    and fine properties are always animated, so IsAnimated cannot tell the cases apart."""
    props: Dict[str, list] = {}
    for c, v in xy.items():
        if any(not k and abs(a) > tol for k, a in zip(keyed_xy.get(c, (False, False)), v)):
            props[c] = [parts["controls"][c].Translation]
    if parts["ctrl"] is not None:
        for k, v in fine.items():
            prop = parts["ctrl"].PropertyList.Find(k)
            if k not in keyed_fine and abs(v) > tol and prop is not None:
                props[k] = [prop]
    if props:
        elsewhere = _keyed_elsewhere(props)
        props = {k: v for k, v in props.items() if k not in elsewhere}
    if not props:
        return None
    names = list(props)
    shown = ", ".join(names[:cap]) + (" +%d" % (len(names) - cap) if len(names) > cap else "")
    return ("face: %d control(s) are off their rest value but have no keys in this take and were not exported (%s)"
            % (len(names), shown))


def curves_for_export(cfg: dict, start: int, stop: int, character=None, notes=None) -> Dict[str, List[float]]:
    """{curve: [one value per frame start..stop]} of the CURRENT take for the export: only curves that are not 0 somewhere
    (face_math.export_curves, tolerance face.zero_tolerance), aliases under their own names. {} when the scene has no
    face board. The current frame and the current animation layer are restored.
    Keys count on the BASE layer only; values are sampled from the full evaluation of all layers.
    notes: a list gets one line (_unkeyed_note) when a control or property is off 0 at start and has no keys in any take
    (one keyed in another take holds that take's value here, so it is not reported).
    CRITICAL: a control axis or property WITHOUT keys in this take counts as 0. An animated property with no keys in a
    take holds whatever value another take left in it (run-observed), so reading it would export another take's face."""
    parts = find_face_rig(character)
    if parts is None:
        return {}
    spec = fm.load_spec(cfg)
    keyed_xy, keyed_fine = _keyed_channels(spec, parts)
    any_keyed = bool(keyed_fine) or any(x or y for x, y in keyed_xy.values())
    want_note = isinstance(notes, list)
    if not any_keyed and not want_note:
        return {}
    tol = float((cfg.get("face") or {}).get("zero_tolerance", DEFAULT_ZERO_TOLERANCE))
    sysm, pc = FBSystem(), FBPlayerControl()
    now = FBTime(sysm.LocalTime)
    rows = []
    first = None
    try:
        # CRITICAL: a property that became animated this session returns its OLD value on the first read after an
        # evaluation (run-observed); read once at another frame, then sample.
        sc.preroll(start)
        read_controls(spec, parts=parts)
        sc.preroll(start)
        for f in range(int(start), int(stop) + 1):
            pc.Goto(sc.frame_time(f))
            sysm.Scene.Evaluate()
            xy, fine = read_controls(spec, parts=parts)
            if first is None:
                first = (xy, fine)
                if not any_keyed:
                    break
            xy = {c: (v[0] if keyed_xy.get(c, (False, False))[0] else 0.0, v[1] if keyed_xy.get(c, (False, False))[1] else 0.0)
                  for c, v in xy.items()}
            fine = {k: v for k, v in fine.items() if k in keyed_fine}
            rows.append(fm.curve_values(spec, xy, fine))
        if want_note and first is not None:
            line = _unkeyed_note(parts, keyed_xy, keyed_fine, first[0], first[1], tol)
            if line:
                notes.append(line)
    finally:
        pc.Goto(now)
        sysm.Scene.Evaluate()
    if not any_keyed:
        return {}
    return fm.export_curves(spec, rows, tol)
