"""Export tests. Each test takes a Ctx, returns None or a short info string, and raises AssertionError on failure.
entry.py reopens the scene fresh before every test."""
import math
import os
import re
import time

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import scene as sc  # noqa: E402
from uebridge.export import ExportJob, export_take  # noqa: E402
from fbx_read import read_fbx  # noqa: E402

TOL_T = 0.01   # cm
TOL_R = 1e-3   # rotation matrix element
TOL_CURVE = 1e-4


class KnownIssue(Exception):
    """A failure that is understood and reported, not counted as a FAIL (entry.py reports it as XFAIL)."""


class Ctx:
    def __init__(self, label: str, scene_path: str, out_dir: str, test_id: str):
        self.label, self.scene_path, self.out_dir, self.test_id = label, scene_path, out_dir, test_id

    def path_for(self, take: str, suffix: str = "") -> str:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", "%s_%s%s" % (self.test_id, take, suffix))
        return os.path.join(self.out_dir, "exports", safe + ".fbx")


def _export(ctx, take, **kw):
    joints = sc.joints_of()
    job = ExportJob(take_name=take, path=kw.pop("path", None) or ctx.path_for(take), joints=joints, **kw)
    res = export_take(job)
    return job, res


def _require_ok(res):
    assert res.ok, "export failed: %s" % res.error


def _rot3(m):
    """Upper 3x3 with each row normalised (removes scale) + the row lengths."""
    rows, scales = [], []
    for r in range(3):
        v = m[r * 4:r * 4 + 3]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        rows.append([x / n for x in v])
        scales.append(n)
    return rows, scales


# MARK: Tests

def t1_only_joints(ctx, take):
    job, res = _export(ctx, take)
    _require_ok(res)
    d = read_fbx(res.path, matrices=False)
    types = {k: v["count"] for k, v in d["types"].items()}
    assert set(types) == {"skeleton"}, "node types in file: %s (want skeleton only); non-skeleton: %s" % (
        types, {k: v["names"][:8] for k, v in d["types"].items() if k != "skeleton"})
    want = sorted(j.LongName for j in job.joints)
    got = sorted(d["types"]["skeleton"]["names"])
    assert got == want, "joint names differ: missing %s, extra %s" % (sorted(set(want) - set(got))[:10], sorted(set(got) - set(want))[:10])
    assert d["constraints"] == 0 and d["characters"] == 0, "constraints=%d characters=%d" % (d["constraints"], d["characters"])
    return "%d joints, %d bytes" % (len(got), res.bytes)


def t2_one_take(ctx, take):
    job, res = _export(ctx, take)
    _require_ok(res)
    start, stop = sc.take_span(sc.find_take(take))
    d = read_fbx(res.path, matrices=False)
    assert len(d["stacks"]) == 1, "anim stacks: %s" % d["stacks"]
    st = d["stacks"][0]
    assert st["name"] == take, "stack name %r, want %r" % (st["name"], take)
    assert (st["start"], st["stop"]) == (start, stop), "stack %d-%d, take %d-%d" % (st["start"], st["stop"], start, stop)
    assert abs(d["fps"] - 30.0) < 1e-6, "file fps %s" % d["fps"]
    assert abs(res.fps - 30.0) < 1e-6, "result fps %s" % res.fps
    return "stack %r %d-%d @ %g fps" % (st["name"], st["start"], st["stop"], d["fps"])


def t3_same_motion(ctx, take):
    joints = sc.joints_of()
    tk = sc.find_take(take)
    FBSystem().CurrentTake = tk
    start, stop = sc.take_span(tk)
    frames = list(range(start, stop + 1))
    live = sc.sample_globals(joints, frames)
    job, res = _export(ctx, take)
    _require_ok(res)
    d = read_fbx(res.path)
    assert d["frames"] == frames, "file frames %s..%s, want %d..%d" % (d["frames"][:1], d["frames"][-1:], start, stop)
    worst_t = (0.0, None, None)
    worst_r = (0.0, None, None)
    for name, per_frame in live.items():
        assert name in d["globals"], "joint %s missing in file" % name
        filed = d["globals"][name]
        for i, f in enumerate(frames):
            a, b = per_frame[i], filed[i]
            et = max(abs(a[12 + k] - b[12 + k]) for k in range(3))
            ra, sa = _rot3(a)
            rb, sb = _rot3(b)
            er = max(max(abs(ra[r][c] - rb[r][c]) for r in range(3) for c in range(3)),
                     max(abs(sa[k] - sb[k]) for k in range(3)))
            if et > worst_t[0]:
                worst_t = (et, name, f)
            if er > worst_r[0]:
                worst_r = (er, name, f)
    msg = "worst translation %.6f cm (%s @ %s), worst rotation/scale %.2e (%s @ %s), %d joints x %d frames" % (
        worst_t[0], worst_t[1], worst_t[2], worst_r[0], worst_r[1], worst_r[2], len(live), len(frames))
    assert worst_t[0] <= TOL_T and worst_r[0] <= TOL_R, msg
    return msg


def t3_known(ctx, take):
    """HipTurn: on the script-made F1 character, a hips-effector rotation bakes local translations that differ from live
    evaluation (MotionBuilder's own ch.PlotAnimation gives the same numbers, so it is not the export code). The real rig
    does not show it (real:T3 rows). XFAIL while it fails; PASS means MotionBuilder or the fixture changed."""
    try:
        return t3_same_motion(ctx, take)
    except AssertionError as e:
        raise KnownIssue(str(e))


def _scene_untouched(ctx, take, curves_fn=None):
    before = sc.snapshot()
    kw = {}
    if curves_fn:
        start, stop = sc.take_span(sc.find_take(take))
        kw["curves"] = curves_fn(stop - start + 1)
    job, res = _export(ctx, take, **kw)
    _require_ok(res)
    after = sc.snapshot()
    diff = sc.diff_snapshots(before, after)
    assert not diff, "scene changed: %s" % diff
    return "%d curve hashes identical, %d takes" % (len(before["curves"]), len(before["takes"]))


def t6_scene_untouched(ctx, take):
    return _scene_untouched(ctx, take)


def _test_curves(n):
    return {"act_t_x": [0.5 * i for i in range(n)], "cam_proc_off": [math.sin(i * 0.3) * 10.0 for i in range(n)]}


def t6c_scene_untouched_curves(ctx, take):
    return _scene_untouched(ctx, take, _test_curves)


def t7_range(ctx, take):
    job, res = _export(ctx, take)
    _require_ok(res)
    d = read_fbx(res.path, matrices=False)
    st = d["stacks"][0]
    assert (res.start, res.stop) == (100, 125), "result range %d-%d, want 100-125" % (res.start, res.stop)
    assert (st["start"], st["stop"]) == (100, 125), "file range %d-%d, want 100-125" % (st["start"], st["stop"])
    return "file %d-%d" % (st["start"], st["stop"])


def t5c_curves(ctx, take):
    start, stop = sc.take_span(sc.find_take(take))
    curves = _test_curves(stop - start + 1)
    job, res = _export(ctx, take, curves=curves)
    _require_ok(res)
    top = job.joints[0]
    d = read_fbx(res.path, matrices=False)
    props = {p["name"]: p for p in d["user_props"].get(top.LongName, [])}
    worst = 0.0
    for name, values in curves.items():
        assert name in props, "property %s missing on %s in file (has %s)" % (name, top.LongName, sorted(props))
        p = props[name]
        assert p["animated"], "property %s not animated in file (keys=%d)" % (name, p["keys"])
        assert len(p["values"]) == len(values), "%s: %d values in file, want %d" % (name, len(p["values"]), len(values))
        for i, (a, b) in enumerate(zip(values, p["values"])):
            e = abs(a - b)
            assert e <= TOL_CURVE, "%s frame %d: file %.6f, want %.6f" % (name, start + i, b, a)
            worst = max(worst, e)
    left = [n for n in curves if top.PropertyList.Find(n) is not None]
    assert not left, "scene still has properties %s on %s" % (left, top.LongName)
    return "%d curves x %d frames, worst %.2e, keys %s" % (len(curves), stop - start + 1, worst,
                                                          {n: props[n]["keys"] for n in curves})


def t8a_failures(ctx, take):
    before = sc.snapshot()
    blocker = os.path.join(ctx.out_dir, "blocker_file.txt")
    with open(blocker, "w") as f:
        f.write("x")
    bad_path = os.path.join(blocker, "sub", "x.fbx")
    msgs = []
    try:
        job, res = _export(ctx, take, path=bad_path)
    except Exception as e:
        raise AssertionError("export_take raised for a bad folder: %r" % e)
    assert not res.ok and res.error, "bad folder: ok=%s error=%r" % (res.ok, res.error)
    msgs.append("folder: " + res.error.splitlines()[0][:120])
    try:
        job, res = _export(ctx, "No Such Take 123")
    except Exception as e:
        raise AssertionError("export_take raised for an unknown take: %r" % e)
    assert not res.ok and res.error, "unknown take: ok=%s error=%r" % (res.ok, res.error)
    msgs.append("take: " + res.error.splitlines()[0][:120])
    start, stop = sc.take_span(sc.find_take(take))
    job, res = _export(ctx, take, curves={"bad_len": [0.0] * (stop - start)})
    assert not res.ok and res.error, "wrong curve length: ok=%s error=%r" % (res.ok, res.error)
    msgs.append("curve: " + res.error.splitlines()[0][:120])
    after = sc.snapshot()
    diff = sc.diff_snapshots(before, after)
    assert not diff, "scene changed after failed exports: %s" % diff
    return " | ".join(msgs)


def t12_timing(ctx, takes):
    parts = []
    for take in takes:
        job, res = _export(ctx, take)
        _require_ok(res)
        parts.append("%s %d frames %.3f s %d KB" % (take, res.frame_count, res.seconds, res.bytes // 1024))
        assert res.seconds < 5.0, "%s took %.2f s" % (take, res.seconds)
    return "; ".join(parts)


# MARK: Test table

F1_TAKES = ["Idle", "Walk", "Swing"]
REAL_TAKES = ["Attack_01", "Attack_02", "Emote_SwordPoint"]


def all_tests() -> list:
    """[(test_id, scene_key, callable(ctx))]; scene_key is 'F1' or 'real'."""
    out = []
    for tk in F1_TAKES:
        out.append(("F1:T1:%s" % tk, "F1", lambda c, tk=tk: t1_only_joints(c, tk)))
        out.append(("F1:T3:%s" % tk, "F1", lambda c, tk=tk: t3_same_motion(c, tk)))
    out.append(("F1:T3known:HipTurn", "F1", lambda c: t3_known(c, "HipTurn")))
    out.append(("F1:T2:Walk", "F1", lambda c: t2_one_take(c, "Walk")))
    out.append(("F1:T2:Swing", "F1", lambda c: t2_one_take(c, "Swing")))
    out.append(("F1:T6:Walk", "F1", lambda c: t6_scene_untouched(c, "Walk")))
    out.append(("F1:T6c:Walk", "F1", lambda c: t6c_scene_untouched_curves(c, "Walk")))
    out.append(("F1:T7:Swing", "F1", lambda c: t7_range(c, "Swing")))
    out.append(("F1:T5c:Walk", "F1", lambda c: t5c_curves(c, "Walk")))
    out.append(("F1:T5c:Swing", "F1", lambda c: t5c_curves(c, "Swing")))
    out.append(("F1:T8a:Walk", "F1", lambda c: t8a_failures(c, "Walk")))
    out.append(("F1:T12", "F1", lambda c: t12_timing(c, F1_TAKES)))
    for tk in REAL_TAKES:
        for tid, fn in (("T1", t1_only_joints), ("T2", t2_one_take), ("T3", t3_same_motion), ("T6", t6_scene_untouched)):
            out.append(("real:%s:%s" % (tid, tk), "real", lambda c, tk=tk, fn=fn: fn(c, tk)))
    out.append(("real:T6c:Attack_02", "real", lambda c: t6c_scene_untouched_curves(c, "Attack_02")))
    out.append(("real:T5c:Attack_01", "real", lambda c: t5c_curves(c, "Attack_01")))
    out.append(("real:T12", "real", lambda c: t12_timing(c, REAL_TAKES)))
    return out
