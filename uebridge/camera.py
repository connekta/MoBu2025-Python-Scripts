"""First-person camera rig (no Qt): build / find / remove `camera_CTRL` + `Camera_1P`, and turn the control's motion into
the game's camera curves (and back). Maths in camera_math; the curve contract is in LumiFrog Tools/motionbuilder/README.md §6.

Rig: Controlify_CTRLs_parent > <top joint>_CTRL_parent (follows the top joint, locked Parent-Child constraint)
     > camera_OFFSET_PARENT (at the rest eye, world-aligned in the stance) > camera_OFFSET > camera_NULL > camera_CTRL
     > Camera_1P (hidden in the viewer, not pickable, translation / rotation locked: all animation goes on camera_CTRL);
     character extension "Camera" holds camera_CTRL. view.ensure_aim_box may add a mesh cube (AIM_TAG, with a tagged
     material) below camera_OFFSET_PARENT; find_rig reports it as "aim", remove_camera_rig deletes it and its material.
"""
import hashlib
from typing import Dict, List, Optional

from uebridge import BridgeError
from uebridge import camera_math as cm
from uebridge import scene as sc
from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

TOP = "Controlify_CTRLs_parent"
CHAIN = (("offset_parent", "camera_OFFSET_PARENT", 20.0), ("offset", "camera_OFFSET", 15.0), ("null", "camera_NULL", 10.0))
CTRL = "camera_CTRL"
CAMERA = "Camera_1P"
EXTENSION = "Camera"
CTRL_SIZE = 120.0
CTRL_COLOR = (1.0, 0.85, 0.0)
FAR_PLANE_CM = 100000.0
ZERO_EPS = 1e-6
# CRITICAL: a MotionBuilder camera looks along its local +X. Local rotation (0, -90, 0) under the control makes it look along
# the control's +Z (character forward) with +Y up (run-verified, probe p13).
CAMERA_LOCAL_ROT = (0.0, -90.0, 0.0)
AIM_TAG = "uebridge_aim_box"  # string property marking view.ensure_aim_box's cube (a child of camera_OFFSET_PARENT) + material


# MARK: Lookup

def _namespace(model) -> str:
    ln, n = model.LongName, model.Name
    return ln[:-len(n)] if ln.endswith(n) and ln != n else ""


def _find_model(long_name: str, cls=FBModel):
    for c in FBSystem().Scene.Components:
        if isinstance(c, cls) and c.LongName == long_name:
            return c
    return None


def _find_constraint(long_name: str):
    for c in FBSystem().Scene.Constraints:
        if c.LongName == long_name or c.Name == long_name:
            return c
    return None


def _find_extension(character, name: str = EXTENSION):
    if character is None:
        return None
    for e in character.CharacterExtensions:
        if e.Name == name or e.LongName == name:
            return e
    return None


def _character(character):
    if character is None or isinstance(character, str):
        return sc.find_character(character)
    return character


def _top_joint(character):
    if character is None:
        raise BridgeError("The scene has no character; the camera rig needs one")
    return sc.joints_of(character)[0]


def _names(root) -> dict:
    ns = _namespace(root)
    d = {"ns": ns, "top": ns + TOP, "follower": ns + root.Name + "_CTRL_parent",
         "constraint": ns + root.Name + "_CTRL_Parent_Child_Constraint", "ctrl": ns + CTRL, "camera": ns + CAMERA}
    for key, name, _ in CHAIN:
        d[key] = ns + name
    return d


def find_aim_box(offset_parent):
    """The child of camera_OFFSET_PARENT that carries AIM_TAG (view.ensure_aim_box makes it; its name is configurable)."""
    if offset_parent is None:
        return None
    for c in offset_parent.Children:
        if c.PropertyList.Find(AIM_TAG) is not None:
            return c
    return None


def aim_materials(box) -> list:
    """The materials on the aim box that carry AIM_TAG (view.ensure_aim_box gives it one for its colour)."""
    if box is None:
        return []
    return [m for m in box.Materials if m.PropertyList.Find(AIM_TAG) is not None]


def _parts(root, character=None) -> dict:
    n = _names(root)
    op = _find_model(n["offset_parent"])
    return {"root": root, "character": character, "ns": n["ns"], "top": _find_model(n["top"]),
            "follower": _find_model(n["follower"]), "constraint": _find_constraint(n["constraint"]),
            "offset_parent": op, "offset": _find_model(n["offset"]),
            "null": _find_model(n["null"]), "ctrl": _find_model(n["ctrl"]), "camera": _find_model(n["camera"], FBCamera),
            "aim": find_aim_box(op), "extension": _find_extension(character)}


def find_rig(character=None) -> Optional[dict]:
    """The rig's parts by role ({"ctrl": model, "camera": ..., "extension": ...}; missing parts are None), or None when the
    scene has no camera_CTRL. Names carry the namespace of the character's top joint."""
    ch = _character(character)
    parts = _parts(_top_joint(ch), ch)
    return parts if parts["ctrl"] is not None else None


# MARK: Rest frame

def root_rest_rotation(root) -> list:
    """3x3 rest global rotation of the top joint: its parent's global rotation (if any) x PreRotation (if RotationActive).
    The real rig's root has PreRotation (1.12, 0, 0) and Lcl rotation 0 in the stance."""
    r = cm.identity(3)
    if root.RotationActive:
        pre = root.PreRotation
        # FBX pre-rotation is always XYZ, whatever RotationOrder says.
        r = cm.euler_xyz_to_matrix(pre[0], pre[1], pre[2])
    if root.Parent is not None:
        m = FBMatrix()
        root.Parent.GetMatrix(m)
        r = cm.mat_mul(cm.rot3_of(cm.from_fb(sc.matrix_to_list(m))), r)
    return r


def root_zero_global(root) -> list:
    """fb list of the top joint's global matrix on its ZERO pose (Lcl translation / rotation 0, scale 1): the rest rotation
    at the parent's position (the origin without a parent). The rest frame the rig and a re-based 1P twin use."""
    t = [0.0, 0.0, 0.0]
    if root.Parent is not None:
        t = cm.trans_of(_global(root.Parent))
    return cm.to_fb(cm.make_transform(root_rest_rotation(root), t))


def _global(model) -> list:
    m = FBMatrix()
    model.GetMatrix(m)
    return cm.from_fb(sc.matrix_to_list(m))


def _set_global(model, mat) -> None:
    fm = FBMatrix()
    for i, v in enumerate(cm.to_fb(mat)):
        fm[i] = v
    model.SetMatrix(fm, FBModelTransformationType.kModelTransformation, True)


def _eye_target(root, cam_cfg) -> list:
    """Global 4x4 where camera_OFFSET_PARENT belongs now: F . T(rest eye)."""
    f = cm.character_frame(_global(root), root_rest_rotation(root))
    return cm.mat_mul(f, cm.make_transform(cm.identity(3), cm.rest_eye_mobu(cam_cfg)))


def _close(a, b, tol_t=1e-3, tol_r=1e-5) -> bool:
    return (max(abs(x - y) for x, y in zip(cm.trans_of(a), cm.trans_of(b))) <= tol_t and
            max(abs(a[r][c] - b[r][c]) for r in range(3) for c in range(3)) <= tol_r)


# MARK: Build

_SAFE_AREA = {"square": "kFBSafeAreaSquare", "round": "kFBSafeAreaRound"}


def _camera_settings(cam_cfg: dict) -> list:
    aspect = cam_cfg.get("aspect", [16, 9])
    out = [("ApertureMode", FBCameraApertureMode.kFBApertureHorizontal),
           ("FieldOfView", float(cam_cfg.get("fov_horizontal_deg", 90.0))),
           ("FrameSizeMode", FBCameraFrameSizeMode.kFBFrameSizeFixedRatio),
           ("ResolutionWidth", float(aspect[0]) / float(aspect[1])),
           ("ResolutionHeight", 1.0),
           ("NearPlaneDistance", float(cam_cfg.get("near_plane_cm", 1.0))),
           ("FarPlaneDistance", FAR_PLANE_CM),
           ("Pickable", False)]  # clicks in the viewer reach camera_CTRL, not the camera hanging on it
    # Missing keys leave the camera's own values alone (the animator may have set them by hand).
    if "show_center" in cam_cfg:
        out.append(("ViewOpticalCenter", bool(cam_cfg["show_center"])))
    if "safe_area" in cam_cfg:
        sa = cam_cfg["safe_area"]
        if sa is None:
            out.append(("ViewDisplaySafeArea", False))
        elif str(sa).lower() in _SAFE_AREA:
            out.append(("SafeAreaMode", getattr(FBCameraSafeAreaMode, _SAFE_AREA[str(sa).lower()])))
            out.append(("ViewDisplaySafeArea", True))
        else:
            raise BridgeError("camera.safe_area must be \"square\", \"round\" or null, not %r" % (sa,))
    return out


# CRITICAL: the rig hangs under Controlify_CTRLs_parent, whose "Visibility" is False (the animator's control setup); a model
# that inherits visibility is then invisible. The setup's own controls turn inheritance off; camera_CTRL must too (run).
VISIBLE_PROPS = (("Visibility Inheritance", False), ("Visibility", True))
# Camera_1P is hidden in the viewer (it blocked clicks on camera_CTRL); looking through it still works (SetCameraInPane).
# Run-verified: "Visibility" False makes IsVisible False under the visible control; Show alone does not. Inheritance off, so
# the control's visibility can never show it again.
HIDDEN_PROPS = (("Visibility Inheritance", False), ("Visibility", False))
CAMERA_LOCKED = ("Lcl Translation", "Lcl Rotation")  # SetLocked blocks script writes too (run): unlock to place it


def needs_visible(m, props=VISIBLE_PROPS) -> bool:
    """True when ensure_visible would change something (read only)."""
    for name, val in props:
        p = m.PropertyList.Find(name)
        if p is not None and bool(p.Data) != val:
            return True
    return False


def ensure_visible(m, props=VISIBLE_PROPS) -> bool:
    """Sets props (VISIBLE_PROPS or HIDDEN_PROPS) on m; True when something changed."""
    changed = False
    for name, val in props:
        p = m.PropertyList.Find(name)
        if p is not None and bool(p.Data) != val:
            p.Data = val
            changed = True
    return changed


def _same(a, b) -> bool:
    if isinstance(b, float):
        try:
            return abs(float(a) - b) <= 1e-6
        except (TypeError, ValueError):
            return False
    return str(a) == str(b)


def _new_model(cls, long_name: str, parent, size=None):
    m = cls(long_name.split(":")[-1])
    if ":" in long_name:
        m.LongName = long_name  # unverified: namespaces are not exercised by the tests
    if parent is not None:
        m.Parent = parent
    if size is not None:
        m.Size = size
    m.Show = True
    return m


def _zero_local(m) -> None:
    m.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelTranslation, False)
    m.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelRotation, False)


_PIVOT_PROPS = ("RotationPivot", "RotationOffset", "ScalingPivot", "ScalingOffset")


def camera_unlocked(cam) -> bool:
    """True when the camera's translation or rotation is not locked (read only)."""
    return any(not p.IsLocked() for p in (cam.PropertyList.Find(n) for n in CAMERA_LOCKED) if p is not None)


def _lock_camera(cam, locked: bool) -> None:
    for name in CAMERA_LOCKED:
        p = cam.PropertyList.Find(name)
        if p is not None and p.IsLocked() != locked:
            p.SetLocked(locked)


def _place_camera(cam) -> None:
    """Puts the camera on its control (local 0, CAMERA_LOCAL_ROT) and leaves translation / rotation locked."""
    # CRITICAL: a camera parented under a control that was not evaluated yet gets rotation / scaling pivots and sits
    # elsewhere with Lcl Translation 0 (run: 92 cm behind and below camera_CTRL in the rig file). Zero them first.
    for name in _PIVOT_PROPS:
        p = cam.PropertyList.Find(name)
        if p is not None:
            p.Data = FBVector3d(0, 0, 0)
    _lock_camera(cam, False)  # a locked channel ignores SetVector without an error (run)
    cam.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelTranslation, False)
    cam.SetVector(FBVector3d(*CAMERA_LOCAL_ROT), FBModelTransformationType.kModelRotation, False)
    _lock_camera(cam, True)


def _camera_misplaced(cam, ctrl, tol_cm: float = 1e-3) -> bool:
    """True when the camera is not at its control or not turned by CAMERA_LOCAL_ROT (after a real re-evaluation)."""
    frame = FBSystem().LocalTime.GetFrame()
    sc.preroll(frame)
    FBPlayerControl().Goto(sc.frame_time(frame))
    FBSystem().Scene.Evaluate()
    a, b = cm.trans_of(_global(cam)), cm.trans_of(_global(ctrl))
    if max(abs(x - y) for x, y in zip(a, b)) > tol_cm:
        return True
    return max(abs(x - y) for x, y in zip(list(cam.Rotation), CAMERA_LOCAL_ROT)) > 1e-3


def _camera_misplaced_now(cam, ctrl, tol_cm: float = 1e-3) -> bool:
    """_camera_misplaced without moving time (read only, for the dry run): globals of the last evaluation."""
    a, b = cm.trans_of(_global(cam)), cm.trans_of(_global(ctrl))
    if max(abs(x - y) for x, y in zip(a, b)) > tol_cm:
        return True
    return max(abs(x - y) for x, y in zip(list(cam.Rotation), CAMERA_LOCAL_ROT)) > 1e-3


def property_names(cam_cfg: dict) -> List[str]:
    return list(cam_cfg.get("gates", [])) + list(cam_cfg.get("extra", []))


def ensure_camera_rig(cam_cfg: dict, character=None, dry_run: bool = False) -> Dict[str, list]:
    """Idempotent get-or-create of the rig. Changes no existing object except rig parts whose values differ from cam_cfg.
    Returns {"created": [...], "updated": [...], "unchanged": [...]} (names; properties as "camera_CTRL.<prop>").
    dry_run: changes nothing in the scene and returns what a real call WOULD create / update (the UI's "needs an update")."""
    ch = _character(character)
    root = _top_joint(ch)
    n = _names(root)
    scene = FBSystem().Scene
    rep: Dict[str, list] = {"created": [], "updated": [], "unchanged": []}
    real = not dry_run
    scene.Evaluate()  # an evaluation is not a scene change; the dry run reads the same globals as the real call

    def note(kind, name):
        rep[kind].append(name)

    top = _find_model(n["top"])
    if top is None:
        if real:
            top = _new_model(FBModelNull, n["top"], None)
        note("created", n["top"])
    else:
        note("unchanged", n["top"])

    follower = _find_model(n["follower"])
    if follower is None:
        if real:
            follower = _new_model(FBModelNull, n["follower"], top, 10.0)
            _set_global(follower, _global(root))
            scene.Evaluate()
        note("created", n["follower"])
    else:
        note("unchanged", n["follower"])

    con = _find_constraint(n["constraint"])
    if con is None:
        if real:
            con = FBConstraintManager().TypeCreateConstraint("Parent/Child")
            if con is None:
                raise BridgeError("Could not create a Parent/Child constraint")
            con.Name = n["constraint"]
            con.ReferenceAdd(0, follower)
            con.ReferenceAdd(1, root)
            con.Snap()
            con.Active = True
            con.Lock = True
        note("created", n["constraint"])
    elif not (con.Active and con.Lock):
        if real:
            con.Active = True
            con.Lock = True
        note("updated", n["constraint"])
    else:
        note("unchanged", n["constraint"])
    if real:
        scene.Evaluate()

    parent = follower
    for i, (key, _, size) in enumerate(CHAIN):
        m = _find_model(n[key])
        if m is None:
            if real:
                m = _new_model(FBModelNull, n[key], parent, size)
                if i == 0:
                    _set_global(m, _eye_target(root, cam_cfg))
                else:
                    _zero_local(m)
            note("created", n[key])
        elif i == 0 and not _close(_global(m), _eye_target(root, cam_cfg)):
            if real:
                _set_global(m, _eye_target(root, cam_cfg))
            note("updated", n[key] + " (rest_cm)")
        else:
            note("unchanged", n[key])
        if real:
            scene.Evaluate()
        parent = m

    ctrl = _find_model(n["ctrl"])
    if ctrl is None:
        if real:
            ctrl = _new_model(FBModelMarker, n["ctrl"], parent, CTRL_SIZE)
            _zero_local(ctrl)
            ctrl.Look = FBMarkerLook.kFBMarkerLookCube
            ctrl.Color = FBColor(*CTRL_COLOR)
            ensure_visible(ctrl)
        note("created", n["ctrl"])
    elif (ensure_visible(ctrl) if real else needs_visible(ctrl)):
        note("updated", n["ctrl"] + " (visibility)")
    else:
        note("unchanged", n["ctrl"])

    for pname in property_names(cam_cfg):
        label = n["ctrl"] + "." + pname
        p = ctrl.PropertyList.Find(pname) if ctrl is not None else None
        if p is None:
            if real:
                p = ctrl.PropertyCreate(pname, FBPropertyType.kFBPT_double, "Number", True, True, None)
                if p is None:
                    raise BridgeError("Could not create property '%s' on %s" % (pname, n["ctrl"]))
                p.Data = 0.0
                p.SetAnimated(True)
            note("created", label)
        else:
            # CRITICAL: FileSave does not keep the animated flag of a user property without keys (run-observed), so an
            # unanimated one is normal after a reopen; keying it in MotionBuilder or apply_curves animates it again.
            note("unchanged", label)

    cam = _find_model(n["camera"], FBCamera)
    if cam is None:
        if real:
            cam = _new_model(FBCamera, n["camera"], ctrl)
            scene.Evaluate()
            _place_camera(cam)
            for attr, val in _camera_settings(cam_cfg):
                setattr(cam, attr, val)
            ensure_visible(cam, HIDDEN_PROPS)
        note("created", n["camera"])
    else:
        changed = [attr for attr, val in _camera_settings(cam_cfg) if not _same(getattr(cam, attr), val)]
        if needs_visible(cam, HIDDEN_PROPS):
            changed.append("hidden")
        if camera_unlocked(cam):
            changed.append("locked")
        if real:
            for attr, val in _camera_settings(cam_cfg):
                if attr in changed:
                    setattr(cam, attr, val)
            ensure_visible(cam, HIDDEN_PROPS)
            if _camera_misplaced(cam, ctrl):
                _place_camera(cam)
                changed.append("placement")
            _lock_camera(cam, True)
        elif ctrl is not None and _camera_misplaced_now(cam, ctrl):
            changed.append("placement")
        note("updated" if changed else "unchanged", n["camera"] + (" (%s)" % ", ".join(changed) if changed else ""))

    ext = _find_extension(ch)
    if ext is None:
        if real:
            ext = FBCharacterExtension(EXTENSION)
            ch.AddCharacterExtension(ext)
            ext.Label = EXTENSION
            ext.ConnectSrc(ctrl)
            ext.UpdateStancePose()
        note("created", "extension:" + EXTENSION)
    elif ctrl is None or not any(ext.GetSubObject(i).LongName == ctrl.LongName for i in range(ext.GetSubObjectCount())):
        if real:
            ext.ConnectSrc(ctrl)
            ext.UpdateStancePose()
        note("updated", "extension:" + EXTENSION)
    else:
        note("unchanged", "extension:" + EXTENSION)
    if not real:
        return rep
    scene.Evaluate()
    if _camera_misplaced(cam, ctrl):
        _place_camera(cam)
        if _camera_misplaced(cam, ctrl):
            raise BridgeError("%s does not sit on %s after the build" % (n["camera"], n["ctrl"]))
    return rep


def remove_camera_rig(character=None) -> List[str]:
    """Deletes what ensure_camera_rig creates. The follower + its constraint and Controlify_CTRLs_parent go only when nothing
    else hangs below them (they may be shared with the owner's own controls)."""
    ch = _character(character)
    root = _top_joint(ch)
    p = _parts(root, ch)
    removed: List[str] = []
    ext = p["extension"]
    if ext is not None:
        subs = [ext.GetSubObject(i) for i in range(ext.GetSubObjectCount())]
        try:
            ch.RemoveCharacterExtension(ext)
        except Exception:
            pass
        for s in subs:
            if isinstance(s, FBObjectPose):
                s.FBDelete()
        ext.FBDelete()
        removed.append("extension:" + EXTENSION)
    for mat in aim_materials(p["aim"]):
        removed.append("material:" + mat.Name)
        mat.FBDelete()  # a material outlives the model it was on (run)
    for key in ("aim", "camera", "ctrl", "null", "offset", "offset_parent"):
        m = p[key]
        if m is not None:
            removed.append(m.LongName)
            m.FBDelete()
    fol = p["follower"]
    if fol is not None and len(fol.Children) == 0:
        if p["constraint"] is not None:
            p["constraint"].Active = False
            removed.append(p["constraint"].LongName)
            p["constraint"].FBDelete()
        removed.append(fol.LongName)
        fol.FBDelete()
    top = _find_model(_names(root)["top"])
    if top is not None and len(top.Children) == 0:
        removed.append(top.LongName)
        top.FBDelete()
    FBSystem().Scene.Evaluate()
    return removed


# MARK: Curves

def _ctrl_for(root):
    return _find_model(_names(root)["ctrl"])


def _snap(v: float) -> float:
    return 0.0 if abs(v) <= ZERO_EPS else float(v)


def curves_for_export(take_name: str, joints: list, start: int, stop: int, family: str, cam_cfg: dict) -> Optional[dict]:
    """{"<family>_x".."_roll", gate/extra names: [one float per frame start..stop]} or None when there is no camera_CTRL.
    Called by the batch layer; joints[0] is the top joint the curves are written on."""
    root = joints[0]
    ctrl = _ctrl_for(root)
    if ctrl is None:
        return None
    rest = root_rest_rotation(root)
    names = property_names(cam_cfg)
    sysm = FBSystem()
    pc = FBPlayerControl()
    root_g, ctrl_g = [], []
    props = {nm: [] for nm in names}
    with sc.SceneGuard():
        take = sc.find_take(take_name)
        if take is None:
            raise BridgeError("No take named '%s'" % take_name)
        sysm.CurrentTake = take
        found = {nm: ctrl.PropertyList.Find(nm) for nm in names}
        m = FBMatrix()
        sc.preroll(start)
        # CRITICAL: a property that became animated in this session (FileSave drops the flag of a key-less property, so
        # every gate of a reopened scene) returns its OLD value on the first read; read once, evaluate elsewhere, then sample.
        for p in found.values():
            if p is not None:
                float(p.Data)
        sc.preroll(start)
        for f in range(int(start), int(stop) + 1):
            pc.Goto(sc.frame_time(f))
            sysm.Scene.Evaluate()
            root.GetMatrix(m)
            root_g.append(sc.matrix_to_list(m))
            ctrl.GetMatrix(m)
            ctrl_g.append(sc.matrix_to_list(m))
            for nm, p in found.items():
                props[nm].append(float(p.Data) if p is not None else 0.0)
    out = cm.to_curves(root_g, ctrl_g, rest, cam_cfg, family)
    out.update(props)
    return {k: [_snap(v) for v in vals] for k, vals in out.items()}


def _key_curve(fc, start: int, values) -> None:
    fc.EditClear()  # this take only
    for i, v in enumerate(values):
        k = fc.KeyAdd(sc.frame_time(start + i), float(v))
        try:
            fc.Keys[k].Interpolation = FBInterpolation.kFBInterpolationLinear
        except Exception:
            pass


def _key_vector(prop, start: int, columns) -> None:
    if not prop.IsAnimated():
        prop.SetAnimated(True)
    node = prop.GetAnimationNode()
    for i, col in enumerate(columns):
        _key_curve(node.Nodes[i].FCurve, start, col)


def apply_curves(take_name: str, curves: dict, family: str, cam_cfg: dict, start: int, character=None,
                 rotation_only: bool = False) -> int:
    """Inverse of curves_for_export: replaces camera_CTRL's local translation / rotation keys (and the gate properties that
    are in `curves`) in that take with one key per frame from `start`. Returns the frame count. rotation_only: the
    translation keys are left as they are (the local rotation does not depend on the position: the rig's parents only
    follow the root)."""
    ch = _character(character)
    root = _top_joint(ch)
    ctrl = _ctrl_for(root)
    if ctrl is None:
        raise BridgeError("The scene has no %s; build the camera rig first" % CTRL)
    poses = cm.from_curves(curves, family, cam_cfg)
    n = len(poses)
    if n == 0:
        return 0
    rest = root_rest_rotation(root)
    parent = ctrl.Parent
    sysm = FBSystem()
    with sc.SceneGuard():
        take = sc.find_take(take_name)
        if take is None:
            raise BridgeError("No take named '%s'" % take_name)
        sysm.CurrentTake = take
        # CRITICAL: keys go to the CURRENT layer; a copied multi-layer take may have an upper one current.
        layer = take.GetCurrentLayer()
        if layer != 0:
            take.SetCurrentLayer(0)
        frames = list(range(int(start), int(start) + n))
        g = sc.sample_globals([root, parent], frames)
        tcols: List[List[float]] = [[], [], []]
        rcols: List[List[float]] = [[], [], []]
        prev = None
        for i, pose in enumerate(poses):
            f = cm.character_frame(cm.from_fb(g[root.LongName][i]), rest)
            local = cm.mat_mul(cm.rigid_inverse(cm.from_fb(g[parent.LongName][i])), cm.mat_mul(f, pose["matrix"]))
            t = cm.trans_of(local)
            e = cm.matrix_to_euler_xyz(cm.rot3_of(local), prev)
            prev = e
            for k in range(3):
                tcols[k].append(t[k])
                rcols[k].append(e[k])
        if not rotation_only:
            _key_vector(ctrl.Translation, frames[0], tcols)
        _key_vector(ctrl.Rotation, frames[0], rcols)
        for nm in property_names(cam_cfg):
            if nm in curves:
                p = ctrl.PropertyList.Find(nm)
                if p is None:
                    raise BridgeError("%s has no property '%s'; run ensure_camera_rig" % (CTRL, nm))
                if not p.IsAnimated():
                    p.SetAnimated(True)
                _key_curve(p.GetAnimationNode().FCurve, frames[0], curves[nm])
        if layer != 0:
            take.SetCurrentLayer(layer)
    return n


# MARK: Follow the head

def _follow_cfg(cam_cfg: dict) -> dict:
    f = (cam_cfg or {}).get("follow")
    if not isinstance(f, dict):
        raise BridgeError("The project config has no camera.follow (position_joints, rotation_joint, amount, ...)")
    return f


def rebase_config(cam_cfg: dict) -> Optional[dict]:
    """{"pin_joint", "pin_rest_game"} when camera.follow asks for re-based 1P twins ("rebase": true with pin_joint and
    pin_rest_cm {forward, right, up}), else None (twins are plain copies)."""
    f = (cam_cfg or {}).get("follow")
    if not isinstance(f, dict) or not f.get("rebase"):
        return None
    pin, rest = f.get("pin_joint"), f.get("pin_rest_cm")
    if not pin or not isinstance(rest, dict):
        return None
    try:
        game = [float(rest["forward"]), float(rest["right"]), float(rest["up"])]
    except (KeyError, TypeError, ValueError):
        raise BridgeError("camera.follow.pin_rest_cm needs numbers forward / right / up, not %r" % (rest,))
    return {"pin_joint": str(pin), "pin_rest_game": game}


def head_follow_curves(take_name: str, family: str, cam_cfg: dict, start=None, stop=None, amount=None,
                       rotation_amount=None, smooth_frames=None, character=None) -> dict:
    """The six "<family>_*" curves of camera_math.follow_curves for `take_name` (its span unless start / stop are given).
    Joints are found by name from cam_cfg["follow"]; None arguments fall back to its amount / rotation_amount /
    smooth_frames. Read only: the scene is left as it was."""
    fol = _follow_cfg(cam_cfg)
    ch = _character(character)
    joints = sc.joints_of(ch)
    by_name = {j.Name: j for j in joints}
    want = list(fol.get("position_joints") or []) + [fol.get("rotation_joint") or ""]
    missing = [n for n in want if n not in by_name]
    if missing or not fol.get("position_joints"):
        raise BridgeError("camera.follow names joints the scene does not have: %s"
                          % (", ".join(repr(n) for n in missing) or "no position_joints"))
    root, head = joints[0], by_name[fol["rotation_joint"]]
    eyes = [by_name[n] for n in fol["position_joints"]]
    amount = float(fol.get("amount", 1.0) if amount is None else amount)
    rotation_amount = float(fol.get("rotation_amount", 1.0) if rotation_amount is None else rotation_amount)
    smooth_frames = int(fol.get("smooth_frames", 0) if smooth_frames is None else smooth_frames)
    with sc.SceneGuard():
        take = sc.find_take(take_name)
        if take is None:
            raise BridgeError("No take named '%s'" % take_name)
        FBSystem().CurrentTake = take
        s, e = sc.take_span(take)
        s = s if start is None else int(start)
        e = e if stop is None else int(stop)
        g = sc.sample_globals([root, head] + eyes, list(range(s, e + 1)))
    axes = fol.get("position_axes")
    try:
        return cm.follow_curves(g[root.LongName], [g[j.LongName] for j in eyes], g[head.LongName],
                                root_rest_rotation(root), family, amount, rotation_amount, smooth_frames,
                                None if axes is None else list(axes), bool(fol.get("roll", True)))
    except ValueError as e:
        raise BridgeError("camera.follow: %s" % e)


def blend_back_frames_of(fol: dict, blend_back_frames=None) -> int:
    """The blend back in frames: the argument, else camera.follow.blend_back_frames, else the default; never below 0."""
    v = fol.get("blend_back_frames", cm.DEFAULT_BLEND_BACK_FRAMES) if blend_back_frames is None else blend_back_frames
    return max(0, int(round(float(v))))


END_OFF_CM, END_OFF_DEG = 0.01, 0.01  # a camera that ends further off its zero pose without blend back gets a WARNING


def end_off_warning(curves: dict, family: str, channels=cm.CHANNELS) -> str:
    """"; WARNING: ..." when the last frame of these channels is off zero (position > END_OFF_CM, rotation > END_OFF_DEG)."""
    last = {c: abs(curves["%s_%s" % (family, c)][-1]) for c in channels if curves.get("%s_%s" % (family, c))}
    pos = [v for c, v in last.items() if c not in cm.ROTATION_CHANNELS]
    rot = [v for c, v in last.items() if c in cm.ROTATION_CHANNELS]
    off = []
    if pos and max(pos) > END_OFF_CM:
        off.append("%.2f cm" % max(pos))
    if rot and max(rot) > END_OFF_DEG:
        off.append("%.2f deg" % max(rot))
    return ("; WARNING: the camera ends %s off its zero pose (no blend back)" % " / ".join(off)) if off else ""


def bake_head_follow(take_name: str, family: str, cam_cfg: dict, character=None, start=None, stop=None, amount=None,
                     rotation_amount=None, smooth_frames=None, blend_back_frames=None) -> str:
    """head_follow_curves keyed onto camera_CTRL in that take (apply_curves: translation / rotation only, no gates), eased
    back to the zero pose over the last blend_back_frames frames (camera_math.blend_back_curves; None = the config's).
    Returns a one-line message. With re-basing on (rebase_config) only the ROTATION is re-baked: the position was set when
    the twin was made and the body is pinned to it."""
    fol = _follow_cfg(cam_cfg)
    rotation_only = rebase_config(cam_cfg) is not None
    amount = float(fol.get("amount", 1.0) if amount is None else amount)
    rotation_amount = float(fol.get("rotation_amount", 1.0) if rotation_amount is None else rotation_amount)
    smooth_frames = int(fol.get("smooth_frames", 0) if smooth_frames is None else smooth_frames)
    blend = blend_back_frames_of(fol, blend_back_frames)
    take = sc.find_take(take_name)
    if take is None:
        raise BridgeError("No take named '%s'" % take_name)
    s = sc.take_span(take)[0] if start is None else int(start)
    curves = head_follow_curves(take_name, family, cam_cfg, s, stop, amount, rotation_amount, smooth_frames, character)
    channels = cm.ROTATION_CHANNELS if rotation_only else cm.CHANNELS
    curves = cm.blend_back_curves(curves, family, blend, channels)
    n = apply_curves(take_name, curves, family, cam_cfg, s, character, rotation_only=rotation_only)
    sm = ("smoothed over %d frames" % smooth_frames) if smooth_frames > 1 else "not smoothed"
    axes = fol.get("position_axes")
    off = [a for a in ("x", "y", "z") if axes is not None and a not in [str(v).lower() for v in axes]]
    if not fol.get("roll", True):
        off.append("roll")
    if rotation_only:
        off = [a for a in off if a == "roll"]
    zeroed = (", %s kept at 0" % " / ".join(off)) if off else ""
    warn = end_off_warning(curves, family, channels) if blend == 0 else ""
    if rotation_only:
        return ("camera follows the head: rotation %g %%, %s%s, blend back %d frames, %d frames; position left as baked "
                "with the twin (re-basing is on: the body is pinned to the camera)%s" % (
                    round(rotation_amount * 100.0, 1), sm, zeroed, blend, n, warn))
    return "camera follows the head: position %g %%, rotation %g %%, %s%s, blend back %d frames, %d frames%s" % (
        round(amount * 100.0, 1), round(rotation_amount * 100.0, 1), sm, zeroed, blend, n, warn)


# MARK: Census (for the rig tool and tests)

def census(character=None) -> dict:
    """What the rig build must not change: joints, constraints (+state), character extensions and members, takes, models by
    LongName -> class, character state, and a hash per animated curve (scene.snapshot)."""
    ch = _character(character)
    scene = FBSystem().Scene
    snap = sc.snapshot()
    models = {c.LongName: type(c).__name__ for c in scene.Components if isinstance(c, FBModel)}
    return {
        "joints": sorted(k for k, v in models.items() if v in ("FBModelSkeleton", "FBModelRoot")),
        "constraints": {c.LongName: [bool(c.Active), bool(c.Lock), c.Description] for c in scene.Constraints},
        "extensions": {e.Name: sorted(e.GetSubObject(i).LongName for i in range(e.GetSubObjectCount()))
                       for e in (ch.CharacterExtensions if ch is not None else [])},
        "takes": snap["takes"],
        "chars": snap["chars"],
        "models": models,
        "curves": snap["curves"],
    }


def census_counts(c: dict) -> dict:
    by_class: Dict[str, int] = {}
    for v in c["models"].values():
        by_class[v] = by_class.get(v, 0) + 1
    keys = hashlib.md5(";".join("%s=%s" % kv for kv in sorted(c["curves"].items())).encode()).hexdigest()
    return {"joints": len(c["joints"]), "constraints": len(c["constraints"]),
            "extensions": {k: len(v) for k, v in c["extensions"].items()},
            "takes": [list(t) for t in c["takes"]], "models_by_class": dict(sorted(by_class.items())),
            "curves": len(c["curves"]), "curves_hash": keys}


_EMPTY_CURVE = hashlib.md5(b"").hexdigest()


def unexpected_changes(before: dict, after: dict, rig_names: List[str]) -> List[str]:
    """Differences between two census() results that the rig build does not explain. rig_names: LongNames of rig models
    and of its constraint (from find_rig after the build)."""
    out: List[str] = []
    allowed = set(rig_names)
    if before["joints"] != after["joints"]:
        out.append("joints changed: -%s +%s" % (sorted(set(before["joints"]) - set(after["joints"]))[:10],
                                                sorted(set(after["joints"]) - set(before["joints"]))[:10]))
    for key in ("takes", "chars"):
        if before[key] != after[key]:
            out.append("%s changed: %s -> %s" % (key, before[key], after[key]))
    for name, state in before["constraints"].items():
        if after["constraints"].get(name) != state:
            out.append("constraint %s: %s -> %s" % (name, state, after["constraints"].get(name)))
    for name in set(after["constraints"]) - set(before["constraints"]):
        if name not in allowed:
            out.append("unexpected new constraint %s" % name)
    for name, members in before["extensions"].items():
        if after["extensions"].get(name) != members and name != EXTENSION:
            out.append("extension %s members: %s -> %s" % (name, members, after["extensions"].get(name)))
    for name in set(after["extensions"]) - set(before["extensions"]):
        if name != EXTENSION:
            out.append("unexpected new extension %s" % name)
    for name, cls in before["models"].items():
        if after["models"].get(name) != cls and not (name in allowed and name in after["models"]):
            out.append("model %s: %s -> %s" % (name, cls, after["models"].get(name)))
    for name in set(after["models"]) - set(before["models"]):
        if name not in allowed:
            out.append("unexpected new model %s (%s)" % (name, after["models"][name]))
    changed = [k for k, h in before["curves"].items() if after["curves"].get(k) != h]
    if changed:
        out.append("%d existing curves changed, first %s" % (len(changed), changed[:5]))
    ctrl_names = {n for n in allowed}
    for k in set(after["curves"]) - set(before["curves"]):
        model = k.split("|")[2]
        if model not in ctrl_names or after["curves"][k] != _EMPTY_CURVE:
            out.append("unexpected new curve %s (keys hash %s)" % (k, after["curves"][k]))
    return out


def rig_long_names(character=None) -> List[str]:
    p = find_rig(character)
    if p is None:
        return []
    return [p[k].LongName for k in ("top", "follower", "constraint", "offset_parent", "offset", "null", "ctrl", "camera",
                                    "aim") if p[k] is not None]
