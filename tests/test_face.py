"""Face tests: spec / export values / preview weights (scene "new"), game shapes on the real rig copy ("rig").

Needs the project root (env UEB_PROJECT_ROOT, set by run_tests.ps1 -ProjectRoot) for the project config, the controls and
parts files and the game face meshes; rows SKIP-fail with a clear message without it.
"""
import math
import os

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import face  # noqa: E402
from uebridge import face_math as fm  # noqa: E402
from uebridge import project  # noqa: E402

TOL = 1e-9
BODY, BROW, EYE_L, EYE_R = "SM_Player_Body_01", "SM_Eyebrow_01", "SM_Eyes_01_L", "SM_Eyes_01_R"
COUNTS = {BODY: 21, BROW: 10, EYE_L: 9, EYE_R: 9}
PREVIEW = ("eyeLookX_", "eyeLookY_", "pupilSize_")


def _cfg() -> dict:
    root = os.environ.get("UEB_PROJECT_ROOT", "")
    assert root and os.path.isdir(root), "UEB_PROJECT_ROOT is not set to the project root (run_tests.ps1 -ProjectRoot)"
    return project.load_config(root)


def _spec():
    return fm.load_spec(_cfg())


def _near(got, want, label, tol=TOL):
    assert abs(got - want) <= tol, "%s = %.9f, want %.6f" % (label, got, want)


# MARK: Pure

def p_spec(ctx):
    s = _spec()
    names = [c["name"] for c in s["controls"]]
    assert len(names) == len(set(names)) and "jaw" in names and "look" in names, names
    assert s["ranges"]["jawX"] == (-1.0, 1.0) and s["ranges"]["jawOpen"] == (0.0, 1.0), s["ranges"]
    assert s["ranges"]["mouthSmile"] == (0.0, 1.0), "alias range"
    assert "jawOpenHalf" not in s["fine"] and "jawOpen" in s["fine"] and "eyeLookX_L" in s["fine"], s["fine"]
    assert s["aliases"]["mouthSmile"] == ["mouthSmile_L", "mouthSmile_R"], s["aliases"]
    assert fm.stage_keys(s, "jawOpen") == [("jawOpenHalf", 0.5), ("jawOpen", 1.0)]
    assert fm.stage_keys(s, "tongueOut") == [("tongueOut", 1.0)]
    jaw = [c for c in s["controls"] if c["name"] == "jaw"][0]
    assert fm.control_limits(jaw, 2.0) == ((-3.0, 3.0), (-3.0, 0.0)), fm.control_limits(jaw, 2.0)
    pupil = [c for c in s["controls"] if c["name"] == "pupil"][0]
    assert fm.control_limits(pupil, 2.0) == ((0.0, 0.0), (-2.0, 2.0)), fm.control_limits(pupil, 2.0)
    # validation
    bad = dict(_cfg())
    bad.pop("face")
    try:
        fm.load_spec(bad)
        raise AssertionError("no face block accepted")
    except fm.BridgeError as e:
        assert "no face block" in str(e), e
    return "%d controls, %d curves, %d fine" % (len(s["controls"]), len(s["ranges"]), len(s["fine"]))


def p_validation(ctx):
    import json
    cfg = _cfg()
    src = project.read_json(os.path.join(cfg["root"], cfg["face"]["controls"]))
    cases = {"unknown curve": ("y", {"pos": [["noSuchCurve", 1.0]], "neg": []}, "noSuchCurve"),
             "bad side": ("y", {"pos": ["jawOpen"], "neg": []}, "[[curve, number]"),
             "bad kind": ("kind", "3d", "unknown kind"),
             "duplicate": ("name", src["controls"][1]["name"], "Two face controls")}
    for label, (key, val, want) in cases.items():
        data = json.loads(json.dumps(src))
        data["controls"][0][key] = val
        path = os.path.join(ctx.out_dir, "face_controls_%s.json" % label.replace(" ", "_"))
        with open(path, "w") as f:
            json.dump(data, f)
        c = dict(cfg)
        c["face"] = dict(cfg["face"], controls=path)
        try:
            fm.load_spec(c)
            raise AssertionError("%s accepted" % label)
        except fm.BridgeError as e:
            assert want in str(e), "%s: %s" % (label, e)
    return "%d bad files refused" % len(cases)


def p_values(ctx):
    s = _spec()
    v = fm.curve_values(s, {"jaw": (-0.5, -1.0)})
    _near(v["jawOpen"], 1.0, "jawOpen")
    _near(v["jawX"], 0.5, "jawX")
    assert set(v) == set(s["ranges"]) | {e["name"] for e in s["extra_curves"]}, "not every curve returned"
    v = fm.curve_values(s, {"smile": (0.0, 1.0), "corner_L": (0.0, 1.0)})
    _near(v["mouthSmile"], 1.0, "mouthSmile")
    _near(v["mouthSmile_L"], 1.0, "mouthSmile_L")
    _near(v["mouthSmile_R"], 0.0, "mouthSmile_R")
    v = fm.curve_values(s, {"look": (-1.0, 0.0)})
    _near(v["eyeLookX_L"], 1.0, "eyeLookX_L")
    _near(v["eyeLookX_R"], 1.0, "eyeLookX_R")
    v = fm.curve_values(s, {"lids": (0.0, -0.5)}, {"eyeBlink_L": 0.25, "tongueOut": 3.0})
    _near(v["eyeBlink_L"], 0.75, "eyeBlink_L (board + fine)")
    _near(v["eyeBlink_R"], 0.5, "eyeBlink_R")
    _near(v["tongueOut"], 1.0, "tongueOut clamp")
    v = fm.curve_values(s, {"jaw_fwd": (0.0, -1.0)}, {"jawForward": -0.7})
    _near(v["jawForward"], -1.0, "jawForward clamp at -1")
    return "ok"


def p_weights(ctx):
    s = _spec()
    for x, half, full in ((0.25, 0.5, 0.0), (0.5, 1.0, 0.0), (0.75, 0.5, 0.5), (1.0, 0.0, 1.0)):
        w = fm.shape_weights(s, {"jawOpen": x}, ["jawOpen", "jawOpenHalf", "jawX"])
        _near(w["jawOpenHalf"], half, "jawOpenHalf @%.2f" % x)
        _near(w["jawOpen"], full, "jawOpen @%.2f" % x)
    w = fm.shape_weights(s, {"jawOpen": 0.75}, ["jawOpen"])
    assert w == {"jawOpen": 0.75}, w
    w = fm.shape_weights(s, {"mouthSmile": 0.5, "mouthSmile_L": 0.3}, ["mouthSmile_L", "mouthSmile_R"])
    _near(w["mouthSmile_L"], 0.8, "mouthSmile_L")
    _near(w["mouthSmile_R"], 0.5, "mouthSmile_R")
    w = fm.shape_weights(s, {"mouthSmile": 0.5, "mouthSmile_L": 0.8}, ["mouthSmile_L"])
    _near(w["mouthSmile_L"], 1.0, "mouthSmile_L clamp")
    w = fm.shape_weights(s, {"eyeLookX_L": -0.4, "pupilSize_L": 0.6, "eyeBlink_L": 0.3},
                         ["eyeLookX_L", "pupilSize_L", "eyeBlink_L"])
    assert w == {"eyeLookX_L": -0.4, "pupilSize_L": 0.6, "eyeBlink_L": 0.3}, w
    return "ok"


# MARK: Export (pure)

def p_extra_curves(ctx):
    import json
    s = _spec()
    ex = {e["name"]: e for e in s["extra_curves"]}
    assert "faceLookAlpha" in ex and ex["faceLookAlpha"]["range"] == (0.0, 1.0), s["extra_curves"]
    assert "eyeLookX_L" in ex["faceLookAlpha"]["auto_one_when"], ex
    assert "faceLookAlpha" not in s["fine"] and "faceLookAlpha" not in s["ranges"], "extra curve leaked into fine / ranges"
    _near(fm.curve_values(s, {}, {"faceLookAlpha": 2.0})["faceLookAlpha"], 1.0, "faceLookAlpha clamp")
    cfg = _cfg()
    src = project.read_json(os.path.join(cfg["root"], cfg["face"]["controls"]))
    cases = {"bad auto": ({"name": "faceLookAlpha", "range": [0, 1], "auto_one_when": ["noSuchCurve"]}, "noSuchCurve"),
             "bad range": ({"name": "faceLookAlpha", "range": [1], "auto_one_when": []}, "range"),
             "clash": ({"name": "jawOpen", "range": [0, 1]}, "already a curve")}
    for label, (entry, want) in cases.items():
        data = json.loads(json.dumps(src))
        data["extra_curves"] = [entry]
        path = os.path.join(ctx.out_dir, "face_controls_%s.json" % label.replace(" ", "_"))
        with open(path, "w") as f:
            json.dump(data, f)
        try:
            fm.load_spec(dict(cfg, face=dict(cfg["face"], controls=path)))
            raise AssertionError("%s accepted" % label)
        except fm.BridgeError as e:
            assert want in str(e), "%s: %s" % (label, e)
    data = json.loads(json.dumps(src))
    data.pop("extra_curves")
    path = os.path.join(ctx.out_dir, "face_controls_no_extra.json")
    with open(path, "w") as f:
        json.dump(data, f)
    assert fm.load_spec(dict(cfg, face=dict(cfg["face"], controls=path)))["extra_curves"] == [], "missing key"
    return "%d extra curves; %d bad files refused" % (len(ex), len(cases))


def p_export_curves(ctx):
    s = _spec()
    tol = 1e-4
    jaw = [fm.curve_values(s, {"jaw": (0.0, -f / 10.0)}) for f in range(11)]
    out = fm.export_curves(s, jaw, tol)
    assert list(out) == ["jawOpen"], "zero curves kept: %s" % sorted(out)
    assert all(abs(v - f / 10.0) < 1e-9 for f, v in enumerate(out["jawOpen"])), out["jawOpen"]
    edge = [fm.curve_values(s, {}, {"jawX": 1e-4, "jawForward": 1.5e-4})] * 3
    out = fm.export_curves(s, edge, tol)
    assert set(out) == {"jawForward"}, "tolerance edge: %s" % sorted(out)
    look = [fm.curve_values(s, {"look": (-0.5, 0.0)})] * 4
    out = fm.export_curves(s, look, tol)
    assert set(out) == {"eyeLookX_L", "eyeLookX_R", "faceLookAlpha"}, sorted(out)
    assert out["faceLookAlpha"] == [1.0] * 4, out["faceLookAlpha"]
    keyed = [fm.curve_values(s, {"look": (-0.5, 0.0)}, {"faceLookAlpha": a}) for a in (0.0, 0.25, 0.5)]
    out = fm.export_curves(s, keyed, tol)
    assert out["faceLookAlpha"] == [0.0, 0.25, 0.5], out["faceLookAlpha"]
    only = [fm.curve_values(s, {}, {"faceLookAlpha": 0.5})] * 2
    assert fm.export_curves(s, only, tol) == {"faceLookAlpha": [0.5, 0.5]}, "keyed alpha alone"
    smile = [fm.curve_values(s, {"smile": (0.0, 1.0)})] * 2
    assert set(fm.export_curves(s, smile, tol)) == {"mouthSmile"}, "alias not under its own name"
    assert fm.export_curves(s, [], tol) == {}
    return "ok"


# MARK: Rig

def _model(name):
    return face._find_mesh(name)


def _counts():
    return {n: _model(n).Geometry.ShapeGetCount() for n in COUNTS}


def r_update(ctx):
    cfg = _cfg()
    st0 = face.shapes_status(cfg)
    assert all("no shapes yet" in l for l in st0), st0
    lines = face.update_shapes(cfg)
    warn = [l for l in lines if l.startswith("WARNING")]
    assert not warn, "\n".join(lines)
    got = _counts()
    assert got == COUNTS, "shape counts %s, want %s\n%s" % (got, COUNTS, "\n".join(lines))
    for side, name in (("L", EYE_L), ("R", EYE_R)):
        names = face._shape_names(_model(name))
        assert all(p + side in names for p in PREVIEW), names
    for n in COUNTS:
        m = _model(n)
        for s in face._shape_names(m):
            p = m.PropertyList.Find(s)
            assert p is not None and p.IsAnimatable() and p.IsAnimated(), "%s.%s property %s" % (n, s, p)
    for n, show in ((BROW, True), (EYE_L, True), (EYE_R, True), ("SM_Player_Mouth_01", False),
                    ("SM_Player_Teeth_Tongue_01", False)):
        assert bool(face._find_any(n).Show) == show, "%s Show != %s" % (n, show)
    names1 = {n: face._shape_names(_model(n)) for n in COUNTS}
    lines2 = face.update_shapes(cfg)
    assert _counts() == COUNTS and {n: face._shape_names(_model(n)) for n in COUNTS} == names1, "second run differs"
    for n in COUNTS:
        assert "%s: same %d shapes as before" % (n, COUNTS[n]) in lines2, "\n".join(lines2)
    st = face.shapes_status(cfg)
    assert all("up to date" in l for l in st), st
    return "; ".join(l for l in lines if "vertices matched" in l or "pupil" in l)


def r_save_reopen(ctx):
    cfg = _cfg()
    face.update_shapes(cfg)
    path = os.path.join(ctx.out_dir, "%s.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path), "save failed"
    assert FBApplication().FileOpen(path, False), "reopen failed"
    assert _counts() == COUNTS, "after reopen %s" % _counts()
    animated = 0
    for n in COUNTS:
        m = _model(n)
        for s in face._shape_names(m):
            p = m.PropertyList.Find(s)
            assert p is not None and p.IsAnimatable(), "%s.%s missing after reopen" % (n, s)
            assert abs(p.GetMax() - 100.0) < 1e-6, "%s.%s max %s" % (n, s, p.GetMax())
            animated += bool(p.IsAnimated())
    st = face.shapes_status(cfg)
    assert all("up to date" in l for l in st), st

    # Shape data read back from the saved file (ShapeGetDiffPointAsList does not work headless).
    saved = {m["node"]: m for m in face.read_fbx_meshes(path)}
    mesh_dir = os.path.join(cfg["root"], cfg["face"]["mesh_dir"])
    game = face.read_game_mesh(os.path.join(mesh_dir, "MC_Skinned.fbx"))
    body = saved[BODY]["shapes"]

    def largest(deltas):
        return max(deltas.values(), key=lambda d: d[0] ** 2 + d[1] ** 2 + d[2] ** 2)

    def length(d):
        return math.sqrt(d[0] ** 2 + d[1] ** 2 + d[2] ** 2)

    assert sorted(body) == sorted(game["shapes"]), "body shapes %s" % sorted(body)
    for s in body:
        a, b = length(largest(body[s])), length(largest(game["shapes"][s]))
        assert abs(a - b) <= 1e-3, "%s largest delta %.4f, game %.4f" % (s, a, b)
    jo = length(largest(body["jawOpen"]))
    assert abs(jo - 4.015) <= 1e-3, "jawOpen largest delta %.4f" % jo
    jx = largest(body["jawX"])
    assert jx[0] < 0 and abs(jx[0]) > max(abs(jx[1]), abs(jx[2])), "jawX largest delta %s does not point to -X" % (jx,)
    pp = [p for p in cfg["face"]["pupil_preview"] if p["side"] == "L"][0]
    lx = saved[EYE_L]["shapes"]["eyeLookX_L"]
    assert lx and all(d[0] < 0 and abs(length(d) - pp["travel_cm"]) < 1e-4 for d in lx.values()), "eyeLookX_L deltas"
    ly = largest(saved[EYE_L]["shapes"]["eyeLookY_L"])
    assert ly[1] > 0.9 * pp["travel_cm"], "eyeLookY_L does not point up: %s" % (ly,)
    return "reopened: %d shapes, %d of them still animated; jawOpen %.4f cm, jawX %s, %d pupil vertices" % (
        sum(COUNTS.values()), animated, jo, tuple(round(x, 3) for x in jx), len(lx))


# MARK: Board (pure)

def p_board_maths(ctx):
    s = _spec()
    ctl = {c["name"]: c for c in s["controls"]}
    dr = float(s["board"]["default_range"])
    assert fm.control_limits(ctl["brows"], dr) == ((-2.0, 2.0), (-2.0, 2.0)), fm.control_limits(ctl["brows"], dr)
    assert fm.control_limits(ctl["squint"], dr) == ((0.0, 0.0), (0.0, 2.0)), fm.control_limits(ctl["squint"], dr)
    assert fm.control_value(ctl["squint"], dr, 1.0, -1.5) == (0.0, 0.0), "one-way slider below rest"
    assert fm.control_value(ctl["jaw"], dr, -4.5, -1.5) == (-1.0, -0.5), fm.control_value(ctl["jaw"], dr, -4.5, -1.5)
    ext = fm.board_extent(s)
    # The layout is the project's to change: the extent must be the tight box around every control's travel area.
    areas = [fm.control_area(c, dr) for c in s["controls"]]
    want = (min(a[0] for a in areas), max(a[1] for a in areas), min(a[2] for a in areas), max(a[3] for a in areas))
    assert all(abs(a - b) < 1e-9 for a, b in zip(ext, want)), "extent %s, want %s" % (ext, want)
    lay = fm.picture_layout(s)
    m = float(s["board"]["margin_cm"])
    half_w, half_h = max(abs(want[0]), abs(want[1])), max(abs(want[2]), abs(want[3]))
    assert abs(lay["width_cm"] - 2 * (half_w + m)) < 0.05 and abs(lay["height_cm"] - 2 * (half_h + m)) < 0.05, lay
    path = os.path.join(ctx.out_dir, "board.png")
    w, h = face.paint_board(s, path)
    assert (w, h) == (lay["width_px"], lay["height_px"]), (w, h, lay)
    from PySide6 import QtGui
    img = QtGui.QImage(path)
    assert not img.isNull() and (img.width(), img.height()) == (w, h), "PNG %s x %s" % (img.width(), img.height())
    return "extent %s, picture %d x %d px (%s)" % (ext, w, h, path)


# MARK: Board (rig)

def _rig_cfg(ctx) -> dict:
    """The project config with its controls file copied to the test's output folder, so the picture is written there."""
    import shutil
    cfg = _cfg()
    src = os.path.join(cfg["root"], cfg["face"]["controls"])
    dst = os.path.join(ctx.out_dir, "%s_controls" % ctx.test_id, os.path.basename(src))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(src, dst)
    cfg = dict(cfg)
    cfg["face"] = dict(cfg["face"], controls=dst)
    return cfg


def _glob(m):
    x = FBMatrix()
    m.GetMatrix(x)
    return [float(x[i]) for i in range(16)]


def _xform(fb, p):
    return [fb[r] * p[0] + fb[4 + r] * p[1] + fb[8 + r] * p[2] + fb[12 + r] for r in range(3)]


def _settle():
    """Evaluate another frame and back. CRITICAL: a property that became animated in this session returns its old value
    on the first read after an evaluation; read, settle, read again."""
    f = FBSystem().LocalTime.GetFrame()
    for g in (f + 1, f):
        FBPlayerControl().Goto(FBTime(0, 0, 0, g))
        FBSystem().Scene.Evaluate()


def _set_state(spec, parts, xy, fine):
    dr = float(spec["board"]["default_range"])
    for c in spec["controls"]:
        x, y = xy.get(c["name"], (0.0, 0.0))
        r = fm.control_range(c, dr)
        parts["controls"][c["name"]].Translation = FBVector3d(x * r, y * r, 0.0)
    for name in spec["fine"]:
        p = parts["ctrl"].PropertyList.Find(name)
        p.Data = float(fine.get(name, 0.0))


def _check_state(spec, cfg, label, xy, fine=None, want=None):
    """Every shape property on every shaped mesh == face_math.shape_weights(curve_values(xy, fine)) * 100."""
    parts = face.find_face_rig()
    _set_state(spec, parts, xy, fine or {})
    meshes = face._shaped_meshes(cfg, "")
    for m in meshes:
        for s in face._shape_names(m):
            float(m.PropertyList.Find(s).Data)
    _settle()
    got_xy, got_fine = face.read_controls(spec)
    for name, v in xy.items():
        assert all(abs(a - b) < 1e-6 for a, b in zip(got_xy[name], v)), "%s: read_controls %s, set %s" % (
            label, got_xy[name], v)
    values = fm.curve_values(spec, got_xy, got_fine)
    bad, checked, seen = [], 0, {}
    for m in meshes:
        names = face._shape_names(m)
        exp = fm.shape_weights(spec, values, names)
        for s in names:
            g = float(m.PropertyList.Find(s).Data)
            seen["%s.%s" % (m.Name, s)] = g
            checked += 1
            if abs(g - exp[s] * 100.0) > 0.01:
                bad.append("%s.%s = %.4f, want %.4f" % (m.Name, s, g, exp[s] * 100.0))
    assert not bad, "%s: %d of %d wrong: %s" % (label, len(bad), checked, "; ".join(bad[:12]))
    for key, v in (want or {}).items():
        assert abs(seen[key] - v) <= 0.01, "%s: %s = %.4f, want %.4f" % (label, key, seen[key], v)
    return checked


STATES = [
    ("rest", {}, {}, {"%s.jawOpen" % BODY: 0.0}),
    ("jaw down + half left", {"jaw": (-0.5, -1.0)}, {}, {"%s.jawOpen" % BODY: 100.0, "%s.jawX" % BODY: 50.0}),
    ("jaw quarter", {"jaw": (0.0, -0.25)}, {}, {"%s.jawOpenHalf" % BODY: 50.0, "%s.jawOpen" % BODY: 0.0}),
    ("smile + corner_L", {"smile": (0.0, 0.5), "corner_L": (0.0, 0.3)}, {}, {}),
    ("look left + up", {"look": (-1.0, 1.0)}, {}, {"%s.eyeLookX_L" % EYE_L: 100.0, "%s.eyeLookY_R" % EYE_R: 100.0}),
    ("brows down", {"brows": (0.0, -1.0)}, {}, {"%s.browUpDown_L" % BODY: -100.0, "%s.browUpDown_L" % BROW: -100.0}),
    ("lids down + fine blink", {"lids": (0.0, -1.0)}, {"eyeBlink_L": 0.5}, {}),
    ("fine jawForward", {}, {"jawForward": -0.4}, {}),
]


def r_board(ctx):
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    rep = face.ensure_face_rig(cfg)
    assert not [l for l in rep["shapes"] + rep["notes"] if l.startswith("WARNING")], rep
    p = face.find_face_rig()
    b = spec["board"]
    assert p is not None and p["relation"] is not None and p["picture"] is not None and p["ctrl"] is not None, p
    assert set(p["controls"]) == {c["name"] for c in spec["controls"]}, sorted(p["controls"])
    assert p["root"].Parent is p["follow"] or p["root"].Parent.LongName == p["follow"].LongName, "root parent"
    assert p["ctrl"].Parent.LongName == p["root"].LongName and p["picture"].Parent.LongName == p["root"].LongName
    assert not p["picture"].PropertyList.Find("Pickable").Data, "picture pickable"
    head, orient = face._find_any(b["follow_joint"]), face._find_any(b["orient_joint"])
    rg, og, hg = _glob(p["root"]), _glob(orient), _glob(head)
    s = float(b["scale"])
    for i in range(3):  # board rotation = orient joint's, scaled
        for r in range(3):
            assert abs(rg[4 * i + r] - s * og[4 * i + r]) < 1e-5, "board axes %s vs orient %s" % (rg[:12], og[:12])
    want_root = [hg[12 + r] + sum(og[4 * i + r] * b["offset_cm"][i] for i in range(3)) for r in range(3)]
    assert max(abs(a - c) for a, c in zip(rg[12:15], want_root)) < 0.01, "root at %s, want %s" % (rg[12:15], want_root)
    dr = float(b["default_range"])
    for c in spec["controls"]:
        mk = p["controls"][c["name"]]
        assert mk.Parent.Parent.LongName == p["root"].LongName, "%s parent chain" % c["name"]
        want = _xform(rg, (c["pos"][0], c["pos"][1], 0.0))
        got = _glob(mk)[12:15]
        assert max(abs(a - w) for a, w in zip(got, want)) < 0.01, "%s at %s, want %s" % (c["name"], got, want)
        (xl, xh), (yl, yh) = fm.control_limits(c, dr)
        lim = {k: mk.PropertyList.Find(k).Data for k in ("TranslationActive", "TranslationMin", "TranslationMax",
                                                         "TranslationMinX", "TranslationMaxY", "TranslationMaxZ")}
        assert lim["TranslationActive"] and lim["TranslationMinX"] and lim["TranslationMaxY"] and \
            lim["TranslationMaxZ"] and list(lim["TranslationMin"]) == [xl, yl, 0.0] and \
            list(lim["TranslationMax"]) == [xh, yh, 0.0], "%s limits %s" % (c["name"], lim)
        tr = mk.PropertyList.Find("Lcl Translation")
        assert tr.IsMemberLocked(2) and mk.PropertyList.Find("Lcl Rotation").IsLocked(), "%s locks" % c["name"]
    for name in spec["fine"]:
        fp = p["ctrl"].PropertyList.Find(name)
        assert fp is not None and fp.IsAnimated() and (fp.GetMin(), fp.GetMax()) == spec["ranges"][name], name
    # second run: nothing created, controls' translation and keys untouched
    jaw = p["controls"]["jaw"]
    jaw.Translation = FBVector3d(-1.0, -2.0, 0.0)
    jaw.Translation.SetAnimated(True)
    jaw.Translation.GetAnimationNode().Nodes[1].FCurve.KeyAdd(FBTime(0, 0, 0, 3), -2.5)
    rep2 = face.ensure_face_rig(cfg)
    assert not rep2["created"] and not rep2["updated"], "second run: created %s updated %s" % (rep2["created"],
                                                                                            rep2["updated"])
    jaw = face.find_face_rig()["controls"]["jaw"]
    keys = jaw.Translation.GetAnimationNode().Nodes[1].FCurve.Keys
    assert len(keys) == 1 and abs(keys[0].Value + 2.5) < 1e-9, "jaw keys changed"
    assert abs(jaw.Translation[0] + 1.0) < 1e-9, "jaw translation changed: %s" % list(jaw.Translation)
    # follows the character: move + turn root_CTRL (Scene.Evaluate only: a Goto would replay its keys)
    p = face.find_face_rig()
    rc = face._find_any("root_CTRL")
    assert rc is not None, "no root_CTRL in the rig"
    r0 = _glob(p["root"])[12:15]
    rc.SetVector(FBVector3d(30, 0, 50), FBModelTransformationType.kModelTranslation, False)
    rc.SetVector(FBVector3d(0, 90, 0), FBModelTransformationType.kModelRotation, False)
    FBSystem().Scene.Evaluate()
    rg, og, hg = _glob(p["root"]), _glob(orient), _glob(head)
    want_root = [hg[12 + r] + sum(og[4 * i + r] * b["offset_cm"][i] for i in range(3)) for r in range(3)]
    err = max(abs(a - c) for a, c in zip(rg[12:15], want_root))
    rerr = max(abs(rg[k] - s * og[k]) for k in (0, 1, 2, 4, 5, 6, 8, 9, 10))
    moved = sum((a - c) ** 2 for a, c in zip(rg[12:15], r0)) ** 0.5
    assert moved > 40.0 and err < 0.01 and rerr < 1e-5, "after turning: moved %.2f, pos err %.4f, rot err %.2e" % (
        moved, err, rerr)
    mk = p["controls"]["brows"]
    want = _xform(rg, (spec["controls"][1]["pos"][0], spec["controls"][1]["pos"][1], 0.0))
    assert max(abs(a - w) for a, w in zip(_glob(mk)[12:15], want)) < 0.01, "brows after turning"
    return "; ".join(l for l in rep["notes"] if "boxes" in l or "took" in l) + "; second run %s" % rep2["notes"][-1]


def r_preview(ctx):
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    face.ensure_face_rig(cfg)
    n = 0
    for label, xy, fine, want in STATES:
        n = _check_state(spec, cfg, label, xy, fine, want)
    return "%d states x %d shape properties match shape_weights" % (len(STATES), n)


def r_board_save_reopen(ctx):
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    face.ensure_face_rig(cfg)
    path = os.path.join(ctx.out_dir, "%s.fbx" % ctx.test_id)
    assert FBApplication().FileSave(path), "save failed"
    assert FBApplication().FileOpen(path, False), "reopen failed"
    p = face.find_face_rig()
    assert p is not None and p["relation"] is not None and len(p["controls"]) == len(spec["controls"]), p
    assert p["position"] is not None and p["rotation"] is not None and p["picture"] is not None, p
    _check_state(spec, cfg, "after reopen: lids + fine", {"lids": (0.0, -1.0), "smile": (0.0, 0.5)}, {"eyeBlink_L": 0.5})
    _check_state(spec, cfg, "after reopen: jaw quarter", {"jaw": (0.0, -0.25)}, {},
                 {"%s.jawOpenHalf" % BODY: 50.0})
    return "reopened: relation drives the shapes, %d controls found" % len(p["controls"])


def r_board_remove(ctx):
    cfg = _rig_cfg(ctx)
    face.ensure_face_rig(cfg)
    removed = face.remove_face_rig()
    assert face.find_face_rig() is None, "board still found"
    names = {c.Name for c in FBSystem().Scene.Constraints}
    assert not [x for x in names if x.startswith("face_board")], names
    assert _counts() == COUNTS, "shapes changed: %s" % _counts()
    rep = face.ensure_face_rig(cfg)
    assert face.find_face_rig()["relation"] is not None and "face_jaw_CTRL" in rep["created"], rep["created"]
    return "removed %d objects; rebuilt" % len(removed)


# MARK: Export (rig)

def _key_linear(prop, axis, frames_values):
    prop.SetAnimated(True)
    node = prop.GetAnimationNode()
    fc = node.Nodes[axis].FCurve if axis is not None else node.FCurve
    for f, v in frames_values:
        k = fc.KeyAdd(FBTime(0, 0, 0, f), float(v))
        fc.Keys[k].Interpolation = FBInterpolation.kFBInterpolationLinear


def _key_jaw_and_look(spec):
    """jaw down 0 -> full over frames 0..10 (linear), look fully to the viewer's left on every frame."""
    p = face.find_face_rig()
    rng = {c["name"]: fm.control_range(c, float(spec["board"]["default_range"])) for c in spec["controls"]}
    _key_linear(p["controls"]["jaw"].Translation, 1, [(0, 0.0), (10, -rng["jaw"])])
    _key_linear(p["controls"]["look"].Translation, 0, [(0, -rng["look"]), (10, -rng["look"])])
    want_look = fm.curve_values(spec, {"look": (-1.0, 0.0)})
    return {"jawOpen": [f / 10.0 for f in range(11)], "eyeLookX_L": [want_look["eyeLookX_L"]] * 11,
            "eyeLookX_R": [want_look["eyeLookX_R"]] * 11, "faceLookAlpha": [1.0] * 11}


def _same_curves(got, want, label, tol=1e-5):
    assert set(got) == set(want), "%s: curves %s, want %s" % (label, sorted(got), sorted(want))
    for k, vals in want.items():
        assert len(got[k]) == len(vals) and max(abs(a - b) for a, b in zip(got[k], vals)) < tol, \
            "%s: %s = %s, want %s" % (label, k, [round(v, 4) for v in got[k]], vals)


def r_export_curves(ctx):
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    assert face.curves_for_export(cfg, 0, 10) == {}, "curves without a board"
    face.ensure_face_rig(cfg)
    smile = face.find_face_rig()["controls"]["smile"]
    smile.Translation = FBVector3d(0.0, 1.5, 0.0)  # moved, never keyed: not exported, but named in the note
    FBSystem().Scene.Evaluate()
    notes = []
    assert face.curves_for_export(cfg, 0, 10, notes=notes) == {}, "curves with nothing keyed"
    assert len(notes) == 1 and "1 control(s)" in notes[0] and "(smile)" in notes[0], "nothing keyed: %s" % notes
    want = _key_jaw_and_look(spec)
    assert abs(want["eyeLookX_L"][0] - 1.0) < 1e-9, "config sign: look to the viewer's left = eyeLookX +1"
    FBPlayerControl().Goto(FBTime(0, 0, 0, 5))
    FBSystem().Scene.Evaluate()
    notes = []
    got = face.curves_for_export(cfg, 0, 10, notes=notes)
    _same_curves(got, want, "curves_for_export")
    assert len(notes) == 1 and "1 control(s)" in notes[0] and "(smile)" in notes[0], "with keys: %s" % notes
    assert FBSystem().LocalTime.GetFrame() == 5, "current frame not restored: %d" % FBSystem().LocalTime.GetFrame()
    note = notes[0]
    smile.Translation = FBVector3d(0.0, 0.0, 0.0)  # clean take: no note
    FBSystem().Scene.Evaluate()
    notes = []
    _same_curves(face.curves_for_export(cfg, 0, 10, notes=notes), want, "clean take")
    assert notes == [], "clean take: %s" % notes
    return "curves %s; jawOpen %s; note '%s'" % (sorted(got), [round(v, 2) for v in got["jawOpen"]], note[:40])


def r_layers(ctx):
    """Export and reset with an UPPER layer current: keys are read / written on the base layer, no curve is created on
    the upper layer (a read there would create one), and the animator's layer stays current."""
    cfg = _rig_cfg(ctx)
    spec = fm.load_spec(cfg)
    face.ensure_face_rig(cfg)
    take = FBSystem().CurrentTake
    take.SetCurrentLayer(0)
    jaw_spec = [c for c in spec["controls"] if c["name"] == "jaw"][0]
    rng = fm.control_range(jaw_spec, float(spec["board"]["default_range"]))
    _key_linear(face.find_face_rig()["controls"]["jaw"].Translation, 1, [(0, 0.0), (10, -rng)])
    take.CreateNewLayer()
    take.SetCurrentLayer(take.GetLayerCount() - 1)
    layer = take.GetCurrentLayer()
    assert layer >= 1, "upper layer not current: %d of %d" % (layer, take.GetLayerCount())
    want = {"jawOpen": [f / 10.0 for f in range(11)]}
    _same_curves(face.curves_for_export(cfg, 0, 10), want, "first export, layer %d current" % layer)
    assert take.GetCurrentLayer() == layer, "current layer after export: %d" % take.GetCurrentLayer()
    _same_curves(face.curves_for_export(cfg, 0, 10), want, "second export")
    FBPlayerControl().Goto(FBTime(0, 0, 0, 5))
    FBSystem().Scene.Evaluate()
    changed = face.reset_controls()
    assert take.GetCurrentLayer() == layer, "current layer after reset: %d" % take.GetCurrentLayer()
    assert [c for c in changed if "face_jaw_CTRL" in c and "(keyed)" in c], "reset: %s" % changed
    FBPlayerControl().Goto(FBTime(0, 0, 0, 4))
    FBPlayerControl().Goto(FBTime(0, 0, 0, 5))
    FBSystem().Scene.Evaluate()
    xy, _ = face.read_controls(spec)
    assert max(abs(v) for v in xy["jaw"]) < 1e-6, "jaw after reset at frame 5: %s" % (xy["jaw"],)
    return "layer %d of %d current; jawOpen %s; reset %s" % (
        layer, take.GetLayerCount(), want["jawOpen"][:3], changed)


def _face_project(ctx) -> str:
    """A fake project (test_batch.make_project) whose config's face block points at the real face files (absolute)."""
    import json
    from test_batch import make_project
    real = _cfg()
    root = make_project(ctx)
    path = os.path.join(root, "Tools", "motionbuilder", "uebridge_project.json")
    data = project.read_json(path)
    data["face"] = dict(data["face"], controls=_rig_cfg(ctx)["face"]["controls"],
                        parts_json=os.path.join(real["root"], real["face"]["parts_json"]),
                        mesh_dir=os.path.join(real["root"], real["face"]["mesh_dir"]))
    with open(path, "w") as f:
        json.dump(data, f, indent=1)
    return root


def r_export_end_to_end(ctx):
    import json
    from test_batch import copy_take, open_in_project
    from uebridge import scene as sc
    from uebridge import scenefile as sf
    from uebridge.fbxfile import read_fbx
    from uebridge.ui import model as um
    root = _face_project(ctx)
    scene = open_in_project(ctx, root)
    FBPlayerControl().SetTransportFps(FBTimeMode.kFBTimeMode30Frames)  # the rig file is 24 fps, the project 30
    data = sf.load(scene)
    data["default_game_path"] = "/Game/Test/Face"
    sf.save(scene, data)
    cur = FBSystem().CurrentTake.Name
    copy_take(cur, "FaceTake", (0, 10))
    copy_take(cur, "NoFace", (0, 10))
    model = um.BridgeModel()
    model.reload()
    assert not model.error, model.error
    assert model.has_face_block(), "fake project has no face block"
    lines = model.ensure_face()
    assert lines[0].ok and lines[0].text.startswith("Face done"), [l.text for l in lines]
    FBSystem().CurrentTake = sc.find_take("FaceTake")
    want = _key_jaw_and_look(fm.load_spec(model.cfg))
    # smile posed in NoFace only, keyed in no take (an un-keyed value is per take): the note reaches the result line of a
    # take without face curves; not the look, which NoFace shows from FaceTake's keys
    FBSystem().CurrentTake = sc.find_take("NoFace")
    face.find_face_rig()["controls"]["smile"].Translation = FBVector3d(0.0, 1.5, 0.0)
    FBSystem().Scene.Evaluate()
    FBSystem().CurrentTake = sc.find_take("FaceTake")
    res = model.export(["FaceTake", "NoFace"], queue=False)
    by = {l.take: l for l in res}
    assert by["FaceTake"].ok and by["NoFace"].ok, [l.text for l in res]
    assert "face: 4 curves (" in by["FaceTake"].text and "WARNING" not in by["FaceTake"].text, by["FaceTake"].text
    assert "curves (" not in by["NoFace"].text, by["NoFace"].text
    assert "WARNING: face: 1 control(s) are off" in by["NoFace"].text and "(smile)" in by["NoFace"].text, by["NoFace"].text
    top = sc.joints_of()[0].LongName
    for take, curves in (("FaceTake", want), ("NoFace", {})):
        fbx = by[take].fbx
        side = json.load(open(fbx + ".json", encoding="utf-8"))
        assert sorted(side["curves"]) == sorted(curves), "%s sidecar curves %s" % (take, side["curves"])
        props = {p["name"]: p["values"] for p in read_fbx(fbx, matrices=False)["user_props"].get(top, [])}
        got = {k: v for k, v in props.items() if k in fm.load_spec(model.cfg)["ranges"] or k == "faceLookAlpha"}
        _same_curves(got, curves, "%s file" % take, tol=1e-4)
    return by["FaceTake"].text[-90:]


# MARK: Test table

def all_tests() -> list:
    return [("new:Face:Spec", "new", p_spec), ("new:Face:Validation", "new", p_validation),
            ("new:Face:ExtraCurves", "new", p_extra_curves), ("new:Face:ExportCurves", "new", p_export_curves),
            ("new:Face:Values", "new", p_values), ("new:Face:Weights", "new", p_weights),
            ("new:Face:BoardMaths", "new", p_board_maths),
            ("rig:Face:Update", "rig", r_update), ("rig:Face:SaveReopen", "rig", r_save_reopen),
            ("rig:Face:Board", "rig", r_board), ("rig:Face:Preview", "rig", r_preview),
            ("rig:Face:BoardSaveReopen", "rig", r_board_save_reopen), ("rig:Face:BoardRemove", "rig", r_board_remove),
            ("rig:Face:ExportCurves", "rig", r_export_curves), ("rig:Face:Layers", "rig", r_layers),
            ("rig:Face:ExportEndToEnd", "rig", r_export_end_to_end)]
