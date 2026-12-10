"""Import tests: prepare_fbx (FBX SDK cleaning, Z-up), import_fbx_as_take (round trips on F1, the real scene and the rig),
failure paths, make_twin, apply_draft. Same contract as test_export: a test takes a Ctx, returns an info string, raises
AssertionError (or KnownIssue)."""
import hashlib
import json
import os
import shutil
import sys
import time

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

import uebridge  # noqa: E402
from uebridge import BridgeError  # noqa: E402
from uebridge import importer as im  # noqa: E402
from uebridge import scene as sc  # noqa: E402
from uebridge.export import ExportJob, export_take  # noqa: E402
from uebridge.fbxfile import _fbx, read_fbx  # noqa: E402
from test_export import _export, _require_ok  # noqa: E402

TOL_CM = 0.01      # joints against the file after the motion is on the controls
TOL_ROT = 1e-3     # rotation matrix element / scale
TOL_RIG_CM = 0.5   # old exporter file into the current rig (different exporter, same skeleton)
OLD_FILE = (r"C:\Morris\Gamedev\UnrealEngineProjects\LumiFrog\Source_offlineArt\Animation\AnimExport\MainChar"
            r"\1h_Sword_Shield\Normal\Traversal\Jog_Fwd.fbx")
CFG = {"pair_suffix": "_1P", "camera": {"rest_cm": {"forward": 9.674, "right": 0.0, "up": 163.28}}}


# MARK: Helpers

def _work(ctx, sub="") -> str:
    d = os.path.join(ctx.out_dir, "import", ctx.test_id, sub)
    os.makedirs(d, exist_ok=True)
    return d


def _copy_old_file(ctx) -> str:
    """A COPY of the owner's old export; the original is only ever read by shutil."""
    assert os.path.isfile(OLD_FILE), "old-style file missing: %s" % OLD_FILE
    dst = os.path.join(_work(ctx, "src"), "Jog_Fwd.fbx")
    shutil.copy2(OLD_FILE, dst)
    return dst


def _globals_diff(a: dict, b: dict, names=None) -> tuple:
    worst = (0.0, None)
    for n in names or a["globals"]:
        assert n in b["globals"], "joint %s missing" % n
        for x, y in zip(a["globals"][n], b["globals"][n]):
            e = max(abs(x[i] - y[i]) for i in range(16))
            if e > worst[0]:
                worst = (e, n)
    return worst


def _keys_in_take(model, take) -> int:
    """Number of keys on the model's T/R/S on every layer of `take` (made current)."""
    sysm = FBSystem()
    sysm.CurrentTake = take
    cur = take.GetCurrentLayer()
    n = 0
    for li in range(take.GetLayerCount()):
        take.SetCurrentLayer(li)
        for p in (model.Translation, model.Rotation, model.Scaling):
            if p.IsAnimated():
                n += sum(len(fc.Keys) for fc in sc._fcurves(p) if fc is not None)
    take.SetCurrentLayer(cur)
    return n


def _offsets() -> dict:
    out = {}
    for c in FBSystem().Scene.Constraints:
        for p in c.PropertyList:
            if ".Offset " in p.Name:
                try:
                    out["%s|%s" % (c.LongName, p.Name)] = tuple(round(float(x), 5) for x in p.Data)
                except Exception:
                    pass
    return out


def _offsets_diff(a: dict, b: dict, tol: float = 1e-3) -> list:
    """Offsets that moved by more than `tol` (cm / degrees / scale). Run-verified: the untouched joint -> joint constraint
    hand_l_to_ik_hand_l drifts by 1e-5 cm through an import."""
    out = []
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        if x is None or y is None or max(abs(p - q) for p, q in zip(x, y)) > tol:
            out.append((k, x, y))
    return out


def _other_takes_diff(before: dict, after: dict, new_take: str) -> list:
    """Differences outside the new take: take list (minus the appended new take), chars, constraints, curves, poses."""
    out = []
    want_takes = before["takes"]
    got_takes = [t for t in after["takes"] if t[0] != new_take]
    if want_takes != got_takes:
        out.append("takes %s -> %s" % (want_takes, got_takes))
    if [t[0] for t in after["takes"]][-1:] != [new_take]:
        out.append("new take not appended last: %s" % [t[0] for t in after["takes"]])
    for k in ("chars", "constraints", "selected", "user_props", "file"):
        if before.get(k) != after.get(k):
            out.append("%s changed" % k)
    pre = new_take + "|"
    ca, cb = before["curves"], after["curves"]
    cc = sorted(k for k in set(ca) | set(cb) if not k.startswith(pre) and ca.get(k) != cb.get(k))
    if cc:
        out.append("%d curves of other takes changed: %s" % (len(cc), cc[:6]))
    pa, pb = before["poses"], after["poses"]
    pp = sorted(k for k in set(pa) | set(pb) if not k.startswith(pre) and pa.get(k) != pb.get(k))
    if pp:
        out.append("%d control poses of other takes changed: %s" % (len(pp), [(k, pa.get(k), pb.get(k)) for k in pp[:4]]))
    return out


def _check_import(ctx, path, expect_span, tol_cm=TOL_CM, **kw) -> tuple:
    """Imports `path`, asserts the shared round-trip rules, returns (result, info string)."""
    sysm = FBSystem()
    before = sc.snapshot()
    offs = _offsets()
    n_models = len([c for c in sysm.Scene.Components if isinstance(c, FBModel)])
    joints = sc.joints_of()
    ch = sc.find_character()
    pairs = im.marker_pairs(joints)
    driven = im.driven_joint_names(ch, joints)
    res = im.import_fbx_as_take(path, work_dir=_work(ctx, "prep"), **kw)
    assert res.ok, "import failed: %s" % res.error
    after = sc.snapshot()
    diff = _other_takes_diff(before, after, res.take_name)
    assert not diff, "scene changed outside the new take: %s" % "; ".join(diff)
    assert after["current"] == res.take_name, "current take %r, want %r" % (after["current"], res.take_name)
    take = sc.find_take(res.take_name)
    assert sc.take_span(take) == expect_span, "new take span %s, want %s" % (sc.take_span(take), expect_span)
    assert (res.start, res.stop) == expect_span, "result span %d-%d" % (res.start, res.stop)
    od = _offsets_diff(offs, _offsets())
    assert not od, "%d constraint offsets changed: %s" % (len(od), od[:4])
    left = [c.LongName for c in sysm.Scene.Constraints if c.Name.startswith(im.TEMP_PREFIX)]
    assert not left, "temp constraints left: %s" % left
    n_after = len([c for c in sysm.Scene.Components if isinstance(c, FBModel)])
    assert n_after == n_models, "model count %d -> %d" % (n_models, n_after)
    joints = sc.joints_of()
    keyed_joints = [j.LongName for j in joints if j.LongName in driven and _keys_in_take(j, take)]
    assert not keyed_joints, "driven joints with keys in the new take: %s" % keyed_joints[:8]
    pairs = im.marker_pairs(joints)
    keyed_markers = [p.marker.LongName for p in pairs if _keys_in_take(p.marker, take)]
    if pairs and res.frame_count > 1:
        assert keyed_markers, "no Controlify marker has keys in the new take"
    if ch is not None:
        hips = ch.GetEffectorModel(FBEffectorId.kFBHipsEffectorId)
        assert _keys_in_take(hips, take), "the hips effector has no keys in the new take"
    sysm.CurrentTake = take
    probe = sorted(set([res.start, (res.start + res.stop) // 2, res.stop]))
    nan = [n for n, per in sc.sample_globals(joints, probe).items() if any(x != x for m in per for x in m)]
    assert not nan, "joints with NaN in the new take: %s" % nan[:8]
    assert res.worst_cm <= tol_cm and res.worst_rot <= TOL_ROT, "motion differs from the file: %s" % res.message
    return res, "%s; %d/%d markers keyed; %.1f s" % (res.message, len(keyed_markers), len(pairs), res.seconds)


# MARK: prepare_fbx

def t_prep_own(ctx, take):
    job, ex = _export(ctx, take)
    _require_ok(ex)
    info = im.prepare_fbx(ex.path, _work(ctx))
    a, b = read_fbx(ex.path), read_fbx(info["path"])
    types = {k: v["count"] for k, v in b["types"].items()}
    assert set(types) == {"skeleton"}, "node types %s" % types
    assert sorted(b["types"]["skeleton"]["names"]) == sorted(a["types"]["skeleton"]["names"]), "joint names differ"
    assert len(b["stacks"]) == 1 and (b["stacks"][0]["start"], b["stacks"][0]["stop"]) == (ex.start, ex.stop), b["stacks"]
    assert (info["start"], info["stop"], info["fps"]) == (ex.start, ex.stop, 30.0), info
    w = _globals_diff(a, b)
    assert w[0] <= 1e-6, "global motion differs: %.3g (%s)" % w
    return "%d joints, %d frames, worst %.1e; removed %d nodes" % (len(info["joints"]), len(b["frames"]), w[0],
                                                                   info["removed_nodes"])


def t_prep_old(ctx):
    src = _copy_old_file(ctx)
    before = os.path.getmtime(src), os.path.getsize(src)
    info = im.prepare_fbx(src, _work(ctx, "prep"))
    assert (os.path.getmtime(src), os.path.getsize(src)) == before, "the source copy was modified"
    a, b = read_fbx(src), read_fbx(info["path"])
    types = {k: v["count"] for k, v in b["types"].items()}
    assert set(types) == {"skeleton"}, "node types after cleaning %s" % types
    assert types["skeleton"] == a["types"]["skeleton"]["count"], "joints %d -> %d" % (a["types"]["skeleton"]["count"],
                                                                                       types["skeleton"])
    assert b["constraints"] == 0 and b["characters"] == 0, "constraints %d characters %d" % (b["constraints"], b["characters"])
    assert len(b["stacks"]) == 1 and b["stacks"][0] == a["stacks"][0], "stacks %s vs %s" % (b["stacks"], a["stacks"])
    assert b["fps"] == a["fps"], "fps %s vs %s" % (b["fps"], a["fps"])
    w = _globals_diff(a, b)
    assert w[0] <= 1e-6, "global motion differs: %.3g (%s)" % w
    return "%s: %d -> %d nodes (%s), take %s %d-%d @ %g fps, worst %.1e, %d / %d KB" % (
        os.path.basename(src), a["node_count"], b["node_count"], types, b["stacks"][0]["name"], b["stacks"][0]["start"],
        b["stacks"][0]["stop"], b["fps"], w[0], os.path.getsize(src) // 1024, os.path.getsize(info["path"]) // 1024)


def _to_zup(src: str, dst: str) -> None:
    fbx = _fbx()
    mgr = fbx.FbxManager.Create()
    try:
        s = im.load_sdk_scene(fbx, mgr, src)
        fbx.FbxAxisSystem.MayaZUp.ConvertScene(s)
        im.save_sdk_scene(fbx, mgr, s, dst)
    finally:
        mgr.Destroy()


def t_prep_zup(ctx, take):
    job, ex = _export(ctx, take)
    _require_ok(ex)
    z = os.path.join(_work(ctx), take + "_zup.fbx")
    _to_zup(ex.path, z)
    a, zd = read_fbx(ex.path), read_fbx(z)
    assert zd["up_axis"] == "Z", "the test file is %s-up" % zd["up_axis"]
    raw = _globals_diff(a, zd)
    assert raw[0] > 1.0, "the Z-up file has the same globals as the Y-up one (%.3g): conversion did nothing" % raw[0]
    info = im.prepare_fbx(z, _work(ctx, "prep"))
    b = read_fbx(info["path"])
    assert b["up_axis"] == "Y" and info["converted"], "prepared: up %s, converted %s" % (b["up_axis"], info["converted"])
    w = _globals_diff(a, b)
    assert w[0] <= 1e-4, "Z-up round trip differs: %.3g (%s)" % w
    res = im.import_fbx_as_take(z, work_dir=_work(ctx, "imp"))
    assert res.ok, "import of the Z-up file failed: %s" % res.error
    assert res.worst_cm <= TOL_CM and res.worst_rot <= TOL_ROT, "Z-up import: %s" % res.message
    return "raw Z-up differs by %.1f; round trip worst %.1e; import worst %.4f cm" % (raw[0], w[0], res.worst_cm)


# MARK: Round trips

def t_round_trip(ctx, take, **kw):
    job, ex = _export(ctx, take)
    _require_ok(ex)
    res, msg = _check_import(ctx, ex.path, (ex.start, ex.stop), **kw)
    assert res.take_name == take + "_imp", "take name %r" % res.take_name
    return msg


def t_f1_weapon(ctx):
    """F1 specifics: the weapon marker carries the motion, the weapon joint has none, a second import gets _imp2."""
    job, ex = _export(ctx, "Walk")
    _require_ok(ex)
    res, msg = _check_import(ctx, ex.path, (0, 40))
    take = sc.find_take(res.take_name)
    j = [m for m in sc.joints_of() if m.Name == "weapon_r"][0]
    mk = [c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.Name == "weapon_r_CTRL"][0]
    assert _keys_in_take(mk, take) > 0, "weapon_r_CTRL has no keys"
    assert _keys_in_take(j, take) == 0, "weapon_r has keys"
    res2 = im.import_fbx_as_take(ex.path, work_dir=_work(ctx, "again"))
    assert res2.ok and res2.take_name == "Walk_imp2", "second import: %s %s" % (res2.take_name, res2.error)
    return msg


def t_joints_only(ctx):
    """to_controls=False: the file's motion as joint keys in the new take; rig state, markers and other takes untouched."""
    job, ex = _export(ctx, "Walk")
    _require_ok(ex)
    before = sc.snapshot()
    res = im.import_fbx_as_take(ex.path, to_controls=False, work_dir=_work(ctx))
    assert res.ok, res.error
    after = sc.snapshot()
    # Joint channels that carry keys in the new take become animated, so other takes gain EMPTY curves for them.
    empty = hashlib.md5(b"").hexdigest()
    gained = [k for k, v in after["curves"].items() if k not in before["curves"] and v == empty]
    for k in gained:
        del after["curves"][k]
    diff = _other_takes_diff(before, after, res.take_name)
    assert not diff, "; ".join(diff)
    take = sc.find_take(res.take_name)
    j = [m for m in sc.joints_of() if m.Name == "pelvis"][0]
    mk = [c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.Name == "weapon_r_CTRL"][0]
    assert _keys_in_take(j, take) > 0, "pelvis has no keys"
    assert _keys_in_take(mk, take) == 0, "weapon_r_CTRL got keys"
    assert res.worst_cm <= TOL_CM and res.worst_rot <= TOL_ROT, res.message
    return "%s; other takes gained %d empty joint curves" % (res.message, len(gained))


def t_rig_old(ctx):
    """The rig file runs at 24 fps; the animator sets 30 fps first (an import with another frame rate is refused)."""
    src = _copy_old_file(ctx)
    res = im.import_fbx_as_take(src, work_dir=_work(ctx, "refused"))
    assert not res.ok and "fps" in (res.error or ""), "24 fps rig: ok=%s error=%r" % (res.ok, res.error)
    FBPlayerControl().SetTransportFps(FBTimeMode.kFBTimeMode30Frames)
    res, msg = _check_import(ctx, src, (0, 39), tol_cm=TOL_RIG_CM)
    return "missing %s; extra %s; %s" % (res.missing[:6], res.extra[:6], msg)


# MARK: Failure paths

def _no_common_file(ctx) -> str:
    job, ex = _export(ctx, "Walk")
    _require_ok(ex)
    fbx = _fbx()
    mgr = fbx.FbxManager.Create()
    try:
        s = im.load_sdk_scene(fbx, mgr, ex.path)
        crit = fbx.FbxCriteria.ObjectType(fbx.FbxNode.ClassId)
        for i in range(s.GetSrcObjectCount(crit)):
            n = s.GetSrcObject(crit, i)
            if n != s.GetRootNode():
                n.SetName("zz_" + n.GetName())
        out = os.path.join(_work(ctx), "no_common.fbx")
        im.save_sdk_scene(fbx, mgr, s, out)
    finally:
        mgr.Destroy()
    return out


def t_fail_paths(ctx):
    bad = _no_common_file(ctx)
    before = sc.snapshot()
    msgs = []
    for label, path in (("no common joints", bad), ("missing file", os.path.join(ctx.out_dir, "does_not_exist.fbx"))):
        try:
            res = im.import_fbx_as_take(path, work_dir=_work(ctx, "x"))
        except Exception as e:
            raise AssertionError("%s: import raised %r" % (label, e))
        assert not res.ok and res.error, "%s: ok=%s" % (label, res.ok)
        msgs.append("%s: %s" % (label, res.error.splitlines()[0][:100]))
    assert "nothing in common" in msgs[0], msgs[0]
    diff = sc.diff_snapshots(before, sc.snapshot())
    assert not diff, "scene changed after refused imports: %s" % diff
    return " | ".join(msgs)


def t_fail_midway(ctx, take, step):
    job, ex = _export(ctx, take)
    _require_ok(ex)
    sysm = FBSystem()
    before = sc.snapshot()
    offs = _offsets()
    n_models = len([c for c in sysm.Scene.Components if isinstance(c, FBModel)])

    def boom():
        raise RuntimeError("forced failure at %s" % step)

    res = im.import_fbx_as_take(ex.path, work_dir=_work(ctx), _hooks={step: boom})
    assert not res.ok and "forced failure" in (res.error or ""), "ok=%s error=%r" % (res.ok, res.error)
    after = sc.snapshot()
    diff = sc.diff_snapshots(before, after)
    assert not diff, "scene not restored after a failure at %s: %s" % (step, diff)
    od = _offsets_diff(offs, _offsets())
    assert not od, "%d constraint offsets changed: %s" % (len(od), od[:4])
    assert not [c for c in sysm.Scene.Constraints if c.Name.startswith(im.TEMP_PREFIX)], "temp constraints left"
    assert len([c for c in sysm.Scene.Components if isinstance(c, FBModel)]) == n_models, "model count changed"
    return "failure at %s restored: %d takes, %d constraints, inputs %s" % (step, len(after["takes"]), len(after["constraints"]),
                                                                           after["chars"])


# MARK: Twins

def _take_names():
    return [t.Name for t in FBSystem().Scene.Takes]


def _curves_of_take(snap: dict, take: str) -> dict:
    return {k: v for k, v in snap["curves"].items() if k.startswith(take + "|")}


def t_twin_f1(ctx):
    before = sc.snapshot()
    src_span = sc.take_span(sc.find_take("Swing"))
    src_layers = sc.find_take("Swing").GetLayerCount()
    name, msg = im.make_twin("Swing", CFG)
    assert name == "Swing_1P", name
    names = _take_names()
    assert "== Attacks 1P ==" in names, "header not created: %s" % names
    h = names.index("== Attacks 1P ==")
    assert names[h + 1:] == ["Swing_1P"], "twin not under its header: %s" % names
    tw = sc.find_take("Swing_1P")
    assert sc.take_span(tw) == src_span and tw.GetLayerCount() == src_layers, "twin span/layers %s/%d" % (
        sc.take_span(tw), tw.GetLayerCount())
    assert FBSystem().CurrentTake.Name == "Swing_1P", "current %s" % FBSystem().CurrentTake.Name
    name2, msg2 = im.make_twin("Idle", CFG)
    names = _take_names()
    assert names[names.index("== Attacks 1P =="):] == ["== Attacks 1P ==", "Swing_1P", "Idle_1P"], names
    # a later group header: a twin goes to the end of its group, not to the end of the list
    tail = FBTake("== Later ==")
    FBSystem().Scene.Takes.append(tail)
    name3, msg3 = im.make_twin("Walk", CFG)
    names = _take_names()
    assert names[names.index("== Attacks 1P =="):] == ["== Attacks 1P ==", "Swing_1P", "Idle_1P", "Walk_1P", "== Later =="], names
    for bad in ("Swing", "== Attacks ==", "Swing_1P", "No Such"):
        try:
            im.make_twin(bad, CFG)
        except BridgeError:
            continue
        raise AssertionError("make_twin(%r) was not refused" % bad)
    after = sc.snapshot()
    for tk in ("Swing", "Idle", "Walk"):
        assert _curves_of_take(before, tk) == _curves_of_take(after, tk), "3P take %s changed" % tk
    s1, s2 = _curves_of_take(before, "Swing"), _curves_of_take(after, "Swing_1P")
    assert len(s1) == len(s2) and sorted(s1.values()) == sorted(s2.values()), "the twin's curves differ from the 3P take"
    return "%s | %s | %s | order %s" % (msg, msg2, msg3, names)


def t_twin_real(ctx, take):
    before = sc.snapshot()
    name, msg = im.make_twin(take, CFG)
    names = _take_names()
    assert names[-2:] == ["== 1P ==", take + "_1P"], "list end %s" % names[-3:]
    after = sc.snapshot()
    assert _curves_of_take(before, take) == _curves_of_take(after, take), "3P take changed"
    assert sorted(_curves_of_take(before, take).values()) == sorted(_curves_of_take(after, name).values()), "twin curves differ"
    tw, src = sc.find_take(name), sc.find_take(take)
    assert tw.GetLayerCount() == src.GetLayerCount() and sc.take_span(tw) == sc.take_span(src), "span/layers differ"
    return msg


# MARK: Re-based twins

def _rebase_cfg(amount=None) -> dict:
    """The project's config (run_tests.ps1 -ProjectRoot) with camera.follow.amount replaced when `amount` is given."""
    import copy
    from test_face import _cfg
    cfg = copy.deepcopy(_cfg())
    fol = cfg["camera"]["follow"]
    assert fol.get("rebase") and fol.get("pin_joint") == "spine_04", "project follow has no re-basing: %s" % fol
    if amount is not None:
        fol["amount"] = amount
    return cfg


def _key_gate(take, ctrl, name, start, stop) -> None:
    """A non-body animated property of the 3P take: `name` on camera_CTRL keyed 0 -> 1 on the BASE layer."""
    sysm = FBSystem()
    sysm.CurrentTake = take
    layer = take.GetCurrentLayer()
    take.SetCurrentLayer(0)
    p = ctrl.PropertyList.Find(name)
    if not p.IsAnimated():
        p.SetAnimated(True)
    fc = p.GetAnimationNode().FCurve
    for f, v in ((start, 0.0), (stop, 1.0)):
        k = fc.KeyAdd(sc.frame_time(f), v)
        fc.Keys[k].Interpolation = FBInterpolation.kFBInterpolationLinear
    take.SetCurrentLayer(layer)


def t_rebase(ctx, take, amount):
    """make_rebased_twin on a real take: root on its zero pose, the pin on P_rest + the camera's travel, the body rigid
    against the 3P take, camera ends at 0, nothing left behind, the 3P take untouched, a non-body property carried over."""
    from uebridge import camera
    from uebridge import camera_math as cm
    sysm = FBSystem()
    cfg = _rebase_cfg(amount)
    cam_cfg = cfg["camera"]
    amount = float(cam_cfg["follow"]["amount"])
    pin_rest = cam_cfg["follow"]["pin_rest_cm"]
    camera.ensure_camera_rig(cam_cfg)
    src = sc.find_take(take)
    s, e = sc.take_span(src)
    frames = list(range(s, e + 1))
    joints = sc.joints_of()
    by = {j.Name: j for j in joints}
    root, pin, hand = joints[0], by["spine_04"], by["hand_r"]
    _key_gate(src, camera.find_rig()["ctrl"], "cam_dip_off", s, e)
    sysm.CurrentTake = src
    g3 = sc.sample_globals([root, pin, hand], frames)
    gate3 = camera.curves_for_export(take, joints, s, e, "act", cam_cfg)["cam_dip_off"]
    before = sc.snapshot()
    offs = _offsets()
    n_models = len([c for c in sysm.Scene.Components if isinstance(c, FBModel)])
    t0 = time.time()
    name, msg = im.make_rebased_twin(take, cfg)
    secs = time.time() - t0
    after = sc.snapshot()
    # (a) nothing else changed: other takes' curves and control poses, constraints, characters, models
    cc = [k for k, h in before["curves"].items() if after["curves"].get(k) != h]
    assert not cc, "%d curves of existing takes changed: %s" % (len(cc), cc[:6])
    # Joints without a control (center_of_mass, interaction) keep the re-based keys in the twin; their channels become
    # animated, so other takes gain EMPTY curves for them (as an import to joints does): nothing changes what they play.
    empty = hashlib.md5(b"").hexdigest()
    old_takes = set(t[0] for t in before["takes"])
    new_curves = [k for k in after["curves"] if k not in before["curves"] and k.split("|")[0] in old_takes]
    assert all(after["curves"][k] == empty for k in new_curves), "other takes gained keys: %s" % [
        k for k in new_curves if after["curves"][k] != empty][:6]
    pp = [k for k, v in before["poses"].items() if after["poses"].get(k) != v]
    assert not pp, "%d control poses of existing takes changed: %s" % (len(pp), pp[:4])
    for k in ("constraints", "chars", "selected", "user_props"):
        assert before[k] == after[k], "%s changed" % k
    assert not _offsets_diff(offs, _offsets()), "constraint offsets changed"
    assert len([c for c in sysm.Scene.Components if isinstance(c, FBModel)]) == n_models, "model count changed"
    assert not [c for c in sysm.Scene.Constraints if c.Name.startswith(im.TEMP_PREFIX)], "temp constraints left"
    tw = sc.find_take(name)
    assert tw.GetLayerCount() == 1, "twin has %d layers" % tw.GetLayerCount()
    assert sc.take_span(tw) == (s, e), "twin span %s" % (sc.take_span(tw),)
    assert sysm.CurrentTake.Name == name, "current take %s" % sysm.CurrentTake.Name
    # (b) the twin's motion
    sysm.CurrentTake = tw
    gt = sc.sample_globals([root, pin, hand], frames)
    exp = camera.curves_for_export(name, joints, s, e, "act", cam_cfg)
    zero = camera.root_zero_global(root)
    wr = max(abs(m[12 + k] - zero[12 + k]) for m in gt[root.LongName] for k in range(3))
    wrr = max(abs(m[k] - zero[k]) for m in gt[root.LongName] for k in range(11))
    assert wr <= 0.01 and wrr <= 1.75e-4, "root not on its zero pose: %.4f cm, rot element %.2e" % (wr, wrr)
    for c in ("act_x", "act_y", "act_pitch", "act_yaw"):  # blend back: position AND rotation end on the zero pose
        assert abs(exp[c][0]) < 1e-3 and abs(exp[c][-1]) < 1e-3, "%s ends %s %s" % (c, exp[c][0], exp[c][-1])
    assert max(map(abs, exp["act_z"])) < 1e-3 and max(map(abs, exp["act_roll"])) < 1e-3, "act_z / act_roll not 0"
    assert "blend back %d frames" % cam_cfg["follow"]["blend_back_frames"] in msg, msg
    travel = max(abs(v) for c in ("act_x", "act_y") for v in exp[c])
    if amount == 0.0:
        assert travel < 1e-3, "camera travels %.4f cm at amount 0" % travel
    else:
        assert travel > 0.01, "camera does not travel at amount %s (%.4f cm)" % (amount, travel)
    f0 = cm.character_frame(cm.from_fb(zero), camera.root_rest_rotation(root))
    rest_m = cm.game_to_mobu([pin_rest["forward"], pin_rest["right"], pin_rest["up"]])
    wp = 0.0
    for i in range(len(frames)):
        a = cm.game_to_mobu([exp["act_x"][i], exp["act_y"][i], exp["act_z"][i]])
        want = cm.mat_vec(f0, [r + d for r, d in zip(rest_m, a)] + [1.0])[:3]
        wp = max(wp, max(abs(gt[pin.LongName][i][12 + k] - want[k]) for k in range(3)))
    assert wp <= 0.1, "pin off P_rest + travel by %.4f cm" % wp
    assert "WARNING" not in msg, msg
    wrot, woff = 0.0, 0.0
    for i in sorted({0, len(frames) // 4, len(frames) // 2, 3 * len(frames) // 4, len(frames) - 1}):
        a, b = gt[pin.LongName][i], g3[pin.LongName][i]
        wrot = max(wrot, max(abs(a[k] - b[k]) for k in range(11)))
        oa = [gt[hand.LongName][i][12 + k] - a[12 + k] for k in range(3)]
        ob = [g3[hand.LongName][i][12 + k] - b[12 + k] for k in range(3)]
        woff = max(woff, max(abs(x - y) for x, y in zip(oa, ob)))
    assert wrot <= 8.7e-4 and woff <= 0.1, "body not rigid vs 3P: pin rot element %.2e, hand offset %.4f cm" % (wrot, woff)
    # (c) carried over: the gate keyed on the 3P take
    wg = max(abs(x - y) for x, y in zip(exp["cam_dip_off"], gate3))
    assert wg < 1e-6 and max(gate3) > 0.9, "gate not carried over: %.2e (3P max %.3f)" % (wg, max(gate3))
    # (d) "Bake onto 1P takes" on the twin, blend back 8: rotation re-baked and ends at 0, position keys untouched
    def _t_hashes():
        return {k: v for k, v in sc.snapshot()["curves"].items() if k.startswith("%s|0|camera_CTRL|Lcl Translation|" % name)}
    th = _t_hashes()
    bmsg = camera.bake_head_follow(name, "act", cam_cfg, blend_back_frames=8)
    exb = camera.curves_for_export(name, joints, s, e, "act", cam_cfg)
    assert "blend back 8 frames" in bmsg and "WARNING" not in bmsg, bmsg
    assert all(abs(exb[c][-1]) < 1e-3 and abs(exb[c][0]) < 1e-3 for c in ("act_pitch", "act_yaw")), bmsg
    assert th and _t_hashes() == th, "the rotation bake changed camera_CTRL's translation keys"
    return "%.1f s; travel %.2f cm; root %.1e cm, pin %.4f cm, pin rot %.1e, hand offset %.4f cm; empty curves gained by "         "existing takes: %s | %s" % (secs, travel, wr, wp, wrot, woff,
                                     sorted(set(k.split("|")[2] + "." + k.split("|")[3] for k in new_curves))[:8], msg)


# MARK: Drafts

class _FakeCamera:
    def __init__(self):
        self.calls = []

    def apply_curves(self, *args, **kw):
        self.calls.append((args, kw))
        return len(args[1].get("act_x", []))


def _with_camera(fake, fn):
    saved_mod = sys.modules.get("uebridge.camera", "missing")
    saved_attr = getattr(uebridge, "camera", "missing")
    try:
        sys.modules["uebridge.camera"] = fake
        if fake is None:
            if hasattr(uebridge, "camera"):
                delattr(uebridge, "camera")
        else:
            uebridge.camera = fake
        return fn()
    finally:
        if saved_mod == "missing":
            sys.modules.pop("uebridge.camera", None)
        else:
            sys.modules["uebridge.camera"] = saved_mod
        if saved_attr == "missing":
            if hasattr(uebridge, "camera"):
                delattr(uebridge, "camera")
        else:
            uebridge.camera = saved_attr


def _draft(ctx, name, n, fps=30.0):
    curves = {c: [0.1 * i for i in range(n)] for c in ("act_x", "act_y", "act_z", "act_pitch", "act_yaw", "act_roll",
                                                         "cam_proc_off")}
    d = {"schema": 1, "asset": "/Game/Test/Swing_1P", "frame_count": n, "fps": fps, "family": "act", "curves": curves}
    p = os.path.join(_work(ctx), name)
    with open(p, "w") as f:
        json.dump(d, f)
    return p, d


def t_draft(ctx):
    start, stop = sc.take_span(sc.find_take("Swing"))
    n = stop - start + 1
    good, d = _draft(ctx, "good.json", n)
    fake = _FakeCamera()
    msg = _with_camera(fake, lambda: im.apply_draft("Swing", good, CFG))
    assert len(fake.calls) == 1, "camera.apply_curves calls: %d" % len(fake.calls)
    args, kw = fake.calls[0]
    want = ("Swing", d["curves"], "act", CFG["camera"], start)
    assert tuple(args) == want and not kw, "apply_curves%s %s, want %s" % (args[:1], (args[2:], kw), want[2:])
    out = [msg]
    for label, (path, _), in (("frame count", _draft(ctx, "short.json", n - 1)), ("fps", _draft(ctx, "fps.json", n, 24.0))):
        fake = _FakeCamera()
        try:
            _with_camera(fake, lambda: im.apply_draft("Swing", path, CFG))
        except BridgeError as e:
            assert not fake.calls, "%s: camera called despite the error" % label
            out.append("%s: %s" % (label, e))
            continue
        raise AssertionError("wrong %s was not refused" % label)
    try:
        _with_camera(None, lambda: im.apply_draft("Swing", good, CFG))
    except BridgeError as e:
        out.append("no camera module: %s" % str(e)[:60])
    else:
        raise AssertionError("missing camera module was not reported")
    return " | ".join(out)


# MARK: Hidden joints (NaN in the file)

BIG_HANDS = ("big_hand_l", "big_hand_r")


def _nan_big_hands(src: str, dst: str) -> None:
    """Copy of `src` whose big hands carry NaN rotation keys, like an Unreal export of a zero-scaled big hand."""
    fbx = _fbx()
    mgr = fbx.FbxManager.Create()
    try:
        s = im.load_sdk_scene(fbx, mgr, src)
        stack = s.GetSrcObject(fbx.FbxCriteria.ObjectType(fbx.FbxAnimStack.ClassId), 0)
        layer = stack.GetMember(fbx.FbxCriteria.ObjectType(fbx.FbxAnimLayer.ClassId), 0)
        span = stack.GetLocalTimeSpan()
        done = []
        for i in range(s.GetNodeCount()):
            node = s.GetNode(i)
            if node.GetName() not in BIG_HANDS:
                continue
            for ax in ("X", "Y", "Z"):
                c = node.LclRotation.GetCurve(layer, ax, True)
                c.KeyModifyBegin()
                if c.KeyGetCount() == 0:
                    for t in (span.GetStart(), span.GetStop()):
                        c.KeyAdd(t)
                for k in range(c.KeyGetCount()):
                    c.KeySetValue(k, float("nan"))
                c.KeyModifyEnd()
            done.append(node.GetName())
        assert sorted(done) == sorted(BIG_HANDS), "big hands in the file: %s" % done
        im.save_sdk_scene(fbx, mgr, s, dst)
    finally:
        mgr.Destroy()


def _marker(name):
    return [c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.Name == name][0]


def _scale_at(model, frame):
    sc.preroll(frame)
    FBPlayerControl().Goto(sc.frame_time(frame))
    FBSystem().Scene.Evaluate()
    return [float(v) for v in model.Scaling.Data]


def t_nan_hands_stay_visible(ctx):
    """Joints with NaN in the file (an Unreal export of a clip whose big hands were scaled to 0): they are not imported
    and keep scale 1 in the new take (owner 2026-12-10: nothing is hidden by scale); the rest imports as before."""
    sysm = FBSystem()
    take = sysm.CurrentTake.Name
    job, ex = _export(ctx, take)
    _require_ok(ex)
    src = os.path.join(_work(ctx, "src"), "nan_hands.fbx")
    _nan_big_hands(ex.path, src)
    g = read_fbx(src)["globals"]
    nan = sorted(n for n, fr in g.items() if any(x != x for m in fr for x in m))
    assert set(BIG_HANDS) <= set(nan), "setup: the big hands are not NaN in the file (%s)" % nan[:6]
    res = im.import_fbx_as_take(src, work_dir=_work(ctx, "prep"))
    assert res.ok, "import failed: %s" % res.error
    assert sorted(res.invalid) == nan, "invalid %s, file NaN %s" % (res.invalid[:6], nan[:6])
    assert "keep their rest pose at scale 1" in res.message, res.message
    assert res.worst_cm <= TOL_CM and res.worst_rot <= TOL_ROT, "motion differs from the file: %s" % res.message
    sysm.CurrentTake = sc.find_take(res.take_name)
    for c in [b + "_CTRL" for b in BIG_HANDS]:
        for f in (res.start, res.stop):
            s = _scale_at(_marker(c), f)
            assert all(abs(v - 1.0) < 1e-6 for v in s), "%s scale at frame %d in the new take is %s" % (c, f, s)
    joints = sc.joints_of()
    bad = [n for n, per in sc.sample_globals(joints, sorted({res.start, res.stop})).items()
           if any(x != x for m in per for x in m)]
    assert not bad, "NaN in the new take: %s" % bad[:6]
    out = export_take(ExportJob(take_name=res.take_name, path=ctx.path_for(res.take_name), joints=joints))
    assert out.ok, "export of the imported take failed: %s" % out.error
    assert not out.warnings, "export warnings: %s" % out.warnings
    return res.message


# MARK: Test table

def all_tests() -> list:
    out = [
        ("F1:IMP:prep_own:Walk", "F1", lambda c: t_prep_own(c, "Walk")),
        ("new:IMP:prep_old", "new", t_prep_old),
        ("F1:IMP:prep_zup:Walk", "F1", lambda c: t_prep_zup(c, "Walk")),
        ("F1:IMP:round:Walk", "F1", lambda c: t_round_trip(c, "Walk")),
        ("F1:IMP:round:Swing", "F1", lambda c: t_round_trip(c, "Swing")),
        ("F1:IMP:weapon", "F1", t_f1_weapon),
        ("F1:IMP:joints_only", "F1", t_joints_only),
        ("F1:IMP:fail_paths", "F1", t_fail_paths),
        ("F1:IMP:fail_markers", "F1", lambda c: t_fail_midway(c, "Walk", "after_markers")),
        ("F1:IMP:fail_rig", "F1", lambda c: t_fail_midway(c, "Walk", "after_rig")),
        ("F1:IMP:twin", "F1", t_twin_f1),
        ("F1:IMP:draft", "F1", t_draft),
        ("real:IMP:round:Attack_01", "real", lambda c: t_round_trip(c, "Attack_01")),
        ("real:IMP:round:Emote_SwordPoint", "real", lambda c: t_round_trip(c, "Emote_SwordPoint")),
        ("real:IMP:fail_markers", "real", lambda c: t_fail_midway(c, "Attack_01", "after_markers")),
        ("real:IMP:fail_rig", "real", lambda c: t_fail_midway(c, "Attack_01", "after_rig")),
        ("real:IMP:twin:Attack_02", "real", lambda c: t_twin_real(c, "Attack_02")),
        ("real:IMP:rebase:Attack_01", "real", lambda c: t_rebase(c, "Attack_01", None)),
        ("real:IMP:rebase_static:Attack_02", "real", lambda c: t_rebase(c, "Attack_02", 0.0)),
        ("rig:IMP:old_into_rig", "rig", t_rig_old),
        ("rig:IMP:nan_hands_stay_visible", "rig", t_nan_hands_stay_visible),
    ]
    return out
