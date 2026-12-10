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
    lines = view.set_first_person_view(cfg, True)
    assert not [l for l in lines if l.startswith("WARNING")], lines
    assert not any(_shows(hide).values()) and not board["root"].Show and not board["picture"].Show, lines
    assert not board["controls"]["jaw"].Show, "board controls still shown"
    assert abs(_shape_value(cfg) - 100.0) < 1e-6, _shape_value(cfg)
    st = view.first_person_view_state(cfg)
    assert st.startswith("on"), st
    rig = camera.find_rig()
    assert rig["ctrl"].PropertyList.Find(view.STATE_PROP) is not None, "state not on the camera rig's control"
    viewer = [l for l in lines if l.startswith("Viewer")]
    pane = FBSystem().Renderer.GetCameraInPane(0)
    assert viewer and pane is not None and pane.Name == rig["camera"].Name, "%s; pane %s" % (viewer, pane and pane.Name)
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
    return "%s | %s | %s" % (lines[-2], viewer[0], off[-1])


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
            ("rig:View:NoBlock", "rig", r_no_block)]
