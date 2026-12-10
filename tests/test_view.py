"""First-person view tests: head selection maths (scene "new"), the head shape, hiding and restoring on the rig copy ("rig").

Rig rows need the project root (env UEB_PROJECT_ROOT) for a config with a camera.view block.
"""
import os

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import camera  # noqa: E402
from uebridge import face  # noqa: E402
from uebridge import face_math as fm  # noqa: E402
from uebridge import view  # noqa: E402
from test_face import _rig_cfg, _set_state, _settle  # noqa: E402

TOL = 1e-4


def _hh(cfg):
    return cfg["camera"]["view"]["hide_head"]


def _shape_value(cfg):
    hh = _hh(cfg)
    p = face._find_mesh(hh["mesh"]).PropertyList.Find(hh["shape"])
    return None if p is None else float(p.Data)


def _shows(names):
    return {n: bool(face._find_any(n).Show) for n in names}


# MARK: Pure

def p_head_vertices(ctx):
    w = {"spine": {0: 1.0, 1: 0.6, 2: 0.2, 5: 2.0},
         "head": {1: 0.4, 2: 0.5, 3: 1.0},
         "jaw": {2: 0.3, 4: 1.0},
         "eye": {5: 2.0}}
    sel = set(view.head_vertices(w, {"head", "jaw", "eye"}, 0.5))
    assert sel == {2, 3, 4, 5}, sel  # 2: 0.8 share; 5: unnormalised 2 of 4 = 0.5 counts (at the threshold)
    assert view.head_vertices(w, {"head"}, 0.5) == [2, 3], "descendants left out"
    assert view.head_vertices(w, {"head", "jaw", "eye"}, 0.99) == [3, 4], "threshold"
    assert view.head_vertices(w, {"head", "jaw", "eye"}, 0.3) == [1, 2, 3, 4, 5], "partial 0.4"
    assert view.head_vertices(w, set(), 0.5) == [] and view.head_vertices({}, {"head"}, 0.5) == []
    return "threshold, descendants and partial weights"


# MARK: Rig

def r_shape(ctx):
    """The collapse shape: 1700-1760 vertices, every one lands on neck_02's bind position, nothing else moves."""
    cfg = _rig_cfg(ctx)
    hh = _hh(cfg)
    lines = view.ensure_hide_shape(cfg)
    model = face._find_mesh(hh["mesh"])
    offsets, point, notes = view.hide_offsets(cfg, model)
    assert not notes, notes
    assert 1700 <= len(offsets) <= 1760, "%d vertices selected" % len(offsets)
    assert hh["shape"] in face._shape_names(model) and model.PropertyList.Find(hh["shape"]) is not None, lines
    neck = face._find_any(hh["collapse_to"])
    g = face._model_matrix(neck)
    inv = face._inverse(model)
    want = [inv[r] * g[12] + inv[4 + r] * g[13] + inv[8 + r] * g[14] + inv[12 + r] for r in range(3)]
    assert max(abs(a - b) for a, b in zip(point, want)) < 1e-3, "collapse %s, %s rest %s" % (point, hh["collapse_to"], want)
    path = os.path.join(ctx.out_dir, "%s.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path), "save failed"
    saved = {m["node"]: m for m in face.read_fbx_meshes(path)}[hh["mesh"]]
    deltas = saved["shapes"][hh["shape"]]
    assert set(deltas) == set(offsets), "written %d vertices, selected %d; %d unselected moved" % (
        len(deltas), len(offsets), len(set(deltas) - set(offsets)))
    m = face._model_matrix(model)
    world = [m[r] * point[0] + m[4 + r] * point[1] + m[8 + r] * point[2] + m[12 + r] for r in range(3)]
    bad = [vi for vi, d in deltas.items()
           if max(abs(saved["base"][vi][k] + d[k] - world[k]) for k in range(3)) > TOL]
    assert not bad, "%d vertices do not land on the collapse point, first %s" % (len(bad), bad[:5])
    return "%d vertices onto %s (%.3f, %.3f, %.3f)" % (len(offsets), hh["collapse_to"], *point)


def _face_shapes_ok(cfg, spec, label, xy):
    """Face shape properties == shape_weights(curve_values) x 100 for a board state; the view's shape is not compared."""
    parts = face.find_face_rig()
    _set_state(spec, parts, xy, {})
    _settle()
    _settle()
    got_xy, got_fine = face.read_controls(spec)
    values = fm.curve_values(spec, got_xy, got_fine)
    others = face.extra_shape_names(cfg)
    bad, n = [], 0
    for m in face._shaped_meshes(cfg, ""):
        names = [s for s in face._shape_names(m) if s not in others]
        exp = fm.shape_weights(spec, values, names)
        for s in names:
            g = float(m.PropertyList.Find(s).Data)
            n += 1
            if abs(g - exp[s] * 100.0) > 0.01:
                bad.append("%s.%s = %.3f, want %.3f" % (m.Name, s, g, exp[s] * 100.0))
    assert not bad, "%s: %s" % (label, "; ".join(bad[:8]))
    return n


def r_with_face(ctx):
    """Face rig and view together: neither writer deletes the other's shapes; the preview still drives the face."""
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    hh = _hh(cfg)
    face.ensure_face_rig(cfg)
    body = face._find_mesh(hh["mesh"])
    n_face = body.Geometry.ShapeGetCount()
    lines = view.set_first_person_view(cfg, True)
    assert not [l for l in lines if l.startswith("WARNING")], lines
    names = face._shape_names(body)
    assert len(names) == n_face + 1 and hh["shape"] in names, "after ON: %d shapes, face had %d" % (len(names), n_face)
    st = face.shapes_status(cfg)
    assert all("up to date" in l for l in st), "after ON: %s" % st
    face.update_shapes(cfg)
    assert hh["shape"] in face._shape_names(body), "update_shapes dropped the hide shape"
    assert abs(_shape_value(cfg) - 100.0) < 1e-6, "hide shape %s after update_shapes" % _shape_value(cfg)
    assert all("up to date" in l for l in face.shapes_status(cfg)), face.shapes_status(cfg)
    assert not any(_shows(cfg["camera"]["view"]["hide"]).values()), "update_shapes showed a mesh the view hides"
    face.ensure_face_rig(cfg)  # rebuilds the relation over a mesh that carries the hide shape
    assert abs(_shape_value(cfg) - 100.0) < 1e-6, "hide shape %s after ensure_face_rig" % _shape_value(cfg)
    n = _face_shapes_ok(cfg, spec, "jaw down + half left", {"jaw": (-0.5, -1.0)})
    p = body.PropertyList.Find(hh["shape"])
    assert abs(float(p.Data) - 100.0) < 1e-6 and not p.IsAnimated(), "hide shape %s animated %s" % (p.Data, p.IsAnimated())
    off = view.set_first_person_view(cfg, False)
    assert abs(_shape_value(cfg)) < 1e-6 and view.first_person_view_state(cfg).startswith("off"), off
    return "%d face shapes + hide shape; preview %d shape properties match" % (n_face, n)


def r_on_off(ctx):
    """ON hides the configured meshes and the board; OFF restores exactly; ON twice then OFF too; viewer camera."""
    cfg = _rig_cfg(ctx)
    hide = cfg["camera"]["view"]["hide"]
    face.ensure_face_rig(cfg)
    camera.ensure_camera_rig(cfg["camera"])
    board = face.find_face_rig()
    assert view.first_person_view_state(cfg).startswith("off"), view.first_person_view_state(cfg)
    face._find_any(hide[0]).Show = False  # hidden by hand before: must stay hidden after OFF
    before = _shows(hide)
    picture_before = bool(board["picture"].Show)
    rig = camera.find_rig()
    pane0 = FBSystem().Renderer.GetCameraInPane(0)
    assert pane0 is not None and pane0.Name != rig["camera"].Name, "pane 0 already shows %s" % (pane0 and pane0.Name)
    lines = view.set_first_person_view(cfg, True)
    assert not [l for l in lines if l.startswith("WARNING")], lines
    assert not any(_shows(hide).values()) and not board["root"].Show and not board["picture"].Show, lines
    assert not board["controls"]["jaw"].Show, "board controls still shown"
    assert abs(_shape_value(cfg) - 100.0) < 1e-6, _shape_value(cfg)
    st = view.first_person_view_state(cfg)
    assert st.startswith("on"), st
    assert rig["ctrl"].PropertyList.Find(view.STATE_PROP) is not None, "state not on the camera rig's control"
    pane = FBSystem().Renderer.GetCameraInPane(0)
    assert not [l for l in lines if l.startswith("Viewer")] and pane is not None and pane.LongName == pane0.LongName, \
        "the view changed the viewer's camera: %s; pane %s" % (lines, pane and pane.Name)
    viewer = view.look_through_camera()
    pane = FBSystem().Renderer.GetCameraInPane(0)
    assert viewer.startswith("Viewer:") and pane is not None and pane.Name == rig["camera"].Name, \
        "%s; pane %s" % (viewer, pane and pane.Name)
    off = view.set_first_person_view(cfg, False)
    assert _shows(hide) == before and bool(board["picture"].Show) == picture_before and board["root"].Show, off
    assert abs(_shape_value(cfg)) < 1e-6 and view.first_person_view_state(cfg).startswith("off")
    view.set_first_person_view(cfg, True)
    view.set_first_person_view(cfg, True)
    assert not any(_shows(hide).values())
    view.set_first_person_view(cfg, False)
    assert _shows(hide) == before and board["root"].Show, "after ON twice + OFF: %s" % _shows(hide)
    again = view.set_first_person_view(cfg, False)
    assert _shows(hide) == before and "not on" in again[-1], again
    return "%s | %s | %s" % (lines[-1], viewer, off[-1])


def _g(m):
    mm = FBMatrix()
    m.GetMatrix(mm)
    return [float(mm[i]) for i in range(16)]


def _aim_err(box, cam, dist):
    """Distance between the box and the camera position + its look direction (local +X) x dist, in cm."""
    b, c = _g(box), _g(cam)
    want = [c[12 + k] + c[k] * dist for k in range(3)]
    return max(abs(b[12 + k] - want[k]) for k in range(3))


def _bbox_cm(box):
    """Size across (cm) of the box's local bounding box times its scale, per axis."""
    a, b = FBVector3d(), FBVector3d()
    box.GetBoundingBox(a, b)
    return [(b[k] - a[k]) * box.Scaling[k] for k in range(3)]


def _aim_count():
    return len([c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.PropertyList.Find(camera.AIM_TAG)])


def _mat_count():
    return len(FBSystem().Scene.Materials)


def r_aim_box(ctx):
    """The aim box: a mesh cube created hidden in front of the rest camera, follows the root, not camera_CTRL; shown only
    while ON; coloured by its own material; left out of an export; an older marker aim box is replaced; removed with the rig."""
    cfg = _rig_cfg(ctx)
    ab = cfg["camera"]["view"]["aim_box"]
    dist = float(ab["distance_cm"])
    no_rig = view.ensure_aim_box(cfg)
    assert no_rig == ["No camera rig: no aim box"] and not view.has_camera_rig(), no_rig
    mats0 = _mat_count()
    camera.ensure_camera_rig(cfg["camera"])
    assert view.has_camera_rig()
    cen0 = camera.census()
    first = view.ensure_aim_box(cfg)
    rig = camera.find_rig()
    box, cam, ctrl = rig["aim"], rig["camera"], rig["ctrl"]
    assert box is not None and "created" in first[0] and box.Name == ab["name"], first
    assert isinstance(box, FBModelCube), "aim box is a %s" % type(box).__name__
    assert box.Parent.LongName == rig["offset_parent"].LongName, "parent %s" % box.Parent.Name
    FBSystem().Scene.Evaluate()
    assert not box.Show and not box.Pickable and box.IsVisible, "Show %s Pickable %s IsVisible %s" % (
        box.Show, box.Pickable, box.IsVisible)
    across = _bbox_cm(box)
    assert max(abs(v - float(ab["size_cm"])) for v in across) < 0.1, "cube %s cm across, want %s" % (across, ab["size_cm"])
    mats = camera.aim_materials(box)
    assert len(mats) == 1 and _mat_count() == mats0 + 1, "materials %s" % [m.Name for m in mats]
    color = [float(c) for c in ab.get("color")][:3]
    assert max(abs(a - b) for a, b in zip(list(mats[0].Diffuse), color)) < 1e-6, list(mats[0].Diffuse)
    assert all(box.PropertyList.Find(n).IsLocked() for n in ("Lcl Translation", "Lcl Rotation", "Lcl Scaling")), "not locked"
    e0 = _aim_err(box, cam, dist)
    assert e0 < 0.01, "box %.4f cm off the camera's aim at rest" % e0
    bad = camera.unexpected_changes(cen0, camera.census(), camera.rig_long_names())
    assert not bad and box.LongName in camera.rig_long_names(), "census: %s" % bad
    again = view.ensure_aim_box(cfg)
    assert again == ["Aim box %s unchanged" % ab["name"]], again
    # camera_CTRL moved / turned: the box stays (it marks the REST aim)
    b0 = _g(box)[12:15]
    ctrl.SetVector(FBVector3d(4, -3, 6), FBModelTransformationType.kModelTranslation, False)
    ctrl.SetVector(FBVector3d(10, 25, -5), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    b1 = _g(box)[12:15]
    assert max(abs(a - b) for a, b in zip(b0, b1)) < 1e-6, "box moved with camera_CTRL: %s -> %s" % (b0, b1)
    assert _aim_err(box, cam, dist) > 1.0, "camera turned but still aims at the box"
    ctrl.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelTranslation, False)
    ctrl.SetVector(FBVector3d(0, 0, 0), FBModelTransformationType.kModelRotation, False)
    # the root moves: the box follows and still sits on the rest aim
    rc = face._find_any("root_CTRL")
    assert rc is not None, "no root_CTRL"
    rc.SetVector(FBVector3d(30, 0, 50), FBModelTransformationType.kModelTranslation, False)
    rc.SetVector(FBVector3d(0, 45, 0), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    b2 = _g(box)[12:15]
    moved = max(abs(a - b) for a, b in zip(b0, b2))
    e2 = _aim_err(box, cam, dist)
    assert moved > 40.0 and e2 < 0.01, "after the root moved: box moved %.2f cm, aim err %.4f" % (moved, e2)
    # shown only while the view is on
    on = view.set_first_person_view(cfg, True)
    assert box.Show and any(l.startswith("Aim box") for l in on), on
    off = view.set_first_person_view(cfg, False)
    assert not box.Show, off
    # no aim_box block: skipped
    cfg2 = dict(cfg, camera=dict(cfg["camera"], view={k: v for k, v in cfg["camera"]["view"].items() if k != "aim_box"}))
    assert view.ensure_aim_box(cfg2) == ["camera.view has no aim_box; no aim box"]
    # the exporter leaves the cube and its material out (it saves the joints only)
    from uebridge.export import ExportJob, export_take
    from fbx_read import read_fbx
    from uebridge import scene as sc
    take = FBSystem().CurrentTake.Name
    res = export_take(ExportJob(take_name=take, path=os.path.join(ctx.out_dir, "aim_export.fbx"), joints=sc.joints_of()))
    assert res.ok, res.error
    in_file = {n for v in read_fbx(res.path, matrices=False)["types"].values() for n in v["names"]}
    leaked = [n for n in in_file if ab["name"] in n or "Camera_1P" in n or "camera_CTRL" in n]
    assert not leaked, "exported: %s" % leaked
    removed = camera.remove_camera_rig()
    assert box_name_in(removed, ab["name"]) and _aim_count() == 0 and _mat_count() == mats0, (removed, _mat_count())
    # an older rig's marker aim box (shown) is replaced by the cube, shown; one tagged aim object afterwards
    camera.ensure_camera_rig(cfg["camera"])
    op = camera.find_rig()["offset_parent"]
    old = FBModelMarker(ab["name"])
    old.Parent = op
    old.Look = FBMarkerLook.kFBMarkerLookCube
    old.Show = True
    old.PropertyCreate(camera.AIM_TAG, FBPropertyType.kFBPT_charptr, "String", False, True, None).Data = "aim box"
    assert isinstance(camera.find_rig()["aim"], FBModelMarker), "test premise: an old marker aim box"
    mig = view.ensure_aim_box(cfg)
    new = camera.find_rig()["aim"]
    assert "replaced" in mig[0] and isinstance(new, FBModelCube) and _aim_count() == 1 and new.Show, (mig, new)
    assert new.Name == ab["name"] and new.Parent.LongName == op.LongName, new.LongName
    assert max(abs(v - float(ab["size_cm"])) for v in _bbox_cm(new)) < 0.1, _bbox_cm(new)
    assert view.ensure_aim_box(cfg) == ["Aim box %s unchanged" % ab["name"]], "after migration"
    # save + reopen: the cube comes back as a plain FBModel and is kept, not replaced (handles change: re-find)
    mats_saved = _mat_count()
    path = os.path.join(ctx.out_dir, "%s_aim.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path), "save failed"
    assert FBApplication().FileOpen(path, False), "reopen failed"
    mats_open = _mat_count()
    reload = view.ensure_aim_box(cfg)
    box = camera.find_rig()["aim"]
    assert reload == ["Aim box %s unchanged" % ab["name"]], "after reopen (%s): %s" % (type(box).__name__, reload)
    assert _aim_count() == 1 and box is not None and not isinstance(box, FBModelMarker), type(box).__name__
    assert max(abs(v - float(ab["size_cm"])) for v in _bbox_cm(box)) < 0.1, "after reopen: %s" % _bbox_cm(box)
    assert _mat_count() == mats_open and len(camera.aim_materials(box)) == 1, (mats_saved, mats_open, _mat_count())
    reopened = type(box).__name__
    removed2 = camera.remove_camera_rig()
    assert _aim_count() == 0 and _mat_count() == mats_open - 1, (removed2, mats_open, _mat_count())
    return "%s; %s cm across; rest err %.4f cm, after root move %.4f cm (moved %.1f cm); %s; reopened as %s: %s; " \
           "removed %s" % (first[0], [round(v, 3) for v in across], e0, e2, moved, mig[0], reopened, reload[0], removed2)


def box_name_in(names, short):
    return any(n.split(":")[-1] == short for n in names)


def r_save_reopen(ctx):
    """The view ON survives save + reopen (state on the mesh: no camera rig); OFF then restores."""
    cfg = _rig_cfg(ctx)
    hide = cfg["camera"]["view"]["hide"]
    before = _shows(hide)
    lines = view.set_first_person_view(cfg, True)
    assert any("No camera rig" in l for l in lines), lines
    path = os.path.join(ctx.out_dir, "%s.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path), "save failed"
    assert FBApplication().FileOpen(path, False), "reopen failed"
    st = view.first_person_view_state(cfg)
    assert st.startswith("on") and "head shape is at" not in st, st
    assert abs(_shape_value(cfg) - 100.0) < 1e-6 and not any(_shows(hide).values()), (_shape_value(cfg), _shows(hide))
    off = view.set_first_person_view(cfg, False)
    assert _shows(hide) == before and abs(_shape_value(cfg)) < 1e-6, off
    assert view.first_person_view_state(cfg).startswith("off"), view.first_person_view_state(cfg)
    return "reopened: %s; %s" % (st, off[-1])


def r_no_block(ctx):
    cfg = _rig_cfg(ctx)
    cfg["camera"] = {k: v for k, v in cfg["camera"].items() if k != "view"}
    st = view.first_person_view_state(cfg)
    assert st == "not set up: " + view.NO_VIEW, st
    try:
        view.set_first_person_view(cfg, True)
        raise AssertionError("ON without camera.view")
    except view.BridgeError as e:
        assert view.NO_VIEW in str(e), e
    return st


def all_tests() -> list:
    return [("new:View:HeadVertices", "new", p_head_vertices),
            ("rig:View:Shape", "rig", r_shape), ("rig:View:WithFace", "rig", r_with_face),
            ("rig:View:OnOff", "rig", r_on_off), ("rig:View:SaveReopen", "rig", r_save_reopen),
            ("rig:View:NoBlock", "rig", r_no_block), ("rig:View:AimBox", "rig", r_aim_box)]
