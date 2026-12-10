"""Regressions found by review runs: stale first frame, curve reads on upper layers, verify with a hidden big hand."""
import math
import os

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import batch, camera, export as ex, fbxfile, project as pj, scene as sc, scenefile as sf  # noqa: E402
from test_batch import make_project, open_in_project  # noqa: E402

CFG = pj.read_json(r"C:\Morris\Gamedev\UnrealEngineProjects\LumiFrog\Tools\motionbuilder\uebridge_project.json", None)


def _cam_cfg():
    if CFG:
        return CFG["camera"]
    from test_batch import _FALLBACK_CONFIG
    return _FALLBACK_CONFIG["camera"]


def r1_first_frame(ctx):
    """Camera curves read right after keys were set, with another take current: frame 0 must not be stale."""
    cam = _cam_cfg()
    camera.ensure_camera_rig(cam)
    start, stop = sc.take_span(sc.find_take("Attack_01"))
    n = stop - start + 1
    curves = {"act_z": [2.0 + 0.1 * i for i in range(n)], "act_pitch": [5.0] * n}
    camera.apply_curves("Attack_01", curves, "act", cam, start)
    FBSystem().CurrentTake = sc.find_take("Emote_SwordPoint")
    out = camera.curves_for_export("Attack_01", sc.joints_of(), start, stop, "act", cam)
    worst = max(max(abs(a - b) for a, b in zip(out[k], curves[k])) for k in curves)
    assert worst < 1e-3, "first values act_z %s act_pitch %s (worst %.4f)" % (out["act_z"][:2], out["act_pitch"][:2], worst)
    return "act_z[0] %.3f, act_pitch[0] %.3f, worst %.1e over %d frames" % (out["act_z"][0], out["act_pitch"][0], worst, n)


def r2_snapshot_is_read_only(ctx):
    """scene.snapshot before an export of the 4-layer take must not change what the take plots to."""
    joints = sc.joints_of()
    clean = ex.export_take(ex.ExportJob(take_name="Attack_02", path=ctx.path_for("Attack_02_clean"), joints=joints))
    assert clean.ok, clean.error
    before = sc.snapshot()
    again = ex.export_take(ex.ExportJob(take_name="Attack_02", path=ctx.path_for("Attack_02_after_snapshot"), joints=joints))
    assert again.ok, "export after a snapshot: %s" % again.error
    a = fbxfile.read_fbx(clean.path)["globals"]
    b = fbxfile.read_fbx(again.path)["globals"]
    worst = max(abs(x - y) for n in a for fa, fb in zip(a[n], b[n]) for x, y in zip(fa, fb))
    assert worst < 1e-4, "the file differs after a snapshot: worst %.6f" % worst
    diff = sc.diff_snapshots(before, sc.snapshot())
    assert not diff, "scene changed: %s" % str(diff)[:300]
    return "export after snapshot identical (worst %.1e); %d curve hashes, %d pose entries" % (
        worst, len(before["curves"]), len(before["poses"]))


def r3_verify_hidden_hand(ctx):
    """Batch export with Verify on while both big hands are hidden at scale 0: ok, warned, fingers not compared."""
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    FBPlayerControl().SetTransportFps(FBTimeMode.kFBTimeMode30Frames)
    take = FBSystem().CurrentTake
    take.LocalTimeSpan = FBTimeSpan(sc.frame_time(0), sc.frame_time(30))
    for name in ("big_hand_l_CTRL", "big_hand_r_CTRL"):
        m = [c for c in FBSystem().Scene.Components if isinstance(c, FBModelMarker) and c.Name == name][0]
        m.Scaling.SetAnimated(True)
        for c in m.Scaling.GetAnimationNode().Nodes:
            c.FCurve.EditClear()
            for f in (0, 30):
                c.FCurve.KeyAdd(sc.frame_time(f), 0.0)
    sc.preroll(0)
    data = sf.load(scene)
    data["default_game_path"] = "/Game/Test/Hidden"
    sf.save(scene, data)
    cfg, data, jobs = batch.plan(scene, only=[take.Name])
    assert jobs and not jobs[0].problems, jobs[0].problems if jobs else "no job"
    (job, res), = batch.run(cfg, data, jobs, scene, verify=True)
    assert res.ok, "export with verify and hidden hands failed: %s" % res.error
    assert len(res.warnings) == 2, res.warnings
    assert "not compared" in (job.verify_message or ""), job.verify_message
    g = fbxfile.read_fbx(job.fbx)["globals"]
    bad = [n for n, fr in g.items() if any(not math.isfinite(v) for m in fr for v in m)]
    assert not bad, bad[:5]
    assert os.path.isfile(job.sidecar)
    return job.verify_message[-110:]


def _cam_parts():
    comps = FBSystem().Scene.Components
    cam = [c for c in comps if isinstance(c, FBCamera) and c.Name == "Camera_1P"][0]
    ctrl = [c for c in comps if isinstance(c, FBModelMarker) and c.Name == "camera_CTRL"][0]
    return cam, ctrl


def _cam_check(label, cam_cfg):
    cam, ctrl = _cam_parts()
    sc.preroll(0)
    FBPlayerControl().Goto(sc.frame_time(0))
    FBSystem().Scene.Evaluate()
    m, k = FBMatrix(), FBMatrix()
    cam.GetMatrix(m)
    ctrl.GetMatrix(k)
    rest = cam_cfg["rest_cm"]
    want = (rest["right"], rest["up"], rest["forward"])  # stance: root at the origin, +X left/right 0, +Y up, +Z forward
    pos = [m[12], m[13], m[14]]
    assert max(abs(a - b) for a, b in zip(pos, want)) < 0.01, "%s: camera at %s, rest eye %s" % (label, pos, want)
    assert max(abs(m[12 + i] - k[12 + i]) for i in range(3)) < 1e-3, "%s: camera is not on camera_CTRL" % label
    # a MotionBuilder camera looks along its local +X; that must be the control's +Z (the character's forward)
    assert max(abs(m[i] - k[8 + i]) for i in range(3)) < 1e-4, "%s: camera looks along %s" % (label, [m[0], m[1], m[2]])
    return pos


def r4_camera_sits_on_control(ctx):
    """The camera must be AT camera_CTRL (the rest eye), look forward, survive save + reopen, and a misplaced one is repaired."""
    cam_cfg = _cam_cfg()
    camera.ensure_camera_rig(cam_cfg)
    pos = _cam_check("built", cam_cfg)
    out = ctx.path_for("camera_rig_saved")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    assert FBApplication().FileSave(out)
    assert FBApplication().FileOpen(out, False)
    _cam_check("reopened", cam_cfg)
    cam, _ = _cam_parts()
    cam.PropertyList.Find("RotationPivot").Data = FBVector3d(50, -100, 0)
    cam.PropertyList.Find("RotationOffset").Data = FBVector3d(-50, -20, -9)
    rep = camera.ensure_camera_rig(cam_cfg)
    assert any("placement" in u for u in rep["updated"]), rep
    _cam_check("repaired", cam_cfg)
    return "camera at (%.3f, %.3f, %.3f); same after reopen; misplaced camera repaired: %s" % (pos[0], pos[1], pos[2], rep["updated"])


def r5_gate_first_frame(ctx):
    """A gate / extra property keyed for the first time in this session: its first exported frame must not be the old value."""
    cam = _cam_cfg()
    camera.ensure_camera_rig(cam)
    # as in a scene made from the rig file: saved and reopened, the key-less properties are no longer animated
    out_scene = ctx.path_for("rig_saved_for_gates")
    os.makedirs(os.path.dirname(out_scene), exist_ok=True)
    assert FBApplication().FileSave(out_scene) and FBApplication().FileOpen(out_scene, False)
    start, stop = sc.take_span(sc.find_take("Attack_01"))
    n = stop - start + 1
    curves = {"act_x": [0.0] * n, "cam_proc_off": [1.0] * n, "fov_kick": [2.0 + 0.01 * i for i in range(n)]}
    camera.apply_curves("Attack_01", curves, "act", cam, start)
    FBSystem().CurrentTake = sc.find_take("Emote_SwordPoint")
    FBPlayerControl().Goto(sc.frame_time(5))
    FBSystem().Scene.Evaluate()
    out = camera.curves_for_export("Attack_01", sc.joints_of(), start, stop, "act", cam)
    for k in ("cam_proc_off", "fov_kick"):
        worst = max(abs(a - b) for a, b in zip(out[k], curves[k]))
        assert worst < 1e-4, "%s first values %s, wanted %s (worst %.4f)" % (k, out[k][:3], curves[k][:3], worst)
    return "cam_proc_off[0] %.3f, fov_kick[0] %.3f over %d frames" % (out["cam_proc_off"][0], out["fov_kick"][0], n)


def all_tests() -> list:
    return [
        ("real:R1:first_frame", "real", r1_first_frame),
        ("real:R2:snapshot_read_only", "real", r2_snapshot_is_read_only),
        ("rig:R3:verify_hidden_hand", "rig", r3_verify_hidden_hand),
        ("rig:R4:camera_on_control", "rig", r4_camera_sits_on_control),
        ("real:R5:gate_first_frame", "real", r5_gate_first_frame),
    ]
