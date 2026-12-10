"""Unreal link tests: engine folder, project-root match, outcome per clip from import_log.json, the send policy (with fakes:
no editor and no Unreal process is ever started here) and the Unreal outcome in the model's export result lines."""
import json
import os
import shutil
import types

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import project as pj  # noqa: E402
from uebridge import scenefile as sf  # noqa: E402
from uebridge import unreal_link as ul  # noqa: E402
from uebridge.ui import model as m  # noqa: E402
from test_batch import make_project, open_in_project  # noqa: E402

GROUP = "== Attacks =="


# MARK: Helpers

class _Patch:
    """Temporarily replace module attributes."""

    def __init__(self, mod, **attrs):
        self.mod, self.attrs, self.saved = mod, attrs, {}

    def __enter__(self):
        for k, v in self.attrs.items():
            self.saved[k] = getattr(self.mod, k)
            setattr(self.mod, k, v)
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(self.mod, k, v)
        return False


def _fake_cfg(ctx, unreal=True) -> dict:
    root = os.path.join(ctx.out_dir, "link", ctx.test_id)
    if os.path.isdir(root):
        shutil.rmtree(root)
    os.makedirs(os.path.join(root, "Tools", "ue"))
    os.makedirs(os.path.join(root, "Saved", "X"))
    with open(os.path.join(root, "Tools", "ue", "imp.py"), "w") as f:
        f.write("# fake import script\n")
    cfg = {"root": pj.norm(root), "exchange_dir": "Saved/X", "exchange_dir_abs": pj.norm(os.path.join(root, "Saved", "X"))}
    if unreal:
        cfg["unreal"] = {"import_script": "Tools/ue/imp.py", "listen_hint": "HINT-TEXT"}
    return cfg


def _write_log(cfg, entries):
    with open(ul.log_path(cfg), "w", encoding="utf-8") as f:
        json.dump({"schema": 1, "entries": entries}, f)


def _boom(*_a, **_k):
    raise AssertionError("must not be called")


# MARK: Tests

def l1_engine_dir(ctx):
    root = os.environ.get("UEB_PROJECT_ROOT", "")
    saved = os.environ.pop(ul.ENV_ENGINE_DIR, None)
    try:
        info = "registry skipped (no -ProjectRoot)"
        if root:
            eng = ul.engine_dir({"root": pj.norm(root)})
            assert eng and os.path.isdir(os.path.join(eng, "Engine", "Binaries", "Win64")), "engine folder %r" % eng
            info = "registry -> %s" % eng
        other = os.path.join(ctx.out_dir, "link", "fake_engine")
        os.makedirs(other, exist_ok=True)
        os.environ[ul.ENV_ENGINE_DIR] = other
        got = ul.engine_dir({"root": pj.norm(root or ctx.out_dir)})
        assert got and os.path.normcase(os.path.abspath(got)) == os.path.normcase(os.path.abspath(other)), got
        assert ul.engine_dir({"root": pj.norm(ctx.out_dir)}) is not None   # env wins even without a .uproject
        del os.environ[ul.ENV_ENGINE_DIR]
        assert ul.engine_dir({"root": pj.norm(ctx.out_dir)}) is None, "no .uproject must give None"
        return info + "; env override wins"
    finally:
        os.environ.pop(ul.ENV_ENGINE_DIR, None)
        if saved is not None:
            os.environ[ul.ENV_ENGINE_DIR] = saved


def l2_same_root(ctx):
    assert ul.same_root("C:\\Proj\\Game\\", "c:/proj/game")
    assert ul.same_root("C:/Proj/Game", "C:\\PROJ\\GAME")
    assert not ul.same_root("C:/Proj/Game2", "C:/Proj/Game")
    assert not ul.same_root("", "")
    return "slashes, case, trailing slash"


def l3_outcomes(ctx):
    cfg = _fake_cfg(ctx)
    since = "2026-12-10T10:00:00Z"
    _write_log(cfg, [
        {"asset": "/Game/A/Old", "ok": True, "error": None, "imported_utc": "2026-12-10T09:59:59Z"},
        {"asset": "/Game/A/Same", "ok": True, "error": None, "imported_utc": "2026-12-10T10:00:00Z"},
        {"asset": "/Game/A/Two", "ok": True, "error": None, "imported_utc": "2026-12-10T10:00:01Z"},
        {"asset": "/Game/A/Two", "ok": False, "error": "md5 differs", "imported_utc": "2026-12-10T10:00:05Z"},
        {"asset": "/Game/A/Bad", "ok": False, "error": "no skeleton", "imported_utc": "2026-12-10T10:00:02Z"},
    ])
    # since with milliseconds: the log's whole seconds still count
    out = ul.read_outcomes(cfg, ["/Game/A/Old", "/Game/A/Same", "/Game/A/Two", "/Game/A/Bad", "/Game/A/None.None"],
                           "2026-12-10T10:00:00.400Z")
    assert out["/Game/A/Old"] == (False, ul.NO_REPORT), out
    assert out["/Game/A/Same"] == (True, ""), out
    assert out["/Game/A/Two"] == (False, "md5 differs"), out
    assert out["/Game/A/Bad"] == (False, "no skeleton"), out
    assert out["/Game/A/None.None"] == (False, ul.NO_REPORT), out
    os.remove(ul.log_path(cfg))
    assert ul.read_outcomes(cfg, ["/Game/A/Same"], since) == {"/Game/A/Same": (False, ul.NO_REPORT)}
    return "newer taken, older ignored, newest of two wins, missing reported"


def l4_policy(ctx):
    cfg = _fake_cfg(ctx)
    assets = ["/Game/A/X"]
    ok_editor = ul.LinkResult("editor", ok=True, message="in editor", per_asset={"/Game/A/X": (True, "")})
    ok_headless = ul.LinkResult("headless", ok=True, message="headless")
    found = {"node_id": "n1", "project_root": cfg["root"]}
    msgs = []
    # 1. editor answers
    with _Patch(ul, find_editor=lambda c, t: found, editor_processes=lambda: ["UnrealEditor.exe"],
                import_in_editor=lambda *a, **k: ok_editor, import_headless=_boom, start_headless=_boom):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "editor" and r.ok, r
    # 2. no editor process at all
    with _Patch(ul, find_editor=lambda c, t: None, editor_processes=lambda: [], import_in_editor=_boom,
                import_headless=lambda *a, **k: ok_headless, start_headless=_boom):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "headless" and r.ok, r
        r = ul.send(cfg, assets, allow_headless=False)
        assert r.how == "queued" and "Unreal is closed" in r.message, r
        msgs.append(r.message)
    # 2b. no wait: only started
    proc = types.SimpleNamespace(poll=lambda: None)
    with _Patch(ul, find_editor=lambda c, t: None, editor_processes=lambda: [], import_in_editor=_boom,
                import_headless=_boom, start_headless=lambda c: proc):
        r = ul.send(cfg, assets, allow_headless=True, wait=False)
        assert r.how == "headless" and r.proc is proc and r.since_utc, r
    # 3. a process runs but no editor answers: never headless
    with _Patch(ul, find_editor=lambda c, t: None, editor_processes=lambda: ["UnrealEditor.exe"], import_in_editor=_boom,
                import_headless=_boom, start_headless=_boom):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "queued" and "did not answer" in r.message and "Tools/ue/imp.py" in r.message, r
        assert r.message.endswith("HINT-TEXT"), r.message
        msgs.append(r.message)
    # no unreal block
    r = ul.send(_fake_cfg(ctx, unreal=False), assets, allow_headless=True)
    assert r.how == "off" and "no unreal block" in r.message, r

    # an import that raises -> error, never an exception
    def raiser(*_a, **_k):
        raise RuntimeError("socket gone")
    with _Patch(ul, find_editor=lambda c, t: found, editor_processes=lambda: [], import_in_editor=raiser):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "error" and "socket gone" in r.message and not r.ok, r
    with _Patch(ul, find_editor=raiser):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "error", r
    # missing script
    cfg2 = _fake_cfg(ctx)
    cfg2["unreal"]["import_script"] = "Tools/ue/missing.py"
    r = ul.send(cfg2, assets, allow_headless=True)
    assert r.how == "error" and "missing.py" in r.message, r
    # headless with a bad setup (no .uproject) -> error, no process
    with _Patch(ul, find_editor=lambda c, t: None, editor_processes=lambda: []):
        r = ul.send(cfg, assets, allow_headless=True)
        assert r.how == "error" and "background" in r.message, r
    return " || ".join(msgs)


def l5_model(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    data = sf.load(scene)
    data["groups"][GROUP] = {"game_path": "/Game/Test/F1", "family": "action"}
    sf.save(scene, data)
    model = m.BridgeModel()
    model.reload()
    assert not model.error, model.error
    calls = []

    def fake(cfg, assets, allow_headless, wait=True):
        calls.append((list(assets), allow_headless, wait))
        return ul.LinkResult("editor", ok=False, message="SUMMARY", per_asset={
            "/Game/Test/F1/Idle": (True, ""), "/Game/Test/F1/Walk": (False, "md5 differs")})
    model.unreal_send = fake
    lines = model.export(["Idle", "Walk"], queue=True, send=True, allow_headless=False)
    assert calls == [(["/Game/Test/F1/Idle", "/Game/Test/F1/Walk"], False, True)], calls
    texts = [l.text for l in lines]
    assert len(lines) == 3, texts
    assert lines[0].ok and texts[0].endswith("; Unreal: imported"), texts
    assert texts[1].endswith("; Unreal: FAILED: md5 differs"), texts
    assert lines[2].take == "" and not lines[2].ok and lines[2].text == "Unreal: SUMMARY", texts

    # queued
    model.unreal_send = lambda cfg, assets, allow_headless, wait=True: ul.LinkResult("queued", message="Q")
    lines = model.export(["Idle"], queue=True, send=True)
    assert lines[0].text.endswith("; Unreal: waiting in the queue") and lines[1].ok and lines[1].text == "Unreal: Q", \
        [l.text for l in lines]
    # send off / queue off: no call
    model.unreal_send = _boom
    assert len(model.export(["Idle"], queue=True, send=False)) == 1
    assert len(model.export(["Idle"], queue=False, send=True)) == 1

    # background: started, then finished through finish_unreal
    state = {"code": None}
    proc = types.SimpleNamespace(poll=lambda: state["code"])
    model.unreal_send = lambda cfg, assets, allow_headless, wait=True: ul.LinkResult(
        "headless", message="Importing in the background...", proc=proc, since_utc="2026-12-10T10:00:00Z")
    lines = model.export(["Idle"], queue=True, send=True, wait=False)
    assert model.pending_link is not None and lines[0].text.endswith("importing in the background..."), \
        [l.text for l in lines]
    assert model.finish_unreal() is None, "finished while the process runs"
    state["code"] = 0
    done = ul.LinkResult("headless", ok=True, message="DONE", per_asset={"/Game/Test/F1/Idle": (True, "")})
    with _Patch(ul, finish_headless=lambda cfg, p, since, assets, t0=None: done):
        lines = model.finish_unreal()
    assert lines and lines[0].text.endswith("; Unreal: imported") and lines[-1].text == "Unreal: DONE" and lines[-1].ok, \
        [l.text for l in (lines or [])]
    assert model.pending_link is None and len(lines) == 2, [l.text for l in lines]
    return "imported / failed / queued / background lines"


def l6_window_background(ctx):
    from test_ui import _close, _win
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    data = sf.load(scene)
    data["groups"][GROUP] = {"game_path": "/Game/Test/F1", "family": "action"}
    sf.save(scene, data)
    w = _win()
    w.send_cb.setChecked(True)
    w.headless_cb.setChecked(True)
    state = {"code": None}
    proc = types.SimpleNamespace(poll=lambda: state["code"])
    seen = []

    def fake(cfg, assets, allow_headless, wait=True):
        seen.append((allow_headless, wait))
        return ul.LinkResult("headless", message="Importing in the background...", proc=proc, since_utc="2026-12-10T10:00:00Z")
    w.model.unreal_send = fake
    lines = w.export_takes(["Idle"])
    assert seen == [(True, False)], seen
    assert w._link_timer.isActive() and not w.export_btn.isEnabled(), "no background poll / export not blocked"
    assert w.export_takes(["Idle"]) == [], "a second export ran during the background import"
    assert w.poll_unreal() is None
    state["code"] = 0
    done = ul.LinkResult("headless", ok=True, message="DONE", per_asset={"/Game/Test/F1/Idle": (True, "")})
    with _Patch(ul, finish_headless=lambda cfg, p, since, assets, t0=None: done):
        lines = w.poll_unreal()
    assert lines and not w._link_timer.isActive() and w.export_btn.isEnabled(), lines
    texts = [w.results.item(i).text() for i in range(w.results.count())]
    assert len(texts) == 2 and texts[0].endswith("; Unreal: imported") and texts[1].endswith("Unreal: DONE"), texts
    _close(w)
    return "background import polled and shown"


def all_tests() -> list:
    return [
        ("new:L1:engine_dir", "new", l1_engine_dir),
        ("new:L2:same_root", "new", l2_same_root),
        ("new:L3:outcomes", "new", l3_outcomes),
        ("new:L4:send_policy", "new", l4_policy),
        ("F1:L5:model_lines", "F1", l5_model),
        ("F1:L6:window_background", "F1", l6_window_background),
    ]
