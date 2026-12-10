"""First-person camera tests: maths (scene "new"), rig build on F1 and on the real rig copy, curves, export, the rig tool."""
import contextlib
import io
import json
import math
import os

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import camera  # noqa: E402
from uebridge import camera_math as cm  # noqa: E402
from uebridge import scene as sc  # noqa: E402
from uebridge.export import ExportJob, export_take  # noqa: E402
from fbx_read import read_fbx  # noqa: E402

# Same values as LumiFrog Tools/motionbuilder/uebridge_project.json "camera" (kept here so the tests are self-contained).
CFG = {"rest_cm": {"forward": 9.674, "right": 0.0, "up": 163.28}, "fov_horizontal_deg": 90.0, "aspect": [16, 9],
       "near_plane_cm": 1.0, "families": {"action": "act", "bob": "bob"},
       "channels": ["x", "y", "z", "pitch", "yaw", "roll"],
       "gates": ["cam_proc_off", "cam_bob_off", "cam_sway_off", "cam_dip_off"], "extra": ["fov_kick"]}
FAM = "act"
EYE = cm.rest_eye_mobu(CFG)  # (0, 163.28, 9.674) in MotionBuilder axes
TOL = 1e-6
TOL_SCENE = 1e-3


# MARK: Helpers (independent of camera_math where it matters)

def _r(axis: str, deg: float):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return {"x": [[1, 0, 0], [0, c, -s], [0, s, c]], "y": [[c, 0, s], [0, 1, 0], [-s, 0, c]],
            "z": [[c, -s, 0], [s, c, 0], [0, 0, 1]]}[axis]


def _mm(a, b):
    return [[sum(a[r][i] * b[i][c] for i in range(len(b))) for c in range(len(b[0]))] for r in range(len(a))]


def _tf(rot, t):
    return [[rot[0][0], rot[0][1], rot[0][2], t[0]], [rot[1][0], rot[1][1], rot[1][2], t[1]],
            [rot[2][0], rot[2][1], rot[2][2], t[2]], [0, 0, 0, 1]]


def _fb(m):
    return [float(m[r][c]) for c in range(4) for r in range(4)]


def _ue_formula(pitch, yaw, roll):
    """Unreal FRotationMatrix rows, written again from RotationTranslationMatrix.h (independent copy)."""
    P, Y, R = (math.radians(v) for v in (pitch, yaw, roll))
    SP, CP, SY, CY, SR, CR = math.sin(P), math.cos(P), math.sin(Y), math.cos(Y), math.sin(R), math.cos(R)
    return [[CP * CY, CP * SY, SP], [SR * SP * CY - CR * SY, SR * SP * SY + CR * CY, -SR * CP],
            [-(CR * SP * CY + SR * SY), CY * SR - CR * SP * SY, CR * CP]]


def _one(rot, t=(0, 0, 0), root=None, rest=None):
    """Curves (frame 0 values) for a camera at rest eye + t with rotation rot, root at identity unless given."""
    root = root or _tf([[1, 0, 0], [0, 1, 0], [0, 0, 1]], (0, 0, 0))
    cam = _tf(rot, [EYE[i] + t[i] for i in range(3)])
    c = cm.to_curves([_fb(root)], [_fb(cam)], rest, CFG, FAM)
    return {k[len(FAM) + 1:]: v[0] for k, v in c.items()}


def _expect(got: dict, want: dict, tol=TOL, label=""):
    for ch in cm.CHANNELS:
        w = want.get(ch, 0.0)
        assert abs(got[ch] - w) <= tol, "%s %s = %.9f, want %.6f (all: %s)" % (label, ch, got[ch], w,
                                                                             {k: round(v, 6) for k, v in got.items()})


def _span(take):
    return sc.take_span(sc.find_take(take))


def _global(model):
    m = FBMatrix()
    model.GetMatrix(m)
    return sc.matrix_to_list(m)


def _find(name, cls=FBModel):
    for c in FBSystem().Scene.Components:
        if isinstance(c, cls) and c.LongName == name:
            return c
    return None


def _key(prop, frame, values):
    if not prop.IsAnimated():
        prop.SetAnimated(True)
    node = prop.GetAnimationNode()
    if len(node.Nodes):
        for i, v in enumerate(values):
            node.Nodes[i].FCurve.KeyAdd(sc.frame_time(frame), float(v))
    else:
        node.FCurve.KeyAdd(sc.frame_time(frame), float(values[0]))


def _only_additions(a: dict, b: dict) -> list:
    """Snapshot b differs from a only by added constraints / curves."""
    bad = []
    for k in ("takes", "current", "time", "chars", "selected", "file", "user_props"):
        if a.get(k) != b.get(k):
            bad.append("%s: %s -> %s" % (k, a.get(k), b.get(k)))
    ca, cb = dict(a["constraints"]), dict(b["constraints"])
    for n, act in ca.items():
        if cb.get(n) != act:
            bad.append("constraint %s: %s -> %s" % (n, act, cb.get(n)))
    changed = [k for k, h in a["curves"].items() if b["curves"].get(k) != h]
    if changed:
        bad.append("%d curves changed: %s" % (len(changed), changed[:5]))
    return bad


# MARK: Maths (scene "new")

def m_fbmatrix_layout(ctx):
    """FBMatrix layout and MotionBuilder's XYZ euler order, measured on a live model."""
    n = FBModelNull("layout_probe")
    n.SetVector(FBVector3d(1, 2, 3), FBModelTransformationType.kModelTranslation, False)
    n.SetVector(FBVector3d(0, 0, 90), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    fb = _global(n)
    assert max(abs(fb[12 + i] - v) for i, v in enumerate((1, 2, 3))) < 1e-9, "translation not at 12..14: %s" % fb
    # Rz(+90) maps local X to world +Y: fb[0:3] must be (0, 1, 0) if the first 4 floats are the X axis.
    assert max(abs(a - b) for a, b in zip(fb[0:3], (0, 1, 0))) < 1e-9, "fb[0:3] = %s, want local X axis (0,1,0)" % fb[0:3]
    assert max(abs(a - b) for a, b in zip(fb[4:7], (-1, 0, 0))) < 1e-9, "fb[4:7] = %s, want local Y axis (-1,0,0)" % fb[4:7]
    n.SetVector(FBVector3d(10, 20, 30), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    got = cm.rot3_of(cm.from_fb(_global(n)))
    want = cm.euler_xyz_to_matrix(10, 20, 30)
    err = max(abs(got[r][c] - want[r][c]) for r in range(3) for c in range(3))
    assert err < 1e-9, "XYZ euler order mismatch %.2e" % err
    e = cm.matrix_to_euler_xyz(got)
    assert max(abs(a - b) for a, b in zip(e, (10, 20, 30))) < 1e-9, "euler back %s" % e
    n.FBDelete()
    return "fb[0:3]=X axis, fb[4:7]=Y, fb[8:11]=Z, fb[12:15]=T (column-vector M[r][c] = fb[4c+r]); R = Rz.Ry.Rx"


def m_signs(ctx):
    # Looking up: forward (+Z) tilts toward +Y, i.e. minus a rotation about X.
    r = _r("x", -5)
    assert r[1][2] > 0, "Rx(-5) must lift the forward axis"
    _expect(_one(r), {"pitch": 5.0}, label="look up")
    # Turning to the character's right (-X): forward tilts toward -X, i.e. minus a rotation about Y.
    r = _r("y", -5)
    assert r[0][2] < 0, "Ry(-5) must turn forward toward -X (the character's right)"
    _expect(_one(r), {"yaw": 5.0}, label="turn right")
    # Top of the view to the right: up (+Y) tilts toward -X, i.e. plus a rotation about Z.
    r = _r("z", 5)
    assert r[0][1] < 0, "Rz(+5) must tilt up toward -X"
    _expect(_one(r), {"roll": 5.0}, label="roll clockwise")
    return "look up -> pitch +5, turn right -> yaw +5, top to the right -> roll +5"


def m_translation(ctx):
    ident = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    # 10 cm up (+Y), 5 cm forward (+Z), 3 cm to the character's right (-X)
    _expect(_one(ident, (-3, 10, 5)), {"x": 5.0, "y": 3.0, "z": 10.0}, label="translation")
    _expect(_one(ident), {}, label="rest")
    return "up 10 / fwd 5 / right 3 -> z 10, x 5, y 3; rest -> zeros"


def m_composition(ctx):
    # Yaw 30 to the right, then pitch 20 up in the turned frame (local): R = Ry(-30) . Rx(-20).
    r = _mm(_r("y", -30), _r("x", -20))
    got = _one(r)
    _expect(got, {"pitch": 20.0, "yaw": 30.0}, label="yaw then pitch")
    # The same pose through the engine formula, compared as matrices in game axes (rows = axes).
    P = [[0, 0, 1], [-1, 0, 0], [0, 1, 0]]
    PT = [list(x) for x in zip(*P)]
    rg_rows = [list(x) for x in zip(*_mm(P, _mm(r, PT)))]
    ue = _ue_formula(20, 30, 0)
    err = max(abs(rg_rows[i][j] - ue[i][j]) for i in range(3) for j in range(3))
    assert err < 1e-12, "engine-formula matrix differs by %.2e" % err
    # A general pose built from the engine formula comes back as the same rotator.
    for p, y, rl in ((-25.0, 40.0, 15.0), (60.0, -120.0, -30.0), (5.0, 170.0, 100.0)):
        rows = _ue_formula(p, y, rl)
        rm = _mm(PT, _mm([list(x) for x in zip(*rows)], P))
        _expect(_one(rm), {"pitch": p, "yaw": y, "roll": rl}, tol=1e-9, label="rotator %s" % ((p, y, rl),))
    return "Ry(-30).Rx(-20) -> (pitch 20, yaw 30, roll 0); 3 general rotators round-trip"


def m_character_frame(ctx):
    k = _tf([[1, 0, 0], [0, 1, 0], [0, 0, 1]], EYE)  # control rigidly attached at the rest eye
    roots, cams = [], []
    for i, (yaw, t) in enumerate(((0, (0, 0, 0)), (90, (50, 3, -20)), (-135, (-10, 0, 80)))):
        g = _tf(_r("y", yaw), t)
        roots.append(_fb(g))
        cams.append(_fb(_mm(g, k)))
    c = cm.to_curves(roots, cams, None, CFG, FAM)
    worst = max(abs(v) for vals in c.values() for v in vals)
    assert worst < 1e-9, "rigid attachment, no tilt: worst %.2e %s" % (worst, c)
    # With the real rig's 1.12 degree rest tilt: root global = motion . RestRotation, camera = F . K.
    rest = _r("x", 1.1200605689273457)
    rt = [list(x) for x in zip(*rest)]
    roots, cams = [], []
    for yaw, t in ((0, (0, 0, 0)), (90, (50, 3, -20)), (33, (5, 0, 7))):
        g = _mm(_tf(_r("y", yaw), t), _tf(rest, (0, 0, 0)))
        f = _mm(g, _tf(rt, (0, 0, 0)))
        roots.append(_fb(g))
        cams.append(_fb(_mm(f, k)))
    c = cm.to_curves(roots, cams, rest, CFG, FAM)
    worst2 = max(abs(v) for vals in c.values() for v in vals)
    assert worst2 < 1e-9, "rigid attachment with rest tilt: worst %.2e" % worst2
    # Without removing the tilt, the same input would read as a pitch: proves the tilt is really handled.
    c_bad = cm.to_curves(roots, cams, None, CFG, FAM)
    assert abs(c_bad[FAM + "_pitch"][0]) > 1.0, "tilt not visible without rest rotation: %s" % c_bad[FAM + "_pitch"][0]
    return "root yawed/moved, camera attached -> zeros (worst %.1e; with tilt %.1e)" % (worst, worst2)


def m_unwrap(ctx):
    roots, cams = [], []
    for i in range(73):  # 720 degrees in 10 degree steps, turning right
        roots.append(_fb(_tf(_r("y", 0), (0, 0, 0))))
        cams.append(_fb(_tf(_r("y", -10.0 * i), EYE)))
    c = cm.to_curves(roots, cams, None, CFG, FAM)
    yaw = c[FAM + "_yaw"]
    steps = [b - a for a, b in zip(yaw, yaw[1:])]
    assert max(abs(s - 10.0) for s in steps) < 1e-9, "yaw not a ramp: %s" % yaw[:40]
    assert abs(yaw[-1] - 720.0) < 1e-9, "end %s" % yaw[-1]
    rolls = []
    for i in range(37):
        rolls.append(_fb(_tf(_r("z", 10.0 * i), EYE)))
    c2 = cm.to_curves(roots[:37], rolls, None, CFG, FAM)
    roll = c2[FAM + "_roll"]
    assert max(abs((b - a) - 10.0) for a, b in zip(roll, roll[1:])) < 1e-9 and abs(roll[-1] - 360.0) < 1e-9, \
        "roll not a ramp: %s" % roll
    return "yaw 0..720 and roll 0..360 continuous"


def _made_up(n, with_gates=False):
    c = {FAM + "_x": [2.0 * math.sin(i * 0.2) for i in range(n)],
         FAM + "_y": [1.5 * math.cos(i * 0.15) - 1.5 for i in range(n)],
         FAM + "_z": [-3.0 * math.sin(i * 0.1) for i in range(n)],
         FAM + "_pitch": [25.0 * math.sin(i * 0.12) for i in range(n)],
         FAM + "_yaw": [i * 4.0 for i in range(n)],
         FAM + "_roll": [8.0 * math.sin(i * 0.3) for i in range(n)]}
    if with_gates:
        c["cam_proc_off"] = [1.0 if i > n // 2 else 0.0 for i in range(n)]
        c["fov_kick"] = [0.1 * i for i in range(n)]
    return c


def m_round_trip(ctx):
    n = 60
    curves = _made_up(n)
    rest = _r("x", 1.12)
    poses = cm.from_curves(curves, FAM, CFG)
    roots, cams = [], []
    for i, p in enumerate(poses):
        g = _mm(_tf(_r("y", 3.0 * i), (i * 2.0, 0.5 * i, -i)), _tf(rest, (0, 0, 0)))
        f = cm.character_frame(g, rest)
        roots.append(_fb(g))
        cams.append(_fb(_mm(f, p["matrix"])))
    back = cm.to_curves(roots, cams, rest, CFG, FAM)
    worst = max(abs(a - b) for k in curves for a, b in zip(curves[k], back[k]))
    assert worst < 1e-6, "round trip worst %.2e" % worst
    # euler of from_curves really is the matrix
    e = poses[17]["euler_xyz"]
    m = cm.euler_xyz_to_matrix(*e)
    err = max(abs(m[r][c] - poses[17]["R"][r][c]) for r in range(3) for c in range(3))
    assert err < 1e-9, "euler_xyz does not match R (%.2e)" % err
    return "60 frames, moving tilted root, worst %.1e" % worst


# MARK: Rig on F1 / the real rig

def _parts_ok(p):
    missing = [k for k in ("top", "follower", "constraint", "offset_parent", "offset", "null", "ctrl", "camera", "extension")
               if p.get(k) is None]
    assert not missing, "rig parts missing: %s" % missing


def _check_placement(p, tol=TOL_SCENE):
    fb = _global(p["ctrl"])
    pos = fb[12:15]
    root = p["root"]
    f = cm.character_frame(cm.from_fb(_global(root)), camera.root_rest_rotation(root))
    want = cm.mat_vec(f, list(EYE) + [1.0])[:3]
    err = max(abs(a - b) for a, b in zip(pos, want))
    assert err <= tol, "camera_CTRL at %s, want %s (err %.5f)" % (pos, want, err)
    r = cm.rot3_of(cm.from_fb(fb, orthonormal=False))
    rerr = max(abs(r[i][j] - (1.0 if i == j else 0.0)) for i in range(3) for j in range(3))
    assert rerr <= 1e-6, "camera_CTRL global rotation not zero (err %.2e): %s" % (rerr, r)
    return pos, rerr


def r_build(ctx):
    before = sc.snapshot()
    cen0 = camera.census()
    rep = camera.ensure_camera_rig(CFG)
    p = camera.find_rig()
    _parts_ok(p)
    for want in ("camera_CTRL", "Camera_1P", "camera_NULL", "root_CTRL_Parent_Child_Constraint", "extension:Camera"):
        assert want in rep["created"], "%s not reported as created: %s" % (want, rep)
    cam = p["camera"]
    assert abs(cam.FieldOfView - 90.0) < 1e-6 and str(cam.ApertureMode).endswith("kFBApertureHorizontal"), \
        "camera settings %s %s" % (cam.FieldOfView, cam.ApertureMode)
    assert cam.Parent.LongName == p["ctrl"].LongName, "camera parent %s" % cam.Parent.LongName
    cam_fb = _global(cam)
    assert max(abs(a - b) for a, b in zip(cam_fb[0:3], (0, 0, 1))) < 1e-6, "camera does not look along +Z: %s" % cam_fb[0:3]
    members = [p["extension"].GetSubObject(i).LongName for i in range(p["extension"].GetSubObjectCount())]
    assert "camera_CTRL" in members, "extension members %s" % members
    for nm in camera.property_names(CFG):
        prop = p["ctrl"].PropertyList.Find(nm)
        assert prop is not None and prop.IsAnimatable() and prop.IsAnimated(), "property %s missing/not animated" % nm
    con = p["constraint"]
    assert con.Active and con.Lock, "constraint active=%s lock=%s" % (con.Active, con.Lock)
    pos, rerr = _check_placement(p)
    cen1 = camera.census()
    bad = camera.unexpected_changes(cen0, cen1, camera.rig_long_names())
    assert not bad, "unexpected changes: %s" % bad
    after = sc.snapshot()
    bad = _only_additions(before, after)
    assert not bad, "snapshot: %s" % bad
    assert len(cen1["joints"]) == len(cen0["joints"]), "joint count %d -> %d" % (len(cen0["joints"]), len(cen1["joints"]))
    return "created %d, ctrl at %s, %d joints, members %s" % (len(rep["created"]), [round(v, 4) for v in pos],
                                                             len(cen1["joints"]), members)


def r_idempotent(ctx):
    camera.ensure_camera_rig(CFG)
    cen = camera.census()
    rep = camera.ensure_camera_rig(CFG)
    assert not rep["created"] and not rep["updated"], "second call changed things: %s" % rep
    bad = camera.unexpected_changes(cen, camera.census(), [])
    assert not bad, "second call: %s" % bad
    return "second call: %d unchanged" % len(rep["unchanged"])


def r_save_reopen(ctx):
    cfg = dict(CFG, fov_horizontal_deg=82.5)
    camera.ensure_camera_rig(cfg)
    path = os.path.join(ctx.out_dir, "cam_%s.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path) is True, "save failed"
    FBApplication().FileNew()
    assert FBApplication().FileOpen(path, False), "reopen failed"
    p = camera.find_rig()
    assert p is not None, "no camera_CTRL after reopen"
    _parts_ok(p)
    assert abs(p["camera"].FieldOfView - 82.5) < 1e-6, "fov after reopen %s" % p["camera"].FieldOfView
    assert p["constraint"].Active and p["constraint"].Lock, "constraint state after reopen"
    _check_placement(p)
    rep = camera.ensure_camera_rig(cfg)
    assert not rep["created"] and not rep["updated"], "after reopen: %s" % rep
    return "reopened: all parts, fov 82.5, nothing to update"


def r_remove(ctx):
    before = sc.snapshot()
    cen0 = camera.census()
    camera.ensure_camera_rig(CFG)
    removed = camera.remove_camera_rig()
    after = sc.snapshot()
    d = sc.diff_snapshots(before, after)
    assert not d, "snapshot after remove differs: %s" % d
    cen1 = camera.census()
    for k in ("models", "constraints", "extensions", "joints"):
        assert cen0[k] == cen1[k], "%s differ after remove: -%s +%s" % (
            k, sorted(set(cen0[k]) - set(cen1[k]))[:8], sorted(set(cen1[k]) - set(cen0[k]))[:8])
    assert camera.find_rig() is None, "rig still found"
    return "removed %s" % removed


def r_fov_update(ctx):
    camera.ensure_camera_rig(CFG)
    rep = camera.ensure_camera_rig(dict(CFG, fov_horizontal_deg=75.0))
    assert any(u.startswith("Camera_1P") for u in rep["updated"]), "camera not reported updated: %s" % rep
    assert not rep["created"], "created on update: %s" % rep["created"]
    assert abs(camera.find_rig()["camera"].FieldOfView - 75.0) < 1e-6, "fov not 75"
    rep2 = camera.ensure_camera_rig(dict(CFG, rest_cm={"forward": 12.0, "right": 1.0, "up": 160.0}))
    assert any(u.startswith("camera_OFFSET_PARENT") for u in rep2["updated"]), "rest change not reported: %s" % rep2
    return "updated: %s; %s" % (rep["updated"], rep2["updated"])


def _cam_write_blocked(cam):
    """True when a script write to the camera's local translation / rotation changes nothing (locked)."""
    t0, r0 = list(cam.Translation), list(cam.Rotation)
    cam.SetVector(FBVector3d(5, -4, 3), FBModelTransformationType.kModelTranslation, False)
    cam.SetVector(FBVector3d(10, 20, 30), FBModelTransformationType.kModelRotation, False)
    cam.Translation = FBVector3d(7, 7, 7)
    FBSystem().Scene.Evaluate()
    return list(cam.Translation) == t0 and list(cam.Rotation) == r0


def r_visible(ctx):
    """camera_CTRL visible under the hidden top null; Camera_1P hidden, not pickable, translation / rotation locked, still
    usable as the viewer's camera; the camera's view options; an older rig is updated once; idempotent."""
    from uebridge import view
    cfg = dict(CFG, show_center=True, safe_area="square")
    rep = camera.ensure_camera_rig(cfg)
    p = camera.find_rig()
    ctrl, cam, top = p["ctrl"], p["camera"], p["top"]
    assert not bool(top.PropertyList.Find("Visibility").Data), "test premise: the top null is visible in the rig copy"
    FBSystem().Scene.Evaluate()
    assert ctrl.IsVisible and not cam.IsVisible, "IsVisible ctrl %s camera %s" % (ctrl.IsVisible, cam.IsVisible)
    assert not cam.Pickable, "Camera_1P pickable"
    assert not camera.camera_unlocked(cam) and _cam_write_blocked(cam), "Camera_1P not locked"
    viewer = view.look_through_camera()
    pane = FBSystem().Renderer.GetCameraInPane(max(0, int(FBSystem().Renderer.GetSelectedPaneIndex())))
    assert pane is not None and pane.LongName == cam.LongName and not cam.IsVisible, "%s; pane %s" % (viewer, pane)
    # an older rig: camera shown and unlocked -> reported once, then nothing; the dry run changes nothing
    cam.PropertyList.Find("Visibility").Data = True
    cam.PropertyList.Find("Visibility Inheritance").Data = True
    for nm in camera.CAMERA_LOCKED:
        cam.PropertyList.Find(nm).SetLocked(False)
    FBSystem().Scene.Evaluate()
    assert cam.IsVisible and camera.camera_unlocked(cam), "test premise: an older rig's camera"
    cen = camera.census()
    dry = camera.ensure_camera_rig(cfg, dry_run=True)
    assert "Camera_1P (hidden, locked)" in dry["updated"], dry
    assert camera.census() == cen and cam.IsVisible and camera.camera_unlocked(cam), "the dry run changed the camera"
    old = camera.ensure_camera_rig(cfg)
    assert old["updated"] == ["Camera_1P (hidden, locked)"] and not old["created"], old
    FBSystem().Scene.Evaluate()
    assert not cam.IsVisible and not camera.camera_unlocked(cam) and _cam_write_blocked(cam), "older rig not fixed"
    twice = camera.ensure_camera_rig(cfg)
    assert not twice["updated"] and not twice["created"], twice
    assert cam.ViewOpticalCenter and cam.ViewDisplaySafeArea and str(cam.SafeAreaMode).endswith("kFBSafeAreaSquare"), \
        "center %s safe area %s %s" % (cam.ViewOpticalCenter, cam.ViewDisplaySafeArea, cam.SafeAreaMode)
    again = camera.ensure_camera_rig(cfg)
    assert not again["created"] and not again["updated"], "second call: %s" % again
    # an existing control that inherits visibility again is reported and fixed
    ctrl.PropertyList.Find("Visibility Inheritance").Data = True
    FBSystem().Scene.Evaluate()
    assert not ctrl.IsVisible, "test premise: inheriting hides camera_CTRL"
    fix = camera.ensure_camera_rig(cfg)
    assert "camera_CTRL (visibility)" in fix["updated"] and ctrl.IsVisible, fix
    rnd = camera.ensure_camera_rig(dict(cfg, safe_area="round"))
    assert str(cam.SafeAreaMode).endswith("kFBSafeAreaRound") and any(u.startswith("Camera_1P") for u in rnd["updated"]), rnd
    none = camera.ensure_camera_rig(dict(cfg, safe_area=None, show_center=False))
    assert not cam.ViewDisplaySafeArea and not cam.ViewOpticalCenter, none
    keep = camera.ensure_camera_rig(CFG)  # keys missing: the camera's values stay
    assert not keep["updated"] and not cam.ViewDisplaySafeArea and not cam.ViewOpticalCenter, keep
    return "created %d; older rig %s; then %s; %s; %s; %s" % (len(rep["created"]), old["updated"], fix["updated"],
                                                         rnd["updated"], none["updated"], viewer)


def r_dry_run(ctx):
    """ensure_camera_rig(dry_run=True) reports what a real call would do and changes nothing (census before == after)."""
    cen = camera.census()
    rep = camera.ensure_camera_rig(CFG, dry_run=True)
    assert "camera_CTRL" in rep["created"] and camera.find_rig() is None, rep
    assert camera.census() == cen, "the dry run built something"
    camera.ensure_camera_rig(CFG)
    rep = camera.ensure_camera_rig(CFG, dry_run=True)
    assert not rep["created"] and not rep["updated"], "up-to-date rig: %s" % rep
    p = camera.find_rig()
    p["ctrl"].PropertyList.Find("Visibility Inheritance").Data = True
    cen = camera.census()
    rep = camera.ensure_camera_rig(dict(CFG, fov_horizontal_deg=70.0, rest_cm=dict(CFG["rest_cm"], up=150.0)), dry_run=True)
    assert camera.census() == cen and bool(p["ctrl"].PropertyList.Find("Visibility Inheritance").Data), "dry run changed"
    assert abs(p["camera"].FieldOfView - 90.0) < 1e-6, "dry run changed the fov"
    want = {"camera_CTRL (visibility)", "camera_OFFSET_PARENT (rest_cm)"}
    assert want <= set(rep["updated"]) and any(u.startswith("Camera_1P (FieldOfView") for u in rep["updated"]), rep
    return "outdated: %s" % rep["updated"]


def r_follow(ctx):
    camera.ensure_camera_rig(CFG)
    p = camera.find_rig()
    root, ctrl, cam = p["root"], p["ctrl"], p["camera"]
    rest = camera.root_rest_rotation(root)
    c0 = cm.relative_to_character(_global(root), _global(ctrl), rest)
    cam0 = _global(cam)[12:15]
    rc = _find("root_CTRL")
    assert rc is not None, "no root_CTRL"
    rc.SetVector(FBVector3d(30, 0, 50), FBModelTransformationType.kModelTranslation, False)
    rc.SetVector(FBVector3d(0, 45, 0), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    c1 = cm.relative_to_character(_global(root), _global(ctrl), rest)
    cam1 = _global(cam)[12:15]
    moved = math.sqrt(sum((a - b) ** 2 for a, b in zip(cam0, cam1)))
    assert moved > 40.0, "camera moved only %.3f cm" % moved
    err = max(abs(c0[r][c] - c1[r][c]) for r in range(3) for c in range(4))
    assert err < TOL_SCENE, "camera not rigid with the root (err %.5f)" % err
    # the camera's own view direction follows: it looks along the control's +Z
    cz = cm.rot3_of(cm.from_fb(_global(ctrl)))
    cx = cm.rot3_of(cm.from_fb(_global(cam)))
    e2 = max(abs(cx[i][0] - cz[i][2]) for i in range(3))
    assert e2 < 1e-5, "camera view axis is not the control's +Z (%.2e)" % e2
    return "camera moved %.1f cm with root_CTRL, relative pose err %.1e" % (moved, err)


# MARK: Curves

def _move_root(scene_key, take):
    """Keys the root's driver so the root translates and yaws through the take."""
    s, e = _span(take)
    FBSystem().CurrentTake = sc.find_take(take)
    if scene_key == "F1":
        # Keys on the fixture's control-rig Reference do not move `root` (run-observed), so the test drives the joint itself.
        sc.find_character().ActiveInput = False
        drv = sc.joints_of()[0]
    else:
        drv = _find("root_CTRL")
    assert drv is not None, "no root driver"
    m = (s + e) // 2
    for f, t, yaw in ((s, (0, 0, 0), 0), (m, (20, 0, 40), 60), (e, (-15, 0, 90), 150)):
        _key(drv.Translation, f, t)
        _key(drv.Rotation, f, (0, yaw, 0))
    FBSystem().Scene.Evaluate()
    root = sc.joints_of()[0]
    g = sc.sample_globals([root], [s, e])[root.LongName]
    d = math.sqrt(sum((g[0][12 + i] - g[1][12 + i]) ** 2 for i in range(3)))
    assert d > 10.0, "root did not move (%.3f cm) through %s" % (d, drv.LongName)
    return d


def c_unkeyed(ctx, take):
    camera.ensure_camera_rig(CFG)
    d = _move_root(ctx.label, take)
    s, e = _span(take)
    c = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG)
    assert c is not None
    worst = max(abs(v) for vals in c.values() for v in vals)
    nonzero = sum(1 for vals in c.values() for v in vals if v != 0.0)
    assert worst < TOL_SCENE, "unkeyed control: worst %.6f, curves %s" % (
        worst, {k: [round(v, 5) for v in vals[:5]] for k, vals in c.items() if max(map(abs, vals)) >= TOL_SCENE})
    return "root moved %.1f cm and yawed 150; %d curves x %d frames, worst %.1e, %d values not exactly 0" % (
        d, len(c), e - s + 1, worst, nonzero)


def c_keyed(ctx, take):
    camera.ensure_camera_rig(CFG)
    ctrl = camera.find_rig()["ctrl"]
    s, e = _span(take)
    FBSystem().CurrentTake = sc.find_take(take)
    a, b = s + 10, s + 20
    for f, t, r in ((s, (0, 0, 0), (0, 0, 0)), (a, (0, 10, 0), (0, 0, 0)), (b, (0, 0, 0), (-5, 0, 0)), (e, (0, 0, 0), (0, 0, 0))):
        _key(ctrl.Translation, f, t)
        _key(ctrl.Rotation, f, r)
    c = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG)
    ga = {ch: c["%s_%s" % (FAM, ch)][a - s] for ch in cm.CHANNELS}
    gb = {ch: c["%s_%s" % (FAM, ch)][b - s] for ch in cm.CHANNELS}
    _expect(ga, {"z": 10.0}, tol=TOL_SCENE, label="frame %d" % a)
    _expect(gb, {"pitch": 5.0}, tol=TOL_SCENE, label="frame %d" % b)
    return "frame %d act_z %.5f; frame %d act_pitch %.5f" % (a, ga["z"], b, gb["pitch"])


def c_apply(ctx, take):
    camera.ensure_camera_rig(CFG)
    _move_root(ctx.label, take)
    s, e = _span(take)
    n = e - s + 1
    want = _made_up(n, with_gates=True)
    before = sc.snapshot()
    camera.apply_curves(take, want, FAM, CFG, s)
    got = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG)
    worst = (0.0, None, None)
    for k, vals in want.items():
        for i, (x, y) in enumerate(zip(vals, got[k])):
            if abs(x - y) > worst[0]:
                worst = (abs(x - y), k, s + i)
    assert worst[0] < TOL_SCENE, "apply -> export differs: %.6f on %s at frame %s" % worst
    after = sc.snapshot()
    other = [k for k, h in before["curves"].items() if after["curves"].get(k) != h and not k.split("|")[2] == "camera_CTRL"]
    assert not other, "apply_curves changed curves outside camera_CTRL: %s" % other[:5]
    return "%d curves x %d frames, worst %.1e" % (len(want), n, worst[0])


def c_export(ctx, take):
    camera.ensure_camera_rig(CFG)
    s, e = _span(take)
    camera.apply_curves(take, _made_up(e - s + 1, with_gates=True), FAM, CFG, s)
    joints = sc.joints_of()
    before = sc.snapshot()
    curves = camera.curves_for_export(take, joints, s, e, FAM, CFG)
    res = export_take(ExportJob(take_name=take, path=ctx.path_for(take), joints=joints, curves=curves))
    assert res.ok, "export failed: %s" % res.error
    after = sc.snapshot()
    d = sc.diff_snapshots(before, after)
    assert not d, "scene changed by curves_for_export + export_take: %s" % d
    dfile = read_fbx(res.path, matrices=False)
    props = {p["name"]: p for p in dfile["user_props"].get(joints[0].LongName, [])}
    worst = 0.0
    for name, vals in curves.items():
        assert name in props, "%s missing on %s in the file (has %s)" % (name, joints[0].LongName, sorted(props))
        fv = props[name]["values"]
        assert len(fv) == len(vals), "%s: %d values in file, want %d" % (name, len(fv), len(vals))
        worst = max(worst, max(abs(a - b) for a, b in zip(fv, vals)))
    assert worst < 1e-4, "file values differ by %.2e" % worst
    return "%d curves on %s in file, worst %.1e, %d bytes" % (len(curves), joints[0].LongName, worst, res.bytes)


def c_gate(ctx, take):
    camera.ensure_camera_rig(CFG)
    ctrl = camera.find_rig()["ctrl"]
    s, e = _span(take)
    FBSystem().CurrentTake = sc.find_take(take)
    prop = ctrl.PropertyList.Find("cam_dip_off")
    fc = prop.GetAnimationNode().FCurve
    for f, v in ((s, 0.0), (e, 1.0)):
        k = fc.KeyAdd(sc.frame_time(f), v)
        fc.Keys[k].Interpolation = FBInterpolation.kFBInterpolationLinear
    c = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG)
    g = c["cam_dip_off"]
    assert abs(g[0]) < 1e-6 and abs(g[-1] - 1.0) < 1e-6, "gate ends %s %s" % (g[0], g[-1])
    mid = g[(e - s) // 2]
    assert 0.2 < mid < 0.8, "gate middle %s (not interpolated)" % mid
    assert all(v == 0.0 for v in c["cam_proc_off"]), "unkeyed gate not zero"
    return "cam_dip_off %.3f .. %.3f .. %.3f" % (g[0], mid, g[-1])


def c_no_rig(ctx, take):
    s, e = _span(take)
    assert camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG) is None, "curves without a rig"
    return "None without camera_CTRL"


# MARK: Follow the head

FOLLOW = {"position_joints": ["eye_l", "eye_r"], "rotation_joint": "head", "amount": 0.3, "rotation_amount": 0.3,
          "smooth_frames": 5, "on_twin": True}
CFG_F = dict(CFG, follow=FOLLOW)
POS = ["%s_%s" % (FAM, c) for c in ("x", "y", "z")]
ROT = ["%s_%s" % (FAM, c) for c in ("pitch", "yaw", "roll")]


def _worst(a: dict, b: dict, names, scale_b=1.0):
    w = (0.0, None, None)
    for k in names:
        for i, (x, y) in enumerate(zip(a[k], b[k])):
            if abs(x - scale_b * y) > w[0]:
                w = (abs(x - scale_b * y), k, i)
    return w


def _follow_reference(take):
    """to_curves of a control on the eye midpoint turning with the head (not through follow_curves), minus frame 0."""
    js = {j.Name: j for j in sc.joints_of()}
    root, head, eyes = sc.joints_of()[0], js["head"], [js["eye_l"], js["eye_r"]]
    s, e = _span(take)
    FBSystem().CurrentTake = sc.find_take(take)
    g = sc.sample_globals([root, head] + eyes, list(range(s, e + 1)))
    rest = camera.root_rest_rotation(root)
    cams, h0 = [], None
    for i in range(e - s + 1):
        f = cm.character_frame(cm.from_fb(g[root.LongName][i]), rest)
        h = cm.rot3_of(cm.mat_mul(cm.rigid_inverse(f), cm.from_fb(g[head.LongName][i])))
        h0 = h0 or cm.transpose(h)
        mid = [(g[eyes[0].LongName][i][12 + k] + g[eyes[1].LongName][i][12 + k]) / 2.0 for k in range(3)]
        rot_g = cm.mat_mul(cm.rot3_of(f), cm.mat_mul(h, h0))
        cams.append(cm.to_fb(cm.make_transform(rot_g, mid)))
    ref = cm.to_curves(g[root.LongName], cams, rest, CFG, FAM)
    for k in POS:
        ref[k] = [v - ref[k][0] for v in ref[k]]
    return ref


def f_follow(ctx, take):
    camera.ensure_camera_rig(CFG_F)
    s, e = _span(take)
    full = camera.head_follow_curves(take, FAM, CFG_F, amount=1.0, rotation_amount=1.0, smooth_frames=0)
    assert sorted(full) == sorted(POS + ROT), sorted(full)
    assert all(abs(v[0]) < 1e-9 for v in full.values()), "frame 0 not 0: %s" % {k: v[0] for k, v in full.items()}
    moved = max(abs(v) for k in POS for v in full[k])
    turned = max(abs(v) for k in ROT for v in full[k])
    assert moved > 0.5 and turned > 0.5, "the head hardly moves in %s (%.3f cm, %.3f deg)" % (take, moved, turned)
    ref = _follow_reference(take)
    wr = _worst(full, ref, POS + ROT)
    assert wr[0] < 1e-4, "follow_curves differs from to_curves of a head-turned control: %.2e on %s at %s" % wr
    # (a) bake, then the export reads the same curves back; only camera_CTRL in this take changes
    before = sc.snapshot()
    msg = camera.bake_head_follow(take, FAM, CFG_F, amount=1.0, rotation_amount=1.0, smooth_frames=0, blend_back_frames=0)
    after = sc.snapshot()
    got = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, CFG_F)
    wa = _worst(got, full, POS + ROT)
    assert wa[0] < 1e-3, "bake -> export differs: %.2e on %s at frame %s" % wa
    assert all(abs(got[k][0]) < 1e-3 for k in POS + ROT), "exported frame 0 not 0"
    assert all(all(v == 0.0 for v in got[g]) for g in camera.property_names(CFG_F)), "gates changed by the bake"
    other = [k for k, h in before["curves"].items() if after["curves"].get(k) != h and k.split("|")[2] != "camera_CTRL"]
    assert not other, "bake changed curves outside camera_CTRL: %s" % other[:5]
    other_takes = [k for k, h in before["curves"].items() if after["curves"].get(k) != h and not k.startswith(take + "|")]
    assert not other_takes, "bake changed other takes: %s" % other_takes[:5]
    # (b) 30 %
    part = camera.head_follow_curves(take, FAM, CFG_F, amount=0.3, rotation_amount=0.3, smooth_frames=0)
    wb = _worst(part, full, POS, 0.3)
    assert wb[0] < 1e-4, "position at 30 %% is not 0.3 x: %.2e on %s at %s" % wb
    for k in ROT:
        assert max(map(abs, part[k])) <= max(map(abs, full[k])) + 1e-9, "%s not smaller at 30 %%" % k
    pr = max(abs(v) for k in ROT for v in part[k])
    assert pr < 0.5 * turned, "rotation at 30 %% peaks at %.3f deg, full %.3f" % (pr, turned)
    # (c) smoothing keeps the ends
    sm = camera.head_follow_curves(take, FAM, CFG_F, amount=1.0, rotation_amount=1.0, smooth_frames=5)
    for k in POS + ROT:
        assert abs(sm[k][0] - full[k][0]) < 1e-9 and abs(sm[k][-1] - full[k][-1]) < 1e-9, "%s ends moved" % k
    diff = max(abs(a - b) for k in POS + ROT for a, b in zip(sm[k], full[k]))
    assert diff > 1e-4, "smoothing changed nothing"
    # (d) no follow block
    try:
        camera.head_follow_curves(take, FAM, CFG)
    except camera.BridgeError as e:
        no_cfg = str(e)
    else:
        raise AssertionError("no camera.follow was not refused")
    return "%s | moved %.2f cm, turned %.2f deg, ref %.1e, export %.1e, 30%% %.1e, rot peak %.2f -> %.2f | %s" % (
        msg, moved, turned, wr[0], wa[0], wb[0], turned, pr, no_cfg)


def m_roll_forward(ctx):
    """Zeroing roll keeps the look direction: the forward vector (row 0) of rotator_to_matrix ignores roll."""
    worst = 0.0
    for pitch, yaw, roll in ((0, 0, 30), (12.5, -40, 7), (-60, 170, -95), (89, 33, 180), (-5, 721, 45)):
        a = cm.rotator_to_matrix(pitch, yaw, roll)[0]
        b = cm.rotator_to_matrix(pitch, yaw, 0.0)[0]
        worst = max(worst, max(abs(x - y) for x, y in zip(a, b)))
    assert worst < 1e-12, "forward differs by %.2e" % worst
    side = cm.rotator_to_matrix(10, 20, 30)[1]
    assert max(abs(x - y) for x, y in zip(side, cm.rotator_to_matrix(10, 20, 0)[1])) > 0.1, "roll changes nothing at all?"
    return "forward identical within %.1e for 5 rotators" % worst


def f_follow_axes(ctx, take):
    """The project's follow config (position_axes x / y, roll off): z and roll are 0 on every frame; x, y, pitch, yaw are
    the curves of all axes on; the bake and the export agree."""
    from test_face import _cfg
    pcfg = _cfg()["camera"]
    # The plain head-follow bake: with re-basing on, the bake leaves the position alone (covered by real:UIr:twin_follow).
    pcfg["follow"] = dict(pcfg["follow"], rebase=False)
    fol = pcfg["follow"]
    assert fol.get("position_axes") == ["x", "y"] and fol.get("roll") is False, "project follow: %s" % fol
    all_on = dict(pcfg, follow={k: v for k, v in fol.items() if k not in ("position_axes", "roll")})
    s, e = _span(take)
    got = camera.head_follow_curves(take, FAM, pcfg)
    ref = camera.head_follow_curves(take, FAM, all_on)
    z, roll = FAM + "_z", FAM + "_roll"
    assert all(v == 0.0 for v in got[z]) and all(v == 0.0 for v in got[roll]), "z / roll not 0"
    assert max(map(abs, ref[z])) > 1e-3 and max(map(abs, ref[roll])) > 1e-3, "test premise: z and roll move with all on"
    same = [FAM + "_" + c for c in ("x", "y", "pitch", "yaw")]
    w = _worst(got, ref, same)
    assert w[0] < 1e-9, "kept channels differ: %.2e on %s at %s" % w
    camera.ensure_camera_rig(pcfg)
    msg = camera.bake_head_follow(take, FAM, pcfg, blend_back_frames=0)
    exp = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, pcfg)
    we = _worst(exp, got, POS + ROT)
    assert we[0] < 1e-3, "bake -> export differs: %.2e on %s at %s" % we
    assert "WARNING: the camera ends" in msg and "deg" in msg, "blend back 0 and an end off zero: no warning: %s" % msg
    # blend back 8 (re-basing off): position AND rotation ease to 0 on the last frame, unchanged before the window
    msg8 = camera.bake_head_follow(take, FAM, pcfg, blend_back_frames=8)
    exp8 = camera.curves_for_export(take, sc.joints_of(), s, e, FAM, pcfg)
    n = e - s + 1
    assert "blend back 8 frames" in msg8 and "WARNING" not in msg8, msg8
    assert max(abs(exp8[k][-1]) for k in POS + ROT) < 1e-3, "blend back 8 ends at %s" % {k: exp8[k][-1] for k in POS + ROT}
    wb = max(abs(exp8[k][i] - got[k][i]) for k in POS + ROT for i in range(n - 9))
    assert wb < 1e-3, "blend back changed frames before its window by %.2e" % wb
    assert max(abs(got[k][-1]) for k in (FAM + "_pitch", FAM + "_yaw")) > 0.01, "test premise: the rotation ends off 0"
    return "%s | all on: z peak %.3f cm, roll peak %.3f deg; export err %.1e | %s" % (
        msg, max(map(abs, ref[z])), max(map(abs, ref[roll])), we[0], msg8)


# MARK: Re-base (pure)

def m_rebase(ctx):
    """camera_math.rebase_globals on a synthetic take with root motion (walks 5 cm / frame and turns): root constant on its
    zero pose, pin at P_rest + a(t), a(t) 0 at both ends despite net travel, amount 0 = static, another joint keeps its
    rotation and offset to the pin, no height change when z is left out."""
    n = 20
    rest = cm.euler_xyz_to_matrix(1.12, 0.0, 0.0)
    zero = cm.to_fb(cm.make_transform(rest, [0.0, 0.0, 0.0]))
    pin_off = cm.make_transform(cm.euler_xyz_to_matrix(-1.12, 0.0, 0.0), [0.5, 130.0, 2.0])
    roots, pins, hands = [], [], []
    for i in range(n):
        r = cm.make_transform(cm.mat_mul(cm.euler_xyz_to_matrix(0.0, 2.0 * i, 0.0), rest), [1.0 * i, 0.3 * math.sin(i), 5.0 * i])
        p = cm.mat_mul(r, cm.mat_mul(pin_off, cm.make_transform(cm.euler_xyz_to_matrix(3.0 * math.sin(0.4 * i), 0, 0),
                                                                [0.0, 2.0 * math.sin(0.5 * i), 0.0])))
        h = cm.mat_mul(p, cm.make_transform(cm.euler_xyz_to_matrix(10.0 * i, -5.0, 20.0), [20.0, -10.0, 30.0 + i]))
        roots.append(cm.to_fb(r))
        pins.append(cm.to_fb(p))
        hands.append(cm.to_fb(h))
    g = {"root": roots, "spine_04": pins, "hand_r": hands}
    pin_rest = [0.8417, 0.0, 134.2162]
    rest_m = cm.game_to_mobu(pin_rest)  # the character frame of the zero pose is the identity here
    # independent reference of the unblended travel: pin since frame 0, game axes, smoothed, times amount
    d = [cm.mobu_to_game([p[12], p[13], p[14]]) for p in pins]
    rel = [cm.smooth([row[k] - d[0][k] for row in d], 5) for k in range(3)]
    worst = 0.0
    blend = 6.0  # frames
    for amount, axes, bl in ((0.0, ["x", "y"], blend), (0.5, ["x", "y"], blend), (1.0, None, blend), (0.5, ["x", "y"], 0.0)):
        out, travel = cm.rebase_globals(g, "root", "spine_04", zero, rest, pin_rest, amount, 5, axes, bl)
        assert all(out["root"][i] == zero for i in range(n)), "root not on its zero pose"
        assert travel[0] == [0.0, 0.0, 0.0], "travel starts at %s" % travel[0]
        keep = [k for k, c in enumerate("xyz") if axes is None or c in axes]
        for i in range(n):
            want = [a + b for a, b in zip(rest_m, cm.game_to_mobu(travel[i]))]
            e = max(abs(out["spine_04"][i][12 + k] - want[k]) for k in range(3))
            worst = max(worst, e)
            assert e < 1e-9, "pin off by %.2e at %d (amount %s)" % (e, i, amount)
            for k in range(11):
                assert abs(out["hand_r"][i][k] - hands[i][k]) < 1e-12 and abs(out["spine_04"][i][k] - pins[i][k]) < 1e-12,                     "rotation changed"
            off3 = [hands[i][12 + k] - pins[i][12 + k] for k in range(3)]
            off = [out["hand_r"][i][12 + k] - out["spine_04"][i][12 + k] for k in range(3)]
            assert max(abs(a - b) for a, b in zip(off, off3)) < 1e-9, "hand offset to the pin changed at %d" % i
            if i <= n - 1 - bl:  # before the blend window: exactly amount x smooth(rel)
                for k in keep:
                    assert abs(travel[i][k] - amount * rel[k][i]) < 1e-9, "travel %s at %d is not amount x rel" % (k, i)
        if bl > 0:
            assert travel[-1] == [0.0, 0.0, 0.0], "travel does not end on 0: %s" % travel[-1]
        else:
            assert all(abs(travel[-1][k] - amount * rel[k][-1]) < 1e-9 for k in keep), "no-blend end %s" % travel[-1]
            assert max(abs(v) for v in travel[-1]) > 1.0, "premise: the motion has net travel"
        if amount == 0.0:
            assert all(v == 0.0 for row in travel for v in row), "amount 0 travels"
            assert all(abs(out["spine_04"][i][12 + k] - rest_m[k]) < 1e-9 for i in range(n) for k in range(3)), "pin moved"
        elif axes == ["x", "y"]:
            assert all(row[2] == 0.0 for row in travel), "z travels while left out"
            assert all(abs(out["spine_04"][i][13] - rest_m[1]) < 1e-9 for i in range(n)), "pin height changed"
        else:
            assert max(abs(row[2]) for row in travel) > 0.1, "z does not travel with all axes"
    # rotation channels: same weights as the position; exactly 0 at the end, unchanged before the window, 0 = untouched
    curves = {FAM + "_" + c: [(k + 1) * 3.0 + 0.7 * i for i in range(n)] for k, c in enumerate(cm.CHANNELS)}
    for bl in (6, 0):
        b = cm.blend_back_curves(curves, FAM, bl, cm.ROTATION_CHANNELS)
        for c in cm.CHANNELS:
            key = FAM + "_" + c
            if c in cm.ROTATION_CHANNELS and bl > 0:
                assert b[key][-1] == 0.0, "%s ends at %s" % (key, b[key][-1])
                assert b[key][:n - bl] == curves[key][:n - bl], "%s changed before the blend window" % key
                assert all(abs(x) < abs(y) for x, y in zip(b[key][n - bl:-1], curves[key][n - bl:-1])), "%s not eased" % key
            else:
                assert b[key] == curves[key], "%s changed (blend %d)" % (key, bl)
    w = cm.blend_back_weights(n, 100.0)
    assert w[0] == 1.0 and w[1] < 1.0 and w[-1] == 0.0 and all(a >= b for a, b in zip(w, w[1:])), "a blend longer than the take: %s" % w[:3]
    return "pin worst %.1e cm over 4 settings; net 3P travel %.1f cm eased out over %g frames" % (
        worst, max(abs(v) for v in (d[-1][0] - d[0][0], d[-1][1] - d[0][1])), blend)


# MARK: Tool

def t_tool(ctx, dry_run=False):
    from uebridge.tools import add_camera_rig as tool
    cfg_path = os.path.join(ctx.out_dir, "cam_project_%s.json" % ctx.test_id)
    with open(cfg_path, "w") as f:
        json.dump({"schema": 1, "camera": CFG}, f)
    out = os.path.join(ctx.out_dir, "cam_tool_%s.fbx" % ctx.test_id)
    argv = ["--scene", ctx.scene_path, "--project-config", cfg_path, "--out", out] + (["--dry-run"] if dry_run else [])
    mtime = os.path.getmtime(ctx.scene_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = tool.main(argv)
    text = buf.getvalue().strip()
    res = json.loads(text.splitlines()[-1])
    with open(os.path.join(ctx.out_dir, "cam_tool_%s.json" % ctx.test_id), "w") as f:
        json.dump(res, f, indent=1)
    assert code == 0, "exit %s: %s" % (code, text[:2000])
    assert res["unexpected_changes"] == [], "unexpected: %s" % res["unexpected_changes"]
    assert os.path.getmtime(ctx.scene_path) == mtime, "the source scene was written"
    if dry_run:
        assert res["saved"] is None and not os.path.exists(out), "dry run saved"
    else:
        assert res["saved"] is True and os.path.isfile(out), "not saved"
        assert res["before"]["joints"] == res["after"]["joints"], "joint count changed"
    return "exit 0, created %d, joints %d, models %d -> %d" % (
        len(res["created"]), res["after"]["joints"], sum(res["before"]["models_by_class"].values()),
        sum(res["after"]["models_by_class"].values()))


# MARK: Test table

def all_tests() -> list:
    out = [("new:Cam:FBMatrixLayout", "new", m_fbmatrix_layout), ("new:Cam:Signs", "new", m_signs),
           ("new:Cam:Translation", "new", m_translation), ("new:Cam:Composition", "new", m_composition),
           ("new:Cam:CharFrame", "new", m_character_frame), ("new:Cam:Unwrap", "new", m_unwrap),
           ("new:Cam:RoundTrip", "new", m_round_trip), ("new:Cam:RollForward", "new", m_roll_forward),
           ("new:Cam:Rebase", "new", m_rebase)]
    for key in ("F1", "rig"):
        out.append(("%s:CamRig:Build" % key, key, r_build))
    out += [("F1:CamRig:Idempotent", "F1", r_idempotent), ("F1:CamRig:SaveReopen", "F1", r_save_reopen),
            ("F1:CamRig:Remove", "F1", r_remove), ("F1:CamRig:FovUpdate", "F1", r_fov_update),
            ("rig:CamRig:Idempotent", "rig", r_idempotent), ("rig:CamRig:Remove", "rig", r_remove),
            ("rig:CamRig:Follow", "rig", r_follow), ("rig:CamRig:Visible", "rig", r_visible),
            ("rig:CamRig:DryRun", "rig", r_dry_run)]
    for key, take in (("F1", "Walk"), ("real", "Attack_01")):
        for tid, fn in (("Unkeyed", c_unkeyed), ("Keyed", c_keyed), ("Apply", c_apply), ("Export", c_export),
                        ("Gate", c_gate), ("NoRig", c_no_rig)):
            out.append(("%s:CamCurves:%s:%s" % (key, tid, take), key, lambda c, fn=fn, take=take: fn(c, take)))
    out.append(("real:CamFollow:Attack_01", "real", lambda c: f_follow(c, "Attack_01")))
    out.append(("real:CamFollow:Axes:Attack_01", "real", lambda c: f_follow_axes(c, "Attack_01")))
    out += [("rig:CamTool", "rig", t_tool),("F1:CamTool:DryRun", "F1", lambda c: t_tool(c, dry_run=True))]
    return out
