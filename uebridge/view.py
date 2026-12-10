"""First-person view of the scene (preview only, nothing of it is exported): the head of a body mesh collapses through a
shape, configured models and the face board are hidden, and the aim box is shown. Looking through the camera rig's camera
is a separate call (look_through_camera); the view does not switch the viewer's camera.

Config: the project config's camera.view block: {"hide_head": {"mesh", "joint", "collapse_to", "min_weight", "shape"},
"hide": [model names], "aim_box": {"distance_cm", "size_cm", "color", "name"}}. Shapes, Show flags and the aim box are not
exported (the exporter saves the joints only).

Facts (run-verified, MotionBuilder 2025): FBCluster(model) reads the skin: LinkGetCount / LinkGetModel(i), and after
ClusterBegin(i) VertexGetCount / VertexGetNumber(k) / VertexGetWeight(k). VertexGetTransform(pos, rot, scale) gives
inverse(link bind) x mesh bind, so its inverse's translation is the link's bind position in the mesh's local space.
SetCameraInPane works headless.
"""
import json
from typing import Dict, List, Optional, Tuple

from uebridge import BridgeError
from uebridge import camera
from uebridge import face
from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

STATE_PROP = "uebridge_view_state"  # string property: JSON {"shows": {model LongName: Show before the view hid it}}
NO_VIEW = "This project has no camera.view block"
DEFAULT_MIN_WEIGHT = 0.5
DEFAULT_SHAPE = "uebridge_hide_head"
ON_VALUE = 100.0


# MARK: Pure

def head_vertices(weights_by_joint: Dict[str, Dict[int, float]], joint_names: set, min_weight: float) -> List[int]:
    """Vertices whose share of skin weight on `joint_names` is at least `min_weight` (share = weight on the set / all
    weight of the vertex, so unnormalised skins work too). Sorted."""
    total: Dict[int, float] = {}
    inside: Dict[int, float] = {}
    for joint, ws in weights_by_joint.items():
        mine = joint in joint_names
        for v, w in ws.items():
            total[v] = total.get(v, 0.0) + w
            if mine:
                inside[v] = inside.get(v, 0.0) + w
    return sorted(v for v, w in inside.items() if total[v] > 1e-12 and w / total[v] >= min_weight - 1e-9)


# MARK: Config

def view_config(cfg: dict) -> Optional[dict]:
    v = (cfg.get("camera") or {}).get("view")
    return v if isinstance(v, dict) else None


def _view(cfg: dict) -> dict:
    v = view_config(cfg)
    if v is None:
        raise BridgeError(NO_VIEW)
    return v


def _hide_head(cfg: dict) -> Optional[dict]:
    hh = (view_config(cfg) or {}).get("hide_head")
    return hh if isinstance(hh, dict) and hh.get("mesh") else None


def _shape_name(hh: dict) -> str:
    return str(hh.get("shape") or DEFAULT_SHAPE)


# MARK: Skin

def _skin(model) -> Tuple[Dict[str, Dict[int, float]], Dict[str, tuple]]:
    """({joint name: {vertex: weight}}, {joint name: bind position in the mesh's local space}) from the model's cluster."""
    cl = FBCluster(model)
    weights: Dict[str, Dict[int, float]] = {}
    bind: Dict[str, tuple] = {}
    for i in range(cl.LinkGetCount()):
        lm = cl.LinkGetModel(i)
        name = lm.Name if lm is not None else cl.LinkGetName(i)
        cl.ClusterBegin(i)
        try:
            ws = weights.setdefault(name, {})
            for k in range(cl.VertexGetCount()):
                v = cl.VertexGetNumber(k)
                ws[v] = ws.get(v, 0.0) + float(cl.VertexGetWeight(k))
            pos, rot, scl = FBVector3d(), FBVector3d(), FBVector3d()
            cl.VertexGetTransform(pos, rot, scl)
        finally:
            cl.ClusterEnd()
        m = FBMatrix()
        FBTRSToMatrix(m, FBVector4d(pos[0], pos[1], pos[2], 1.0), rot, FBSVector(scl[0], scl[1], scl[2]))
        inv = FBMatrix()
        FBMatrixInverse(inv, m)
        bind[name] = (float(inv[12]), float(inv[13]), float(inv[14]))
    if not weights:
        raise BridgeError("%s has no skin (no cluster links)" % model.LongName)
    return weights, bind


def _subtree(model) -> set:
    out, todo = set(), [model]
    while todo:
        m = todo.pop()
        out.add(m.Name)
        todo.extend(m.Children)
    return out


def hide_offsets(cfg: dict, model, ns: str = "") -> Tuple[Dict[int, tuple], tuple, List[str]]:
    """({vertex: local offset onto the collapse point}, collapse point (mesh-local, bind), notes) for camera.view.hide_head."""
    hh = _hide_head(cfg)
    if hh is None:
        raise BridgeError("camera.view has no hide_head block")
    joint = face._find_any(hh.get("joint", ""), ns)
    if joint is None:
        raise BridgeError("hide_head.joint '%s' is not in the scene" % hh.get("joint"))
    weights, bind = _skin(model)
    notes = []
    target = hh.get("collapse_to", "")
    if target in bind:
        point = bind[target]
    else:
        tm = face._find_any(target, ns)
        if tm is None:
            raise BridgeError("hide_head.collapse_to '%s' is not in the scene" % target)
        g = face._model_matrix(tm)
        inv = face._inverse(model)
        w = (g[12], g[13], g[14])
        point = tuple(inv[r] * w[0] + inv[4 + r] * w[1] + inv[8 + r] * w[2] + inv[12 + r] for r in range(3))
        notes.append("%s does not deform %s; its current position is the collapse point" % (target, model.Name))
    sel = head_vertices(weights, _subtree(joint), float(hh.get("min_weight", DEFAULT_MIN_WEIGHT)))
    geo = model.Geometry
    offsets = {}
    for vi in sel:
        p = geo.VertexGet(vi)
        offsets[vi] = (point[0] - p[0], point[1] - p[1], point[2] - p[2])
    return offsets, point, notes


# MARK: Shape

def _shape_names_for(cfg: dict) -> List[str]:
    hh = _hide_head(cfg)
    return [_shape_name(hh)] if hh else []


def _kept_shape(cfg: dict, model, ns: str) -> list:
    """face.EXTRA_SHAPES provider: the hide shape, rebuilt, for the configured mesh when it already carries it."""
    hh = _hide_head(cfg)
    if hh is None or model.Name != hh["mesh"] or _shape_name(hh) not in face._shape_names(model):
        return []
    return [(_shape_name(hh), hide_offsets(cfg, model, ns)[0])]


face.register_extra_shapes(_shape_names_for, _kept_shape)


def _mesh(cfg: dict, ns: str):
    hh = _hide_head(cfg)
    if hh is None:
        return None, None
    m = face._find_mesh(hh["mesh"], ns)
    if m is None:
        raise BridgeError("hide_head.mesh '%s' is not in the scene" % hh["mesh"])
    return hh, m


def ensure_hide_shape(cfg: dict, character=None) -> List[str]:
    """Builds / refreshes the collapse shape on hide_head.mesh. The mesh's other shapes (the face's) stay. Report lines."""
    _view(cfg)
    ns = face._ns(character)
    hh, model = _mesh(cfg, ns)
    if hh is None:
        return ["camera.view has no hide_head; no head shape"]
    offsets, point, notes = hide_offsets(cfg, model, ns)
    if not offsets:
        raise BridgeError("No vertex of %s is weighted %g or more to %s and below" % (
            model.Name, float(hh.get("min_weight", DEFAULT_MIN_WEIGHT)), hh.get("joint")))
    name = _shape_name(hh)
    existed = name in face._shape_names(model)
    lines = face.rewrite_mesh_shapes(cfg, model, ns, [(name, offsets)])
    lines += notes
    lines.append("%s: shape %s %s, %d vertices collapse onto %s (%.2f, %.2f, %.2f)" % (
        model.Name, name, "refreshed" if existed else "created", len(offsets), hh.get("collapse_to"), *point))
    return lines


# MARK: State

def _holders(cfg: dict, character, ns: str) -> list:
    """Where the remembered Show values may live, preferred first: the camera rig's control, then the head mesh."""
    out = []
    rig = _rig(character)
    if rig is not None and rig.get("ctrl") is not None:
        out.append(rig["ctrl"])
    hh = _hide_head(cfg)
    if hh is not None:
        m = face._find_mesh(hh["mesh"], ns)
        if m is not None:
            out.append(m)
    for name in (view_config(cfg) or {}).get("hide") or []:
        m = face._find_any(name, ns)
        if m is not None:
            out.append(m)
    return out


def _read_state(holders: list) -> Tuple[object, Optional[dict]]:
    for h in holders:
        p = h.PropertyList.Find(STATE_PROP)
        if p is not None and str(p.Data).strip():
            try:
                return h, json.loads(str(p.Data))
            except ValueError:
                return h, {"shows": {}}
    return None, None


def _write_state(holder, state: Optional[dict]) -> None:
    p = holder.PropertyList.Find(STATE_PROP)
    if p is None:
        if state is None:
            return
        p = holder.PropertyCreate(STATE_PROP, FBPropertyType.kFBPT_charptr, "String", False, True, None)
        if p is None:
            raise BridgeError("Could not create property '%s' on %s" % (STATE_PROP, holder.LongName))
    p.Data = json.dumps(state, sort_keys=True) if state is not None else ""


def _targets(cfg: dict, character, ns: str) -> Tuple[list, List[str]]:
    """Models the view hides: camera.view.hide, then the face board's root and everything below it."""
    out, missing = [], []
    for name in (view_config(cfg) or {}).get("hide") or []:
        m = face._find_any(name, ns)
        if m is None:
            missing.append(name)
        else:
            out.append(m)
    board = face.find_face_rig(character)
    if board is not None:
        todo = [board["root"]]
        while todo:
            m = todo.pop(0)
            out.append(m)
            todo.extend(m.Children)
    return out, missing


def _by_long_name(long_name: str):
    for c in FBSystem().Scene.Components:
        if isinstance(c, FBModel) and c.LongName == long_name:
            return c
    return None


def _hidden_now() -> set:
    """face.KEEP_HIDDEN hook: LongNames the view hides at the moment (update_shapes must not show them)."""
    out = set()
    for c in FBSystem().Scene.Components:
        if isinstance(c, FBModel):
            p = c.PropertyList.Find(STATE_PROP)
            if p is not None and str(p.Data).strip():
                try:
                    out.update(json.loads(str(p.Data)).get("shows", {}))
                except ValueError:
                    pass
    return out


if _hidden_now not in face.KEEP_HIDDEN:
    face.KEEP_HIDDEN.append(_hidden_now)


# MARK: Aim box

DEFAULT_AIM_NAME = "camera_AIM"
CUBE_CM = 2.0  # an FBModelCube at scale 1 is 2 cm across (local bounding box +-1 cm, run-measured)
_AIM_LOCKED = ("Lcl Translation", "Lcl Rotation", "Lcl Scaling")


def _rig(character):
    try:
        return camera.find_rig(character)
    except BridgeError:  # no character in the scene
        return None


def has_camera_rig(character=None) -> bool:
    """True when the scene has the camera rig (camera_CTRL). Never raises."""
    return _rig(character) is not None


def _aim_cfg(cfg: dict) -> Optional[dict]:
    ab = (view_config(cfg) or {}).get("aim_box")
    return ab if isinstance(ab, dict) else None


def _aim_box(character):
    rig = _rig(character)
    return rig.get("aim") if rig is not None else None


def _aim_material(box, short: str, color: list) -> Tuple[object, bool]:
    """(the box's tagged material, created?). The colour lives on a material: a mesh cube has no Color of its own."""
    mats = camera.aim_materials(box)
    if mats:
        return mats[0], False
    mat = FBMaterial(short + "_MAT")
    tag = mat.PropertyCreate(camera.AIM_TAG, FBPropertyType.kFBPT_charptr, "String", False, True, None)
    if tag is None:
        raise BridgeError("Could not create property '%s' on %s" % (camera.AIM_TAG, mat.Name))
    tag.Data = "aim box material"
    mat.Diffuse = FBColor(*color)
    box.Materials.append(mat)
    return mat, True


def ensure_aim_box(cfg: dict, character=None) -> List[str]:
    """Get-or-create of the aim box: a mesh cube (FBModelCube, `size_cm` across, coloured by a tagged material) below the
    rig's rest node (camera_OFFSET_PARENT), `distance_cm` in front of the camera's REST position, so it follows the character
    but not camera_CTRL's own animation (after a reload the cube is a plain FBModel and is kept). Created hidden; not pickable; translation / rotation / scaling locked. An older aim
    box that is a marker is replaced by the cube (its shown / hidden state carries over). One report line; skipped without
    a camera rig or an aim_box block."""
    ab = _aim_cfg(cfg)
    if ab is None:
        return ["camera.view has no aim_box; no aim box"]
    rig = _rig(character)
    if rig is None or rig.get("offset_parent") is None:
        return ["No camera rig: no aim box"]
    op = rig["offset_parent"]
    short = str(ab.get("name") or DEFAULT_AIM_NAME)
    dist = float(ab.get("distance_cm", 500.0))
    scale = float(ab.get("size_cm", 10.0)) / CUBE_CM
    color = [float(c) for c in (ab.get("color") or [1.0, 0.3, 0.1])][:3]
    # CRITICAL: camera_OFFSET_PARENT is world-aligned in the stance and camera_OFFSET / _NULL / _CTRL rest at local 0, so at
    # rest the camera looks along the rest node's local +Z (run: local (0, 0, d) = camera position + forward x d).
    want_t, want_r, want_s = [0.0, 0.0, dist], [0.0, 0.0, 0.0], [scale, scale, scale]
    box = rig.get("aim")
    changed: List[str] = []
    replaced = None
    # CRITICAL: a saved + reopened cube comes back as a plain FBModel (run-measured), so test for the marker, not the cube.
    if isinstance(box, FBModelMarker):
        replaced = bool(box.Show)  # older rigs made a marker (hidden with the controllers); keep its Show
        for mat in camera.aim_materials(box):
            mat.FBDelete()
        box.FBDelete()
        box = None
    created = box is None
    if created:
        box = FBModelCube(short)
        if rig["ns"]:
            box.LongName = rig["ns"] + short  # unverified: namespaces are not exercised by the tests
        box.Parent = op
        box.Show = bool(replaced)
        tag = box.PropertyCreate(camera.AIM_TAG, FBPropertyType.kFBPT_charptr, "String", False, True, None)
        if tag is None:
            raise BridgeError("Could not create property '%s' on %s" % (camera.AIM_TAG, short))
        tag.Data = "aim box"
    elif box.Name != short:
        box.Name = short
        changed.append("name")
    mat, new_mat = _aim_material(box, short, color)
    if new_mat and not created:
        changed.append("material")
    elif max(abs(a - b) for a, b in zip(list(mat.Diffuse), color)) > 1e-6:
        mat.Diffuse = FBColor(*color)
        changed.append("color")
    if box.Pickable:
        box.Pickable = False
        changed.append("pickable")
    if camera.ensure_visible(box):  # same reason as camera_CTRL: the rig's top null is not visible
        changed.append("visibility")
    locks = [box.PropertyList.Find(n) for n in _AIM_LOCKED]
    place = [(box.Translation, want_t), (box.Rotation, want_r), (box.Scaling, want_s)]
    if any(max(abs(a - b) for a, b in zip(list(prop), want)) > 1e-6 for prop, want in place):
        for p in locks:
            p.SetLocked(False)
        box.SetVector(FBVector3d(*want_t), FBModelTransformationType.kModelTranslation, False)
        box.SetVector(FBVector3d(*want_r), FBModelTransformationType.kModelRotation, False)
        box.SetVector(FBVector3d(*want_s), FBModelTransformationType.kModelScaling, False)
        if not created:
            changed.append("placement")
    for p in locks:
        if not p.IsLocked():
            p.SetLocked(True)
            if not created and "locks" not in changed:
                changed.append("locks")
    FBSystem().Scene.Evaluate()
    if replaced is not None:
        return ["Aim box %s replaced: the marker is now a mesh cube (%s, %g cm in front of the camera's rest position)"
                % (box.Name, "shown" if replaced else "hidden", dist)]
    if created:
        return ["Aim box %s created (hidden): %g cm in front of the camera's rest position" % (box.Name, dist)]
    if changed:
        return ["Aim box %s updated (%s)" % (box.Name, ", ".join(changed))]
    return ["Aim box %s unchanged" % box.Name]


# MARK: Switch

def set_first_person_view(cfg: dict, on: bool, character=None) -> List[str]:
    """ON: head shape built and at 100, configured models and the face board hidden (their Show remembered), the aim box
    ensured and shown. OFF: shape 0, every remembered Show restored, memory cleared, the aim box hidden. The viewer's camera
    is never touched (look_through_camera does that)."""
    _view(cfg)
    ns = face._ns(character)
    lines: List[str] = []
    holders = _holders(cfg, character, ns)
    holder, state = _read_state(holders)
    hh = _hide_head(cfg)
    model = face._find_mesh(hh["mesh"], ns) if hh else None
    if hh and model is None:
        lines.append("WARNING hide_head.mesh '%s' is not in the scene; the head stays" % hh["mesh"])
    if on:
        if model is not None:
            lines += ensure_hide_shape(cfg, character)
            p = model.PropertyList.Find(_shape_name(hh))
            if p is None:
                lines.append("WARNING %s has no property %s; the head stays" % (model.Name, _shape_name(hh)))
            else:
                if p.IsAnimated():
                    lines.append("WARNING %s.%s is animated; its keys decide, not the view" % (model.Name, p.Name))
                p.Data = ON_VALUE
        targets, missing = _targets(cfg, character, ns)
        for name in missing:
            lines.append("%s: not in the scene, nothing to hide" % name)
        if state is None:
            if not holders:
                raise BridgeError("Nothing in the scene can hold the view's state (no camera rig, no hide_head mesh)")
            holder, state = holders[0], {"shows": {}}
        shows = state.setdefault("shows", {})
        hidden = 0
        for m in targets:
            if m.LongName not in shows:
                shows[m.LongName] = bool(m.Show)
            if m.Show:
                m.Show = False
                hidden += 1
        _write_state(holder, state)
        lines += ensure_aim_box(cfg, character)
        box = _aim_box(character)
        if box is not None:
            box.Show = True
        lines.append("First-person view on: %d models hidden, %d remembered (on %s)" % (hidden, len(shows), holder.Name))
    else:
        box = _aim_box(character)
        if box is not None:
            box.Show = False
        if model is not None:
            p = model.PropertyList.Find(_shape_name(hh))
            if p is not None:
                p.Data = 0.0
        restored, gone = 0, []
        for long_name, show in sorted(((state or {}).get("shows") or {}).items()):
            m = _by_long_name(long_name)
            if m is None:
                gone.append(long_name)
                continue
            if bool(m.Show) != bool(show):
                m.Show = bool(show)
            restored += 1
        for h in holders:
            _write_state(h, None)
        if state is None:
            lines.append("First-person view off (it was not on: nothing remembered to restore)")
        else:
            lines.append("First-person view off: %d models restored" % restored)
        if gone:
            lines.append("WARNING no longer in the scene, not restored: %s" % ", ".join(gone))
    FBSystem().Scene.Evaluate()
    return lines


def look_through_camera(character=None) -> str:
    """Puts the camera rig's camera into the viewer's selected pane. One report line; no camera rig = a plain line."""
    rig = _rig(character)
    if rig is None or rig.get("camera") is None:
        return "No camera rig: the viewer keeps its camera"
    try:
        r = FBSystem().Renderer
        pane = max(0, int(r.GetSelectedPaneIndex()))
        r.SetCameraInPane(rig["camera"], pane)
        cur = r.GetCameraInPane(pane)
        if cur is not None and cur.LongName == rig["camera"].LongName:
            return "Viewer: %s in pane %d" % (cur.Name, pane)
        return "Viewer: could not switch to %s" % rig["camera"].Name
    except Exception as e:  # noqa: BLE001 - the view works without it
        return "Viewer: could not switch the camera (%s)" % e


def first_person_view_state(cfg: dict, character=None) -> str:
    """'on' / 'off' / 'not set up', each followed by ': why' when there is more to say. Never raises."""
    try:
        if view_config(cfg) is None:
            return "not set up: " + NO_VIEW
        ns = face._ns(character)
        _holder, state = _read_state(_holders(cfg, character, ns))
        hh = _hide_head(cfg)
        model = face._find_mesh(hh["mesh"], ns) if hh else None
        if hh and model is None:
            return "not set up: hide_head.mesh '%s' is not in the scene" % hh["mesh"]
        value = None
        if model is not None:
            p = model.PropertyList.Find(_shape_name(hh))
            value = float(p.Data) if p is not None else None
        if state is not None:
            n = len(state.get("shows") or {})
            if hh and value is not None and value < ON_VALUE - 1e-3:
                return "on: %d models hidden, but the head shape is at %.0f" % (n, value)
            return "on: %d models hidden%s" % (n, ", head hidden" if value is not None else "")
        if value is not None and value > 1e-3:
            return "on: the head shape is at %.0f, but no hidden models are remembered" % value
        if hh and value is None:
            return "off: the head shape is built when the view is first switched on"
        return "off"
    except Exception as e:  # noqa: BLE001
        return "not set up: could not check (%s)" % e
