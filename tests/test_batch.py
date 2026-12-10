"""Batch layer tests: project config + mirror rule, take conventions, per-scene data, sidecar, queue, plan + run.

Every test builds its own fake project tree (a copy of the real uebridge_project.json) under the run folder, so nothing is
written into the real project. Scene tests open a COPY of the scene inside that tree so config discovery works.
"""
import hashlib
import json
import os
import shutil
import stat

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import BridgeError  # noqa: E402
from uebridge import batch  # noqa: E402
from uebridge import project as pj  # noqa: E402
from uebridge import scene as sc  # noqa: E402
from uebridge import scenefile as sf  # noqa: E402
from uebridge.fbxfile import read_fbx  # noqa: E402
from uebridge.takes import mirror_group_label, parse_takes  # noqa: E402

REAL_CONFIG = os.environ.get("UEB_PROJECT_CONFIG",
                             r"C:\Morris\Gamedev\UnrealEngineProjects\LumiFrog\Tools\motionbuilder\uebridge_project.json")
_FALLBACK_CONFIG = {"schema": 1, "name": "Fake", "fps": 30, "game_root": "/Game", "content_dir": "Content",
                    "export_root": "Source_offlineArt/Animation/AnimExport/Game", "exchange_dir": "Saved/UEBridge",
                    "pair_suffix": "_1P", "skeleton": "/Game/Characters/Player/Base/MC_Skinned_Skeleton",
                    "listing": {"roots": ["/Game/Characters"], "must_contain": "/Animations/"},
                    "camera": {"families": {"action": "act", "bob": "bob"}}}
SCENE_REL = "Source_offlineArt/Animation/Scenes"
F1_GROUP = "== Attacks =="
F1_PATH = "/Game/Test/F1"
CONTRACT_FIELDS = ["schema", "tool", "scene", "take", "asset", "kind", "pair_asset", "start", "stop", "frame_count", "fps",
                   "joint_count", "joint_hash", "skeleton", "camera_family", "curves", "exported_utc", "fbx_bytes", "fbx_md5"]


# MARK: Helpers

def _raises(fn, *needles):
    try:
        fn()
    except BridgeError as e:
        msg = str(e)
        for n in needles:
            assert n.lower() in msg.lower(), "error %r does not mention %r" % (msg, n)
        return msg
    raise AssertionError("no BridgeError (wanted one mentioning %s)" % (needles,))


def make_project(ctx) -> str:
    root = os.path.join(ctx.out_dir, "batch", ctx.test_id, "proj")
    if os.path.isdir(root):
        _make_writable(root)
        shutil.rmtree(root)
    cfg_dir = os.path.join(root, "Tools", "motionbuilder")
    os.makedirs(cfg_dir)
    dst = os.path.join(cfg_dir, "uebridge_project.json")
    if os.path.isfile(REAL_CONFIG):
        shutil.copy2(REAL_CONFIG, dst)
    else:
        with open(dst, "w") as f:
            json.dump(_FALLBACK_CONFIG, f)
    return root


def _make_writable(folder):
    for dp, _dn, fns in os.walk(folder):
        for fn in fns:
            os.chmod(os.path.join(dp, fn), stat.S_IWRITE | stat.S_IREAD)


def open_in_project(ctx, root: str) -> str:
    """Copy the test's scene (and its .fbm) into the fake project and open the copy."""
    folder = os.path.join(root, *SCENE_REL.split("/"))
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, os.path.basename(ctx.scene_path))
    shutil.copy2(ctx.scene_path, dst)
    fbm = os.path.splitext(ctx.scene_path)[0] + ".fbm"
    if os.path.isdir(fbm):
        shutil.copytree(fbm, os.path.splitext(dst)[0] + ".fbm", dirs_exist_ok=True)
    assert FBApplication().FileOpen(dst, False), "FileOpen failed: %s" % dst
    return dst


def set_group(scene_path, group, game_path, family="action"):
    data = sf.load(scene_path)
    data["groups"][group] = {"game_path": game_path, "family": family}
    sf.save(scene_path, data)


def copy_take(src_name, new_name, span=None):
    sysm = FBSystem()
    cur = sysm.CurrentTake
    src = sc.find_take(src_name)
    new = src.CopyTake(new_name)
    if span:
        new.LocalTimeSpan = FBTimeSpan(sc.frame_time(span[0]), sc.frame_time(span[1]))
    sysm.CurrentTake = cur
    return new


def fake_curves():
    calls = []

    def provider(job, joints):
        calls.append(job.take.name)
        n = job.stop - job.start + 1
        return {"act_x": [0.25 * i for i in range(n)], "act_pitch": [-1.0 + 0.1 * i for i in range(n)]}
    return provider, calls


def no_curves(job, joints):
    raise AssertionError("curve provider called for a 3P take %s" % job.take.name)


def check_sidecar(job, cfg, joints_in_scene):
    assert os.path.isfile(job.fbx), "no file at %s" % job.fbx
    assert pj.norm(job.fbx) == pj.asset_to_fbx(cfg, job.asset), "file %s not at the mirrored path" % job.fbx
    side = json.load(open(pj.sidecar_path(job.fbx), encoding="utf-8"))
    assert list(side) == CONTRACT_FIELDS, "sidecar fields %s" % list(side)
    assert side["fbx_md5"] == pj.md5_file(job.fbx), "sidecar md5 differs from the file"
    assert side["fbx_bytes"] == os.path.getsize(job.fbx)
    d = read_fbx(job.fbx, matrices=False)
    assert side["frame_count"] == len(d["frames"]), "frame_count %s, file has %d frames" % (side["frame_count"], len(d["frames"]))
    file_joints = d["types"]["skeleton"]["names"]
    assert side["joint_hash"] == pj.joint_hash(file_joints), "joint_hash differs from the file's joint order"
    assert side["joint_hash"] == pj.joint_hash(joints_in_scene)
    assert side["joint_count"] == len(file_joints)
    assert side["asset"] == job.asset and side["take"] == job.take.name and side["kind"] == job.kind
    assert side["fps"] == 30.0 and side["skeleton"] == cfg["skeleton"]
    return side, d


# MARK: Pure tests ("new" scene)

def p1_config_and_mirror(ctx):
    root = make_project(ctx)
    deep = os.path.join(root, "Source_offlineArt", "Animation", "Scenes", "Sub")
    os.makedirs(deep)
    assert pj.norm(pj.find_project_root(deep)) == pj.norm(root)
    cfg = pj.load_config(pj.find_project_root(os.path.join(deep, "x.fbx")))
    fbx = pj.asset_to_fbx(cfg, "/Game/A/B/Name")
    want = pj.norm(os.path.join(root, "Source_offlineArt/Animation/AnimExport/Game/A/B/Name.fbx"))
    assert fbx == want, "%s != %s" % (fbx, want)
    assert pj.fbx_to_asset(cfg, fbx) == "/Game/A/B/Name"
    assert pj.fbx_to_asset(cfg, fbx.replace("/", "\\")) == "/Game/A/B/Name"
    assert pj.asset_to_fbx(cfg, "/Game/A/B/Name.Name") == want
    assert pj.sidecar_path(fbx) == fbx + ".json"
    for bad in ("/Other/A/Name", "/Game", "/Game/", "/Game/../X", "/Game/A//B", "Game/A"):
        _raises(lambda b=bad: pj.asset_to_fbx(cfg, b))
    _raises(lambda: pj.fbx_to_asset(cfg, os.path.join(root, "Elsewhere", "X.fbx")), "export root")
    _raises(lambda: pj.fbx_to_asset(cfg, want[:-4] + ".txt"), ".fbx")
    nowhere = os.path.join(ctx.out_dir, "batch", ctx.test_id, "noproj")
    os.makedirs(nowhere, exist_ok=True)
    m1 = _raises(lambda: pj.find_project_root(nowhere), "no project config")
    cfg_file = os.path.join(root, "Tools", "motionbuilder", "uebridge_project.json")
    with open(cfg_file, "w") as f:
        f.write('{"export_root": "x",')
    m2 = _raises(lambda: pj.load_config(root), "not valid JSON", "line")
    with open(cfg_file, "w") as f:
        json.dump({"export_root": "x"}, f)
    m3 = _raises(lambda: pj.load_config(root), "exchange_dir", "skeleton")
    return "%s | %s | %s" % (m1[:60], m2[-60:], m3[-50:])


def p2_asset_names(ctx):
    assert pj.asset_name_for_take("Attack 01") == "Attack_01"
    assert pj.asset_name_for_take("Attack-02 Heavy") == "Attack_02_Heavy"
    assert pj.asset_name_for_take("Swing_1P", "MC_") == "MC_Swing_1P"
    m = _raises(lambda: pj.asset_name_for_take("Bad!Name."), "'!'", "'.'")
    _raises(lambda: pj.asset_name_for_take("\u00dcber"), "\u00dc")
    _raises(lambda: pj.asset_name_for_take(""))
    return m


def p3_parse_takes(ctx):
    names = ["Idle", "== Attacks ==", "Swing", "Old [X]", "Old2 [X] ", "-- not a header", "== Attacks 1P ==", "Swing_1P"]
    t = parse_takes(names)
    got = [(x.name, x.is_header, x.group, x.group_label, x.skip, x.kind, x.pair_name) for x in t]
    want = [("Idle", False, "", "", False, "3P", None),
            ("== Attacks ==", True, "== Attacks ==", "Attacks", False, "3P", None),
            ("Swing", False, "== Attacks ==", "Attacks", False, "3P", None),
            ("Old [X]", False, "== Attacks ==", "Attacks", True, "3P", None),
            ("Old2 [X] ", False, "== Attacks ==", "Attacks", True, "3P", None),
            ("-- not a header", False, "== Attacks ==", "Attacks", False, "3P", None),
            ("== Attacks 1P ==", True, "== Attacks 1P ==", "Attacks 1P", False, "3P", None),
            ("Swing_1P", False, "== Attacks 1P ==", "Attacks 1P", False, "1P", "Swing")]
    for g, w in zip(got, want):
        assert g == w, "parse %r: got %s, want %s" % (w[0], g, w)
    assert len(got) == len(want)
    assert mirror_group_label("Attacks 1P") == "Attacks"
    assert mirror_group_label("Attacks") is None
    return "%d takes parsed" % len(t)


def p4_scenefile(ctx):
    root = make_project(ctx)
    scene = os.path.join(root, "S", "MyScene.fbx")
    os.makedirs(os.path.dirname(scene))
    path = sf.path_for(scene)
    assert os.path.basename(path) == "MyScene.uebridge.json"
    d = sf.load(scene)
    assert d == sf.defaults(), "defaults %s" % d
    d["groups"]["== A =="] = {"game_path": "/Game/X", "family": "bob"}
    for i in range(25):
        sf.add_history(d, "Walk", {"utc": str(i), "ok": True})
    hist = d["takes"]["Walk"]["history"]
    assert [h["utc"] for h in hist] == [str(i) for i in range(5, 25)], "history %s" % [h["utc"] for h in hist]
    sf.save(scene, d)
    d2 = sf.load(scene)
    assert d2 == d, "roundtrip differs"
    assert not [f for f in os.listdir(os.path.dirname(path)) if ".tmp" in f], "temp file left"
    with open(path, "w") as f:
        f.write('{"schema": 1, "groups": {')
    msg = _raises(lambda: sf.load(scene), "not valid JSON")
    with open(path) as f:
        assert f.read() == '{"schema": 1, "groups": {', "load changed the unreadable file"
    sf.save(scene, d)
    broken = [f for f in os.listdir(os.path.dirname(path)) if ".broken-" in f]
    assert len(broken) == 1, "moved-aside files: %s" % broken
    with open(os.path.join(os.path.dirname(path), broken[0])) as f:
        assert f.read() == '{"schema": 1, "groups": {', "the broken file's content was not kept"
    assert sf.load(scene) == d
    return "%s; moved aside to %s" % (msg[-50:], broken[0])


def p5_resolve(ctx):
    cfg = pj.load_config(make_project(ctx))
    takes = parse_takes(["Idle", "== Attacks ==", "Swing", "== Attacks 1P ==", "Swing_1P", "== Loco 1P ==", "Run_1P"])
    T = {t.name: t for t in takes}
    d = sf.defaults()
    d["groups"]["== Attacks =="] = {"game_path": "/Game/X/Attacks", "family": "bob"}
    assert sf.resolve_asset(cfg, d, T["Swing"], takes) == "/Game/X/Attacks/Swing"
    assert sf.resolve_asset(cfg, d, T["Swing_1P"], takes) == "/Game/X/Attacks/Swing_1P", "1P group fallback"
    _raises(lambda: sf.resolve_asset(cfg, d, T["Idle"], takes), "no game folder", "(no group)")
    _raises(lambda: sf.resolve_asset(cfg, d, T["Run_1P"], takes), "no game folder", "Loco 1P")
    d["default_game_path"] = "/Game/Default"
    assert sf.resolve_asset(cfg, d, T["Idle"], takes) == "/Game/Default/Idle"
    assert sf.resolve_asset(cfg, d, T["Run_1P"], takes) == "/Game/Default/Run_1P"
    d["groups"]["== Attacks 1P =="] = {"game_path": "/Game/X/FP", "family": ""}
    assert sf.resolve_asset(cfg, d, T["Swing_1P"], takes) == "/Game/X/FP/Swing_1P", "own 1P group path wins"
    d["prefix"] = "MC_"
    assert sf.resolve_asset(cfg, d, T["Swing"], takes) == "/Game/X/Attacks/MC_Swing"
    d["takes"]["Swing"] = {"checked": True, "asset": "/Game/Override/Thing", "history": []}
    assert sf.resolve_asset(cfg, d, T["Swing"], takes) == "/Game/Override/Thing"
    d["takes"]["Swing"]["asset"] = "/Engine/Thing"
    _raises(lambda: sf.resolve_asset(cfg, d, T["Swing"], takes), "not under")
    assert sf.family_for(d, T["Swing"], cfg, takes) == "bob"
    assert sf.family_for(d, T["Swing_1P"], cfg, takes) == "bob", "1P group without family falls back to the 3P group's"
    assert sf.family_for(d, T["Idle"], cfg, takes) == "act"
    return "ok"


def p6_sidecar(ctx):
    root = make_project(ctx)
    cfg = pj.load_config(root)
    fbx = pj.asset_to_fbx(cfg, "/Game/A/Swing_1P")
    os.makedirs(os.path.dirname(fbx))
    blob = b"fake fbx bytes" * 100
    with open(fbx, "wb") as f:
        f.write(blob)
    s = pj.build_sidecar(cfg, fbx, os.path.join(root, "S.fbx"), "Swing_1P", "/Game/A/Swing_1P", "1P", "/Game/A/Swing",
                         100, 125, 30.0, ["root", "pelvis"], camera_family="act", curves=["act_x", "act_pitch"])
    assert list(s) == CONTRACT_FIELDS, "fields %s" % list(s)
    assert s["fbx_md5"] == hashlib.md5(blob).hexdigest() and s["fbx_bytes"] == len(blob)
    assert s["frame_count"] == 26 and s["joint_count"] == 2
    assert s["joint_hash"] == hashlib.md5(b"root\npelvis").hexdigest()
    assert s["curves"] == ["act_pitch", "act_x"] and s["camera_family"] == "act" and s["pair_asset"] == "/Game/A/Swing"
    assert s["tool"].startswith("uebridge ") and s["exported_utc"].endswith("Z")
    s3 = pj.build_sidecar(cfg, fbx, None, "Swing", "/Game/A/Swing", "3P", None, 0, 0, 30.0, ["root"], camera_family="act")
    assert s3["camera_family"] is None and s3["pair_asset"] is None and s3["frame_count"] == 1
    path = pj.write_sidecar(fbx, s)
    assert json.load(open(path)) == s
    return "ok"


def p7_queue(ctx):
    cfg = pj.load_config(make_project(ctx))
    assert pj.load_queue(cfg) == []
    a = pj.queue_import(cfg, "/Game/A/X", "C:\\t\\X.fbx", "C:\\t\\X.fbx.json")
    pj.queue_import(cfg, "/Game/A/Y", "C:/t/Y.fbx", "C:/t/Y.fbx.json")
    b = pj.queue_import(cfg, "/Game/A/X", "C:/t/X2.fbx", "C:/t/X2.fbx.json")
    items = pj.load_queue(cfg)
    assert [i["asset"] for i in items] == ["/Game/A/Y", "/Game/A/X"], items
    assert items[-1] == b and items[-1]["fbx"] == "C:/t/X2.fbx", "replaced item %s" % items[-1]
    assert set(a) == {"asset", "fbx", "sidecar", "queued_utc"}
    raw = json.load(open(pj.queue_path(cfg)))
    assert raw["schema"] == 1
    assert not [f for f in os.listdir(cfg["exchange_dir_abs"]) if ".tmp" in f], "temp file left"
    with open(pj.queue_path(cfg), "w") as f:
        f.write("not json")
    _raises(lambda: pj.queue_import(cfg, "/Game/A/Z", "C:/t/Z.fbx", "C:/t/Z.fbx.json"), "not valid JSON")
    assert open(pj.queue_path(cfg)).read() == "not json", "a broken queue was overwritten"
    return "ok"


def p8_list_anims(ctx):
    root = make_project(ctx)
    cfg = pj.load_config(root)
    files = ["Characters/Player/Animations/Jog.uasset", "Characters/Player/Animations/Sub/Hit.uasset",
             "Characters/Player/Meshes/Body.uasset", "Other/Animations/X.uasset", "Characters/Player/Animations/notes.txt"]
    for rel in files:
        p = os.path.join(root, "Content", *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
    jog_fbx = pj.asset_to_fbx(cfg, "/Game/Characters/Player/Animations/Jog")
    os.makedirs(os.path.dirname(jog_fbx))
    open(jog_fbx, "w").close()
    lst = pj.list_game_animations(cfg)
    got = [(e["asset"], e["source"], e["fbx_exists"]) for e in lst]
    want = [("/Game/Characters/Player/Animations/Jog", "listing", True),
            ("/Game/Characters/Player/Animations/Sub/Hit", "listing", False)]
    assert got == want, "listing %s" % got
    assert lst[0]["fbx"] == jog_fbx
    pj.write_json_atomic(os.path.join(cfg["exchange_dir_abs"], "anim_index.json"), {"schema": 1, "written_utc": "x", "assets": [
        {"asset": "/Game/Characters/Player/Animations/Jog", "class": "AnimSequence", "skeleton": "/Game/S", "frames": 40,
         "fps": 30.0, "length_s": 1.3, "curves": ["c"]},
        {"asset": "/Game/Characters/Npc/Animations/Wave.Wave", "class": "AnimSequence", "skeleton": "/Game/S", "frames": 2,
         "fps": 30.0, "length_s": 0.03, "curves": []}]})
    lst = pj.list_game_animations(cfg)
    got = [(e["asset"], e["source"], e["fbx_exists"], e.get("frames")) for e in lst]
    want = [("/Game/Characters/Npc/Animations/Wave", "index", False, 2),
            ("/Game/Characters/Player/Animations/Jog", "index", True, 40)]
    assert got == want, "index %s" % got
    return "listing 2, index 2"


# MARK: Scene tests

def t9_full_batch(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    set_group(scene, F1_GROUP, F1_PATH)
    before = sc.snapshot()
    cfg, data, jobs = batch.plan()  # scene path from FBApplication().FBXFileName
    names = [j.take.name for j in jobs]
    assert names == ["Idle", "Walk", "Swing", "HipTurn"], "jobs %s (headers and [X] must give none)" % names
    assert all(not j.problems for j in jobs), {j.take.name: j.problems for j in jobs if j.problems}
    calls = []
    res = batch.run(cfg, data, jobs, progress=lambda i, n, j, r: calls.append((i, n, j.take.name, r is None)),
                    curve_provider=no_curves)
    assert len(calls) == 2 * len(jobs) and calls[0] == (0, 4, "Idle", True) and calls[1][3] is False, calls[:2]
    joint_names = [j.LongName for j in sc.joints_of()]
    timings = []
    for job, r in res:
        assert r.ok, "%s failed: %s" % (job.take.name, r.error)
        assert job.asset == F1_PATH + "/" + job.take.name
        side, _d = check_sidecar(job, cfg, joint_names)
        assert side["kind"] == "3P" and side["camera_family"] is None and side["curves"] == []
        timings.append("%s %.2fs" % (job.take.name, r.seconds))
    q1 = pj.load_queue(cfg)
    assert sorted(i["asset"] for i in q1) == sorted(j.asset for j in jobs), "queue %s" % q1
    assert all(i["fbx"] == pj.asset_to_fbx(cfg, i["asset"]) and i["sidecar"] == i["fbx"] + ".json" for i in q1)
    cfg, data, jobs = batch.plan(scene)
    res2 = batch.run(cfg, data, jobs, curve_provider=no_curves)
    assert all(r.ok for _j, r in res2)
    data = sf.load(scene)
    for j in jobs:
        h = data["takes"][j.take.name]["history"]
        assert len(h) == 2 and all(e["ok"] for e in h), "%s history %s" % (j.take.name, h)
        assert set(h[0]) == {"utc", "ok", "fbx", "frames", "seconds", "error"}
    q2 = pj.load_queue(cfg)
    assert len(q2) == len(jobs) and all(a["queued_utc"] >= b["queued_utc"] for a, b in
                                        zip(sorted(q2, key=lambda i: i["asset"]), sorted(q1, key=lambda i: i["asset"])))
    after = sc.snapshot()
    diff = sc.diff_snapshots(before, after)
    assert not diff, "scene changed by the batch: %s" % diff
    assert not [t for t in after["takes"] if t[0].startswith(sc.TEMP_TAKE_PREFIX)]
    return "4 jobs x 2 runs; %s; snapshot %d curves %d poses identical" % (", ".join(timings), len(before["curves"]),
                                                                          len(before["poses"]))


def t10_pairing(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    set_group(scene, F1_GROUP, F1_PATH)
    copy_take("Swing", "Swing_1P")
    copy_take("Walk", "Walk_1P", span=(0, 35))
    ghost = FBTake("Ghost_1P")
    FBSystem().Scene.Takes.append(ghost)
    before = sc.snapshot()
    cfg, data, jobs = batch.plan(scene, only=["Swing", "Swing_1P", "Walk_1P", "Ghost_1P"])
    J = {j.take.name: j for j in jobs}
    s1 = J["Swing_1P"]
    assert s1.kind == "1P" and not s1.problems and s1.pair_asset == F1_PATH + "/Swing", (s1.kind, s1.problems, s1.pair_asset)
    # a first-person take with another range than its third-person take, and one without any: both export
    w, g = J["Walk_1P"], J["Ghost_1P"]
    assert not w.problems and w.pair_asset == F1_PATH + "/Walk", (w.problems, w.pair_asset)
    assert not g.problems and g.pair_asset is None, (g.problems, g.pair_asset)
    provider, calls = fake_curves()
    res = dict((j.take.name, r) for j, r in batch.run(cfg, data, jobs, curve_provider=provider))
    assert sorted(calls) == ["Ghost_1P", "Swing_1P", "Walk_1P"], "provider calls %s" % calls
    assert res["Swing"].ok and res["Swing_1P"].ok, (res["Swing"].error, res["Swing_1P"].error)
    for n, pair in (("Walk_1P", F1_PATH + "/Walk"), ("Ghost_1P", None)):
        assert res[n].ok, (n, res[n].error)
        assert os.path.isfile(J[n].fbx), "%s was not written" % J[n].fbx
        sj = json.load(open(J[n].fbx + ".json", encoding="utf-8"))
        assert sj["kind"] == "1P" and sj["pair_asset"] == pair, (n, sj["kind"], sj["pair_asset"])
    joints = sc.joints_of()
    side, d = check_sidecar(s1, cfg, [j.LongName for j in joints])
    assert side["pair_asset"] == F1_PATH + "/Swing" and side["camera_family"] == "act", side
    assert side["curves"] == ["act_pitch", "act_x"], side["curves"]
    want = provider(s1, joints)
    del calls[:]
    props = {p["name"]: p for p in d["user_props"].get(joints[0].LongName, [])}
    worst = 0.0
    for name, values in want.items():
        assert name in props and props[name]["animated"], "curve %s missing/not animated on %s: %s" % (
            name, joints[0].LongName, sorted(props))
        worst = max([worst] + [abs(a - b) for a, b in zip(values, props[name]["values"])])
        assert len(props[name]["values"]) == len(values)
    assert worst <= 1e-4, "curve values off by %g" % worst
    assert sorted(i["asset"] for i in pj.load_queue(cfg) if i["asset"].endswith("_1P")) == sorted(
        J[n].asset for n in ("Swing_1P", "Walk_1P", "Ghost_1P"))
    diff = sc.diff_snapshots(before, sc.snapshot())
    assert not diff, "scene changed: %s" % diff
    return "Walk_1P (other range) and Ghost_1P (no 3P take) exported; pair_asset %s / %s" % (w.pair_asset, g.pair_asset)


def t8b_partial_failures(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    set_group(scene, F1_GROUP, F1_PATH)
    copy_take("Idle", "Bad!Take")
    cfg = pj.config_for_scene(scene)
    locked = pj.asset_to_fbx(cfg, F1_PATH + "/Walk")
    os.makedirs(os.path.dirname(locked), exist_ok=True)
    with open(locked, "w") as f:
        f.write("locked")
    os.chmod(locked, stat.S_IREAD)
    try:
        cfg, data, jobs = batch.plan(scene)
        J = {j.take.name: j for j in jobs}
        pw = "; ".join(J["Walk"].problems)
        pb = "; ".join(J["Bad!Take"].problems)
        assert "read-only" in pw, "Walk problems: %s" % pw
        assert "'!'" in pb, "Bad!Take problems: %s" % pb
        res = {j.take.name: r for j, r in batch.run(cfg, data, jobs, curve_provider=no_curves)}
        for n in ("Idle", "Swing", "HipTurn"):
            assert res[n].ok, "%s failed: %s" % (n, res[n].error)
        assert not res["Walk"].ok and not res["Bad!Take"].ok
        assert open(locked).read() == "locked", "the read-only file was overwritten"
        h = sf.load(scene)["takes"]["Walk"]["history"]
        assert len(h) == 1 and not h[0]["ok"] and "read-only" in h[0]["error"], h
        assert sorted(i["asset"].rsplit("/", 1)[1] for i in pj.load_queue(cfg)) == ["HipTurn", "Idle", "Swing"]
    finally:
        os.chmod(locked, stat.S_IWRITE | stat.S_IREAD)
    return "Walk: %s | Bad!Take: %s" % (pw[:70], pb[:110])


def tv_verify(ctx, take, expect_ok):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    set_group(scene, F1_GROUP, F1_PATH)
    cfg, data, jobs = batch.plan(scene, only=[take])
    (job, r), = batch.run(cfg, data, jobs, verify=True, curve_provider=no_curves)
    if expect_ok:
        assert r.ok, "verify failed on %s: %s" % (take, r.error)
        assert job.verify_message.startswith("verified"), job.verify_message
        assert os.path.isfile(job.fbx) and os.path.isfile(job.fbx + ".json")
        return job.verify_message
    assert not r.ok, "verify accepted %s: %s" % (take, job.verify_message)
    assert os.path.isfile(job.fbx + ".rejected") and not os.path.exists(job.fbx), "rejected file not kept/renamed"
    assert not os.path.exists(job.fbx + ".json") and pj.load_queue(cfg) == [], "a rejected file got a sidecar / queue item"
    h = sf.load(scene)["takes"][take]["history"]
    assert len(h) == 1 and not h[0]["ok"]
    return "rejected: " + r.error


def real_batch(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    data = sf.load(scene)
    data["default_game_path"] = "/Game/Characters/Player/Base/Animations/2h_Sword/Actions"
    sf.save(scene, data)
    before = sc.snapshot()
    cfg, data, jobs = batch.plan(scene, only=["Attack_01", "Emote_SwordPoint"])
    assert all(not j.problems for j in jobs), {j.take.name: j.problems for j in jobs}
    res = batch.run(cfg, data, jobs, verify=True, curve_provider=no_curves)
    joint_names = [j.LongName for j in sc.joints_of()]
    parts = []
    for job, r in res:
        assert r.ok, "%s: %s" % (job.take.name, r.error)
        check_sidecar(job, cfg, joint_names)
        parts.append("%s %d frames %.2fs (%s)" % (job.take.name, r.frame_count, r.seconds, job.verify_message[:60]))
    assert len(pj.load_queue(cfg)) == 2
    diff = sc.diff_snapshots(before, sc.snapshot())
    assert not diff, "scene changed: %s" % diff
    return "; ".join(parts)


def t6p_poses_detect(ctx):
    """The snapshot's `poses` must see a control moved without a key (what a value carried over between takes looks like)."""
    before = sc.snapshot()
    null = FBFindModelByLabelName("Null")
    assert null is not None, "fixture null missing"
    null.SetVector(FBVector3d(1, 2, 3), FBModelTransformationType.kModelTranslation, False)
    diff = sc.diff_snapshots(before, sc.snapshot())
    assert "poses_changed" in diff, "moving 'Null' was not seen: %s" % diff
    return "%d pose entries changed, first %s" % (diff["poses_changed"]["count"], diff["poses_changed"]["first"][0])


# MARK: Test table

def all_tests() -> list:
    return [
        ("new:P1:config_mirror", "new", p1_config_and_mirror),
        ("new:P2:asset_names", "new", p2_asset_names),
        ("new:P3:parse_takes", "new", p3_parse_takes),
        ("new:P4:scenefile", "new", p4_scenefile),
        ("new:P5:resolve", "new", p5_resolve),
        ("new:P6:sidecar", "new", p6_sidecar),
        ("new:P7:queue", "new", p7_queue),
        ("new:P8:list_anims", "new", p8_list_anims),
        ("F1:T9:batch", "F1", t9_full_batch),
        ("F1:T10:pairing", "F1", t10_pairing),
        ("F1:T8b:partial", "F1", t8b_partial_failures),
        ("F1:T6p:poses_detect", "F1", t6p_poses_detect),
        ("F1:TV:verify_Walk", "F1", lambda c: tv_verify(c, "Walk", True)),
        ("F1:TV:verify_HipTurn", "F1", lambda c: tv_verify(c, "HipTurn", False)),
        ("real:T9r:batch_verify", "real", real_batch),
    ]
