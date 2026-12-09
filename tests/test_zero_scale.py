"""Zero scale on a control or joint: the export raises it to MIN_SCALE in the temp take, warns, and never writes NaN."""
import math
import os
import time

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import scene as sc  # noqa: E402
from uebridge import export as ex  # noqa: E402
from uebridge import verify as vf  # noqa: E402
from uebridge.fbxfile import read_fbx  # noqa: E402
from test_export import TOL_T, TOL_R, _rot3  # noqa: E402

CTRLS = ("big_hand_l_CTRL", "big_hand_r_CTRL")
BIG = ("big_hand_l", "big_hand_r")


def _model(name):
    for c in FBSystem().Scene.Components:
        if isinstance(c, FBModel) and c.Name == name:
            return c
    raise AssertionError("no model named %s" % name)


def _settle(frame=0):
    """CRITICAL: the first evaluation after a key change can be stale; move the time and evaluate twice."""
    pc, scn = FBPlayerControl(), FBSystem().Scene
    for f in (frame + 5, frame + 6, frame):
        pc.Goto(sc.frame_time(f))
        scn.Evaluate()


def _key_scale(m, keys):
    p = m.Scaling
    if not p.IsAnimated():
        p.SetAnimated(True)
    for c in p.GetAnimationNode().Nodes:
        c.FCurve.EditClear()
        for f, v in keys:
            c.FCurve.KeyAdd(sc.frame_time(f), float(v))
    _settle()


def _static_zero(m, animated: bool):
    """A key-less zero; Scaling.Data = 0 is refused by MotionBuilder, a node candidate is not."""
    p = m.Scaling
    if not p.IsAnimated():
        p.SetAnimated(True)
    for c in p.GetAnimationNode().Nodes:
        c.FCurve.EditClear()
    p.GetAnimationNode().SetCandidate([0.0, 0.0, 0.0])
    if not animated:
        p.SetAnimated(False)
    _settle()
    assert all(abs(v) < 1e-9 for v in p.Data), "setup: %s scale is %s, want 0" % (m.Name, list(p.Data))


def _in_big_hand(j) -> bool:
    m = j
    while m is not None:
        if m.Name in BIG:
            return True
        m = m.Parent
    return False


def _nonfinite(frames) -> bool:
    return any(not math.isfinite(v) for mtx in frames for v in mtx)


def _export_rig(ctx, name):
    joints = sc.joints_of()
    take = FBSystem().CurrentTake
    start, stop = sc.take_span(take)
    live = sc.sample_globals(joints, list(range(start, stop + 1)))
    before = sc.snapshot()
    res = ex.export_take(ex.ExportJob(take_name=take.Name, path=ctx.path_for(take.Name, name), joints=joints))
    after = sc.snapshot()
    return joints, live, res, sc.diff_snapshots(before, after)


def _check_clamped_file(joints, live, res, diff, ctrls):
    assert res.ok, "export failed: %s" % res.error
    for c in ctrls:
        assert any(w.startswith(c + ":") for w in res.warnings), "no warning for %s: %s" % (c, res.warnings)
    assert len(res.warnings) == len(ctrls), "warnings beyond the controls: %s" % res.warnings
    assert not diff, "scene changed: %s" % diff
    assert ex.find_nonfinite(res.path)[0] == 0, "non-finite values in %s" % res.path
    d = read_fbx(res.path)
    bad = [n for n, fr in d["globals"].items() if _nonfinite(fr)]
    assert not bad, "NaN joints in the file: %s" % bad[:8]
    worst_t, worst_r = (0.0, ""), (0.0, "")
    for j in joints:
        if _in_big_hand(j):
            continue
        for a, b in zip(live[j.LongName], d["globals"][j.LongName]):
            et = max(abs(a[12 + k] - b[12 + k]) for k in range(3))
            ra, sa = _rot3(a)
            rb, sb = _rot3(b)
            er = max(max(abs(ra[r][c] - rb[r][c]) for r in range(3) for c in range(3)), max(abs(sa[k] - sb[k]) for k in range(3)))
            worst_t = max(worst_t, (et, j.Name))
            worst_r = max(worst_r, (er, j.Name))
    assert worst_t[0] <= TOL_T and worst_r[0] <= TOL_R, "outside the big hands: worst t %s, r %s" % (worst_t, worst_r)
    return d, "worst outside big hands t %.2e r %.2e; %s" % (worst_t[0], worst_r[0], " | ".join(res.warnings)[:200])


def _scale_of(mtx):
    return _rot3(mtx)[1]


# MARK: Tests

def t_keyed_zero(ctx):
    for c in CTRLS:
        _key_scale(_model(c), [(0, 0.0), (30, 0.0)])
    joints, live, res, diff = _export_rig(ctx, "keyed0")
    d, msg = _check_clamped_file(joints, live, res, diff, CTRLS)
    for f in (0, 15, 30):
        s = _scale_of(d["globals"]["big_hand_l"][f])
        assert all(5e-4 < v < 2e-3 for v in s), "big_hand_l scale at frame %d is %s, want about 0.001" % (f, s)
    return msg


def t_static_zero(ctx, animated):
    m = _model(CTRLS[0])
    _static_zero(m, animated)
    joints, live, res, diff = _export_rig(ctx, "static0" + ("a" if animated else "n"))
    d, msg = _check_clamped_file(joints, live, res, diff, CTRLS[:1])
    s = _scale_of(d["globals"]["big_hand_l"][10])
    assert all(5e-4 < v < 2e-3 for v in s), "big_hand_l scale is %s, want about 0.001" % s
    _settle(10)
    p = m.Scaling
    assert p.IsAnimated() == animated, "Animated is %s after the export, was %s" % (p.IsAnimated(), animated)
    assert all(abs(v) < 1e-9 for v in p.Data), "static scale after the export: %s, want 0" % list(p.Data)
    if animated:
        keys = [len(c.FCurve.Keys) for c in p.GetAnimationNode().Nodes]
        assert keys == [0, 0, 0], "keys on the control after the export: %s" % keys
    return msg


def t_partial_zero(ctx):
    _key_scale(_model(CTRLS[0]), [(0, 1.0), (15, 0.0), (30, 0.0)])
    joints, live, res, diff = _export_rig(ctx, "partial0")
    d, msg = _check_clamped_file(joints, live, res, diff, CTRLS[:1])
    a, b = live["big_hand_l"][0], d["globals"]["big_hand_l"][0]
    s = _scale_of(b)
    assert all(abs(v - sl) < 1e-3 for v, sl in zip(s, _scale_of(a))) and all(0.5 < v < 2.0 for v in s), \
        "big_hand_l scale at frame 0: file %s, scene %s" % (s, _scale_of(a))
    for f in (15, 30):  # key frames; between them the owner's spline may dip below 0, which is finite
        s1 = _scale_of(d["globals"]["big_hand_l"][f])
        assert all(5e-4 < v < 2e-3 for v in s1), "big_hand_l scale at frame %d is %s, want about 0.001" % (f, s1)
    return msg + "; frame 0 scale %s" % [round(v, 4) for v in s]


def t_no_clamp_fails(ctx):
    for c in CTRLS:
        _key_scale(_model(c), [(0, 0.0), (30, 0.0)])
    joints = sc.joints_of()
    take = FBSystem().CurrentTake
    start, stop = sc.take_span(take)
    sample = vf.sample_before(joints, start, stop)
    assert any(_nonfinite(fr) for fr in sample.values()), "setup: the live scene has no NaN joints"
    path = ctx.path_for(take.Name, "noclamp")
    orig = ex._clamp_zero_scales
    ex._clamp_zero_scales = lambda tk, s, raised: []
    try:
        res = ex.export_take(ex.ExportJob(take_name=take.Name, path=path, joints=joints))
    finally:
        ex._clamp_zero_scales = orig
    assert not res.ok, "export with NaN reported success"
    assert "NaN" in (res.error or "") and "big_" in res.error, "error does not name the joints: %r" % res.error
    assert not os.path.exists(path), "the NaN file is still at the target path"
    rejected = path + ".rejected"
    assert os.path.isfile(rejected) and ex.find_nonfinite(rejected)[0] > 0, "no rejected NaN file to verify against"
    ok, msg = vf.compare_file(rejected, sample, start)
    assert not ok and "in the file" in msg and "big_" in msg, "verify on the NaN file: %s %s" % (ok, msg)
    res2 = ex.export_take(ex.ExportJob(take_name=take.Name, path=ctx.path_for(take.Name, "clamped"), joints=joints))
    assert res2.ok, "clamped export failed: %s" % res2.error
    ok2, msg2 = vf.compare_file(res2.path, sample, start)
    assert ok2 and "not compared" in msg2, "verify with a NaN scene sample must skip those joints: %s %s" % (ok2, msg2)
    return "export: %s | verify file: %s | verify scene: %s" % (res.error[:160], msg[:120], msg2[:120])


def t_timing(ctx, takes):
    """Added time per take: the clamp scan and the file scan, against the whole export (second run, warm)."""
    stats = {}
    orig_c, orig_s = ex._clamp_zero_scales, ex.find_nonfinite

    def clamp(*a):
        t0 = time.perf_counter()
        try:
            return orig_c(*a)
        finally:
            stats["clamp"] = time.perf_counter() - t0

    def scan(*a):
        t0 = time.perf_counter()
        try:
            return orig_s(*a)
        finally:
            stats["scan"] = time.perf_counter() - t0

    ex._clamp_zero_scales, ex.find_nonfinite = clamp, scan
    parts = []
    try:
        joints = sc.joints_of()
        for tk in takes:
            for _ in range(2):
                res = ex.export_take(ex.ExportJob(take_name=tk, path=ctx.path_for(tk, "timing"), joints=joints))
            assert res.ok, "%s: %s" % (tk, res.error)
            assert not res.warnings, "%s: unexpected warnings %s" % (tk, res.warnings)
            FBSystem().CurrentTake = sc.find_take(tk)
            nkeys = sum(len(c.FCurve.Keys) for m in FBSystem().Scene.Components if isinstance(m, FBModel)
                        and m.Scaling.IsAnimated() for c in m.Scaling.GetAnimationNode().Nodes)
            parts.append("%s %d fr: export %.3f s, clamp %.1f ms, file scan %.1f ms (%d KB, %d scale keys)" % (
                tk, res.frame_count, res.seconds, stats["clamp"] * 1e3, stats["scan"] * 1e3, res.bytes // 1024, nkeys))
    finally:
        ex._clamp_zero_scales, ex.find_nonfinite = orig_c, orig_s
    return "; ".join(parts)


def all_tests() -> list:
    return [
        ("rig:Z1:keyed0", "rig", t_keyed_zero),
        ("rig:Z2:static0anim", "rig", lambda c: t_static_zero(c, True)),
        ("rig:Z2:static0plain", "rig", lambda c: t_static_zero(c, False)),
        ("rig:Z3:partial0", "rig", t_partial_zero),
        ("rig:Z4:noclamp", "rig", t_no_clamp_fails),
        ("rig:Z5:timing", "rig", lambda c: t_timing(c, ["T-Pose"])),
        ("F1:Z5:timing", "F1", lambda c: t_timing(c, ["Idle", "Walk", "Swing"])),
        ("real:Z5:timing", "real", lambda c: t_timing(c, ["Attack_01", "Attack_02", "Emote_SwordPoint"])),
    ]
