"""UE Bridge window tests: the window is built headless (never shown) and driven through its methods.

Every scene test opens a COPY of its scene inside a fake project tree (test_batch.make_project / open_in_project).
"""
import os
import stat
import sys
import types

from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403
from PySide6 import QtCore, QtWidgets  # noqa: E402

from uebridge import project as pj  # noqa: E402
from uebridge import scene as sc  # noqa: E402
from uebridge import scenefile as sf  # noqa: E402
from uebridge.ui import model as m  # noqa: E402
from uebridge.ui import window as uw  # noqa: E402
from uebridge.ui import takeselect  # noqa: E402
from test_batch import copy_take, make_project, open_in_project  # noqa: E402

# CRITICAL: the window reads and writes QSettings (geometry, check boxes); tests use a throwaway ini, never the user's.
uw.SETTINGS_FILE = os.path.join(os.environ.get("UEB_OUT") or os.environ.get("TEMP", "."), "uebridge_test_settings.ini")

GROUP = "== Attacks =="
F1_TAKES = ["Idle", "Walk", "Swing", "Old [X]", "HipTurn"]
CHECKED = QtCore.Qt.CheckState.Checked


# MARK: Helpers

def _app():
    app = QtWidgets.QApplication.instance()
    assert app is not None, "no QApplication instance under mobupy"
    return app


def _win():
    _app()
    w = uw.BridgeWindow(None)
    w.confirm = lambda text: False
    w.send_cb.setChecked(False)  # never reach a real Unreal from a test (setChecked does not write the user's setting)
    return w


def _close(w):
    import shiboken6
    w.close()
    # WA_DeleteOnClose posts a deferred delete; without a running event loop it must be delivered by hand.
    QtWidgets.QApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)
    QtWidgets.QApplication.processEvents()
    assert not shiboken6.isValid(w), "window not deleted on close"


def _data(scene):
    return sf.load(scene)


class _Modules:
    """Temporarily replace uebridge submodules in sys.modules (None = simulate 'missing')."""

    def __init__(self, **mods):
        self.mods = {"uebridge." + k: v for k, v in mods.items()}
        self.saved = {}

    def __enter__(self):
        for k, v in self.mods.items():
            self.saved[k] = sys.modules.get(k, KeyError)
            sys.modules[k] = v
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is KeyError:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


# MARK: Tests

def ui1_list_and_folder(ctx):
    w = _win()  # the harness opened F1 outside any project
    assert w.stack.currentWidget() is w.message, "no message for a scene outside a project"
    assert "No project config" in w.message.text(), w.message.text()
    _close(w)

    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    w = _win()
    assert w.stack.currentWidget() is w.tabs, "tabs not shown: %s" % w.message.text()
    assert list(w.group_items) == [GROUP], "groups %s" % list(w.group_items)
    assert list(w.take_items) == F1_TAKES, "rows %s (the header must not be a row)" % list(w.take_items)
    old = w.take_items["Old [X]"]
    assert not (old.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled), "[X] take is enabled"
    assert old.checkState(0) != CHECKED, "[X] take is checked"
    assert w.headers[GROUP].count.text() == "4/4", w.headers[GROUP].count.text()
    idle = w.take_items["Idle"]
    assert "No game folder" in idle.text(3), "Idle col 3 %r" % idle.text(3)
    assert idle.foreground(3).color().name() == uw.RED.lower(), idle.foreground(3).color().name()
    assert w.take_items["Swing"].text(2) == "100-125", w.take_items["Swing"].text(2)

    err = w.set_group_folder(GROUP, "/Other/Place")
    assert err and "/Game" in err, "a folder outside /Game was accepted: %r" % err
    assert w.headers[GROUP].folder.property("invalid"), "invalid folder not marked"
    w.flush()
    assert not (_data(scene)["groups"].get(GROUP) or {}).get("game_path"), "invalid folder was saved"

    err = w.set_group_folder(GROUP, "/Game/Test/F1/")
    assert err is None, err
    w.flush()
    assert _data(scene)["groups"][GROUP]["game_path"] == "/Game/Test/F1", _data(scene)["groups"]
    for n in ("Idle", "Walk", "Swing", "HipTurn"):
        assert w.take_items[n].text(3) == "/Game/Test/F1/" + n, "%s -> %r" % (n, w.take_items[n].text(3))
        assert w.model.rows[n].problem is None, w.model.rows[n].problem
    assert w.headers[GROUP].folder.text() == "/Game/Test/F1"
    _close(w)
    return "groups and rows as in the scene; folder resolves and is saved"


def ui2_check_and_export(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    data = _data(scene)
    data["groups"][GROUP] = {"game_path": "/Game/Test/F1", "family": "action", "keep": "me"}
    data["extra_key"] = {"other": "tool"}
    sf.save(scene, data)
    w = _win()
    w.check_group(GROUP, False)
    assert w.headers[GROUP].count.text() == "0/4"
    for n in ("Idle", "Walk"):
        w.take_items[n].setCheckState(0, CHECKED)  # through the widget: itemChanged -> model
    assert w.headers[GROUP].count.text() == "2/4", w.headers[GROUP].count.text()
    w.flush()
    d = _data(scene)
    checked = {n: d["takes"][n]["checked"] for n in ("Idle", "Walk", "Swing", "HipTurn")}
    assert checked == {"Idle": True, "Walk": True, "Swing": False, "HipTurn": False}, checked
    assert d.get("extra_key") == {"other": "tool"} and d["groups"][GROUP].get("keep") == "me", "other data lost"

    lines = w.export_takes(None)
    assert [(l.take, l.ok) for l in lines] == [("Idle", True), ("Walk", True)], [(l.take, l.ok, l.text) for l in lines]
    cfg = pj.load_config(root)
    for n in ("Idle", "Walk"):
        fbx = pj.asset_to_fbx(cfg, "/Game/Test/F1/" + n)
        assert os.path.isfile(fbx) and os.path.isfile(pj.sidecar_path(fbx)), "missing %s or its sidecar" % fbx
    assert w.results.count() == 2 and "ok" in w.results.item(0).text(), [w.results.item(i).text() for i in range(w.results.count())]
    assert w.progress.value() == w.progress.maximum() == 2, (w.progress.value(), w.progress.maximum())
    w.results.setCurrentRow(0)
    assert w.open_btn.isEnabled(), "Open folder not enabled for a result line"
    assert pj.norm(w.result_folder()) == pj.norm(os.path.dirname(pj.asset_to_fbx(cfg, "/Game/Test/F1/Idle")))
    assert len(pj.load_queue(cfg)) == 2
    w.refresh()
    for n in ("Idle", "Walk"):
        assert w.take_items[n].text(4).startswith("✔"), "%s col 4 %r" % (n, w.take_items[n].text(4))
    assert w.take_items["Swing"].text(4) == "", w.take_items["Swing"].text(4)
    d = _data(scene)
    assert d.get("extra_key") == {"other": "tool"}, "export lost other data"
    assert len(d["takes"]["Idle"]["history"]) == 1
    _close(w)
    return "2 exported, ticks shown, queue 2, other data kept"


def ui3_problem_take(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    copy_take(GROUP, "== Attacks 1P ==")  # appended last: Walk_1P below lands in this 1P group
    copy_take("Walk", "Walk_1P", (0, 30))
    data = _data(scene)
    data["groups"][GROUP] = {"game_path": "/Game/Test/F1"}
    sf.save(scene, data)
    # the take that cannot export: its target file is read-only. (Another range than the 3P take is allowed.)
    locked = pj.asset_to_fbx(pj.load_config(root), "/Game/Test/F1/Walk_1P")
    os.makedirs(os.path.dirname(locked), exist_ok=True)
    open(locked, "wb").close()
    os.chmod(locked, stat.S_IREAD)
    w = _win()
    row = w.model.rows["Walk_1P"]
    assert row.kind == "1P" and row.has_pair and "range" in row.pair_note, (row.kind, row.pair_note)
    it = w.take_items["Walk_1P"]
    assert it.text(1) == "1P  Walk" and it.foreground(1).color().name() != uw.RED.lower(), (it.text(1),)
    assert "read-only" in it.text(3) and it.foreground(3).color().name() == uw.RED.lower(), it.text(3)
    g1p = "== Attacks 1P =="
    assert list(w.group_items) == [GROUP, g1p], list(w.group_items)
    hdr = w.headers[g1p]
    assert hdr.folder.text() == "" and "/Game/Test/F1" in hdr.folder.placeholderText(), hdr.folder.placeholderText()
    assert not hdr.family.isHidden() and w.headers[GROUP].family.isHidden(), "family drop-down shown on the wrong group"
    assert w.model.rows["Walk_1P"].asset == "/Game/Test/F1/Walk_1P", w.model.rows["Walk_1P"].asset
    hdr.family.setCurrentText("bob")
    w.flush()
    assert _data(scene)["groups"][g1p]["family"] == "bob", _data(scene)["groups"]
    lines = w.export_takes(["Idle", "Walk_1P"])
    got = {l.take: l.ok for l in lines}
    assert got == {"Idle": True, "Walk_1P": False}, [(l.take, l.ok, l.text) for l in lines]
    assert os.path.isfile(pj.asset_to_fbx(pj.load_config(root), "/Game/Test/F1/Idle"))
    bad = [l for l in lines if not l.ok][0]
    assert "read-only" in bad.text, bad.text
    assert w.take_items["Walk_1P"].text(4).startswith("✖"), w.take_items["Walk_1P"].text(4)
    assert "read-only" in w.take_items["Walk_1P"].toolTip(4)
    os.chmod(locked, stat.S_IWRITE | stat.S_IREAD)
    _close(w)
    return "problem take red (read-only target); Idle exported, Walk_1P refused; other 1P range allowed"


def ui4_unsaved(ctx):
    w = _win()
    assert w.stack.currentWidget() is w.message, "tabs shown for an unsaved scene"
    assert "never saved" in w.message.text(), w.message.text()
    lines = w.export_takes(None)
    assert lines and not lines[0].ok, lines
    w.refresh_game()
    w.ensure_camera()
    w.make_twins()
    w.import_selected()
    w.check_scene()
    w.flush()
    assert not w.cam_btn.isEnabled() and not w.twin_btn.isEnabled()
    _close(w)
    return "message shown, nothing raised"


def ui5_game_tab(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    cfg = pj.load_config(root)
    anim = "/Game/Characters/Player/Animations"
    for rel in ["Characters/Player/Animations/Jog.uasset", "Characters/Player/Animations/Idle.uasset",
                "Characters/Player/Meshes/Body.uasset"]:
        p = os.path.join(root, "Content", *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()
    jog_fbx = pj.asset_to_fbx(cfg, anim + "/Jog")
    os.makedirs(os.path.dirname(jog_fbx), exist_ok=True)
    open(jog_fbx, "w").close()
    data = _data(scene)
    data["groups"][GROUP] = {"game_path": anim}
    sf.save(scene, data)

    calls = []

    def fake_import(fbx_path, take_name=None, character=None, to_controls=True):
        calls.append(fbx_path)
        return types.SimpleNamespace(ok=True, take_name="Jog", error=None, start=0, stop=39, worst_cm=0.004,
                                     worst_joint="hand_r", message="", seconds=0.5)

    fake = types.ModuleType("uebridge.importer")
    fake.import_fbx_as_take = fake_import
    fake.make_twin = lambda take, cfg: (take + "_1P", "")
    with _Modules(importer=fake):
        w = _win()
        w.tabs.setCurrentIndex(1)
        assert w.game_source.text().startswith("file names only"), w.game_source.text()
        got = {e["asset"]: (e["fbx_exists"], e.get("take")) for e in w.game_entries}
        assert got == {anim + "/Idle": (False, "Idle"), anim + "/Jog": (True, None)}, got
        leaves = {}
        stack = [w.game_tree.topLevelItem(i) for i in range(w.game_tree.topLevelItemCount())]
        while stack:
            it = stack.pop()
            if isinstance(it.data(0, uw.USER), dict):
                leaves[it.text(0)] = it
            stack.extend(it.child(i) for i in range(it.childCount()))
        assert set(leaves) == {"Idle", "Jog"}, set(leaves)
        assert leaves["Jog"].text(1).startswith("yes") and leaves["Idle"].text(1) == "no"
        assert leaves["Idle"].text(2) == "Idle", leaves["Idle"].text(2)
        assert leaves["Jog"].parent().text(0) == "Animations"
        leaves["Idle"].setSelected(True)
        assert not w.import_btn.isEnabled(), "import enabled for an entry without FBX"
        leaves["Idle"].setSelected(False)
        leaves["Jog"].setSelected(True)
        assert w.import_btn.isEnabled(), "import not enabled: %s" % w.import_btn.toolTip()
        lines = w.import_selected()
        assert calls == [jog_fbx] and "worst deviation 0.004 cm" in lines[0], (calls, lines)
        assert "Jog" in w.game_result.text()
        w.game_filter.setText("idl")
        assert w.game_tree.topLevelItemCount() == 1
        w.game_filter.setText("")

        err = w.link_take("Swing", "/Game/Characters/Npc/Animations/Wave")
        assert err is None, err
        assert w.model.rows["Swing"].asset == "/Game/Characters/Npc/Animations/Wave", w.model.rows["Swing"].asset
        assert _data(scene)["takes"]["Swing"]["asset"] == "/Game/Characters/Npc/Animations/Wave"
        assert "(linked)" in w.take_items["Swing"].text(3)
        assert w.link_take("Swing", "/Nope/X"), "a link outside /Game was accepted"

        pj.write_json_atomic(pj.index_path(cfg), {"schema": 1, "written_utc": "2026-12-09T21:00:00Z", "assets": [
            {"asset": anim + "/Jog.Jog", "class": "AnimSequence", "skeleton": "/Game/S", "frames": 40, "fps": 30.0,
             "length_s": 1.3, "curves": []}]})
        w.refresh_game()
        assert w.game_source.text().startswith("from Unreal's index, written 2026-12-"), w.game_source.text()
        assert [e["asset"] for e in w.game_entries] == [anim + "/Jog"]
        _close(w)
    return "listing + index, import via fake importer, link saved"


def ui6_modules_missing(ctx):
    root = make_project(ctx)
    open_in_project(ctx, root)
    cam, _why = m.optional_module("camera", m.CAMERA_ATTRS)
    info = "camera module %s" % ("present" if cam else "absent")
    if cam:
        w = _win()
        assert w.cam_btn.isEnabled(), "camera button disabled although camera exists: %s" % w.cam_btn.toolTip()
        assert w.ensure_camera() == "", "rig changed without confirmation"
        _close(w)
    with _Modules(camera=None, importer=None):
        w = _win()
        for b in (w.cam_btn, w.twin_btn):
            assert not b.isEnabled() and "not available yet" in b.toolTip(), (b.text(), b.isEnabled(), b.toolTip())
        assert not w.import_btn.isEnabled() and "not available yet" in w.import_btn.toolTip(), w.import_btn.toolTip()
        assert "not available yet" in w.cam_status.text(), w.cam_status.text()
        w.confirm = lambda text: True
        w.ensure_camera()
        w.make_twins()
        w.import_selected()
        assert "not available yet" in w.model.import_entries([{"asset": "/Game/X", "fbx": "x", "fbx_exists": True}])[0]
        assert "not available yet" in w.model.make_twins(["Idle"])[0]
        assert "not available yet" in w.model.ensure_camera()
        _close(w)
    return info + "; disabled with tooltip when missing"


def ui7_reopen(ctx):
    root = make_project(ctx)
    scene = open_in_project(ctx, root)
    w = _win()
    w.set_group_folder(GROUP, "/Game/Test/F1")
    w.set_prefix("A_")
    w.set_checked(["Swing"], False)
    w.set_collapsed(GROUP, True)
    w.set_group_folder(m.NO_GROUP, "/Game/Test/Default")
    _close(w)  # closeEvent flushes
    d = _data(scene)
    assert d["prefix"] == "A_" and d["ui"]["collapsed"].get(GROUP) is True, (d["prefix"], d["ui"])
    w = _win()
    assert w.headers[GROUP].folder.text() == "/Game/Test/F1"
    assert w.prefix_edit.text() == "A_" and w.default_edit.text() == "/Game/Test/Default"
    assert not w.group_items[GROUP].isExpanded(), "collapsed state not restored"
    assert w.take_items["Swing"].checkState(0) != CHECKED and w.take_items["Idle"].checkState(0) == CHECKED
    assert w.take_items["Idle"].text(3) == "/Game/Test/F1/A_Idle", w.take_items["Idle"].text(3)
    assert w.headers[GROUP].count.text() == "3/4"
    w.group_items[GROUP].setExpanded(True)  # through the widget
    w.flush()
    assert _data(scene)["ui"]["collapsed"][GROUP] is False
    _close(w)
    return "state restored from the data file"


def uir_real_export(ctx):
    root = make_project(ctx)
    open_in_project(ctx, root)
    w = _win()
    assert w.stack.currentWidget() is w.tabs, w.message.text()
    assert w.set_group_folder(m.NO_GROUP, "/Game/Characters/Player/Base/Animations/2h_Sword/Actions") is None
    w.flush()
    lines = w.export_takes(["Attack_01", "Emote_SwordPoint"])
    assert [l.ok for l in lines] == [True, True], [l.text for l in lines]
    cfg = pj.load_config(root)
    for n in ("Attack_01", "Emote_SwordPoint"):
        fbx = pj.asset_to_fbx(cfg, "/Game/Characters/Player/Base/Animations/2h_Sword/Actions/" + n)
        assert os.path.isfile(fbx) and os.path.isfile(pj.sidecar_path(fbx)), fbx
    n_rows = len(w.take_items)
    _close(w)
    return "%d rows; %s" % (n_rows, "; ".join(l.text for l in lines))


def _base_keys(take_name, model_name):
    """Keys on the model's Lcl Translation / Rotation on the BASE layer of the take (upper layers are never read)."""
    sysm = FBSystem()
    cur_take = sysm.CurrentTake
    take = [t for t in sysm.Scene.Takes if t.Name == take_name][0]
    sysm.CurrentTake = take
    layer = take.GetCurrentLayer()
    take.SetCurrentLayer(0)
    try:
        mdl = [c for c in sysm.Scene.Components if isinstance(c, FBModel) and c.Name == model_name][0]
        n = 0
        for p in (mdl.Translation, mdl.Rotation):
            if p.IsAnimated():
                n += sum(len(nd.FCurve.Keys) for nd in p.GetAnimationNode().Nodes)
        return n
    finally:
        take.SetCurrentLayer(layer)
        sysm.CurrentTake = cur_take


def _cam_curve_hashes(take_name, prop):
    snap = sc.snapshot()
    return {k: v for k, v in snap["curves"].items() if k.startswith("%s|0|camera_CTRL|%s|" % (take_name, prop))}


def uir_twin_follow(ctx):
    """make_twins through the model. The project config re-bases (camera.follow.rebase): no rig = body re-based, camera
    left at rest, said so; with the rig = re-based + camera baked; "Bake onto 1P takes" then changes the camera's
    rotation only. rebase off = the old plain copy + head-follow bake."""
    root = make_project(ctx)
    open_in_project(ctx, root)
    model = m.BridgeModel()
    model.reload()
    assert not model.error, model.error
    fol = model.follow_config()
    assert fol and fol.get("on_twin") and fol.get("rebase"), "the project config does not re-base twins: %s" % fol
    lines = model.make_twins(["Attack_01"])
    assert len(lines) == 1 and "re-based from" in lines[0] and "no camera control in this scene" in lines[0], lines
    assert "Attack_01_1P" in [t.Name for t in FBSystem().Scene.Takes], "twin missing without a rig"
    assert "Camera control done" in model.ensure_camera(), "rig build failed"
    lines2 = model.make_twins(["Attack_02"], 0.3, 0.3, 5, 6)
    assert len(lines2) == 1 and "re-based from" in lines2[0] and "follows the head: travel 30 %" in lines2[0], lines2
    assert "blend back 6 frames" in lines2[0], lines2
    assert sc.find_take("Attack_02_1P").GetLayerCount() == 1, "re-based twin has several layers"
    keys = _base_keys("Attack_02_1P", "camera_CTRL")
    assert keys > 0, "camera_CTRL has no keys in Attack_02_1P"
    assert _base_keys("Attack_02", "camera_CTRL") == 0, "the 3P take's camera_CTRL got keys"
    t_before, r_before = _cam_curve_hashes("Attack_02_1P", "Lcl Translation"), _cam_curve_hashes("Attack_02_1P", "Lcl Rotation")
    lines3 = model.bake_head_follow(["Attack_02_1P", "Attack_01"], 0.5, 0.5, 3, 7)
    assert "follows the head: rotation 50 %" in lines3[0] and "position left as baked" in lines3[0], lines3
    assert "blend back 7 frames" in lines3[0], lines3
    assert "not a first-person take" in lines3[1], lines3
    assert _cam_curve_hashes("Attack_02_1P", "Lcl Translation") == t_before and t_before, "the bake changed the position"
    assert _cam_curve_hashes("Attack_02_1P", "Lcl Rotation") != r_before, "the bake did not change the rotation"
    w = _win()
    assert w.follow_row.isEnabled(), w.follow_row.toolTip()
    vals = (w.follow_pos.value(), w.follow_rot.value(), w.follow_smooth.value(), w.follow_blend.value())
    assert vals == (int(round(fol["amount"] * 100)), int(round(fol["rotation_amount"] * 100)), fol["smooth_frames"],
                    fol["blend_back_frames"]), vals
    # the blend back spin box: whole frames 0-300 under "Blend back (frames)"; its value reaches the twin and the bake
    assert type(w.follow_blend) is QtWidgets.QSpinBox and (w.follow_blend.minimum(), w.follow_blend.maximum()) == (0, 300)
    labels = [c.text() for c in w.follow_row.findChildren(QtWidgets.QLabel)]
    assert "Blend back (frames)" in labels, labels
    seen = {}
    w.follow_blend.setValue(11)
    w.model.make_twins = lambda takes, *nums: seen.setdefault("twin", nums) and []
    w.model.bake_head_follow = lambda takes, *nums: seen.setdefault("bake", nums) and []
    w.twin_btn.setEnabled(True)  # the buttons' own conditions (takes selected) are not what this checks
    w.make_twins()
    w.follow_row.setEnabled(True)
    w.follow_btn.setEnabled(True)
    w.bake_head_follow()
    assert seen.get("twin", ())[3:] == (11,) and seen.get("bake", ())[3:] == (11,), seen
    _close(w)
    model.cfg["camera"]["follow"]["rebase"] = False
    lines4 = model.make_twins(["Emote_SwordPoint"])
    assert len(lines4) == 1 and "copied from" in lines4[0] and "follows the head: position" in lines4[0], lines4
    return "%s | %s | %d keys | %s | spins %s | %s" % (lines[0][-60:], lines2[0][-150:], keys, lines3, vals, lines4[0][-80:])


def uir_face_tab(ctx):
    """The Face tab on the rig copy: add the board, reset a moved and a keyed control, select, remove."""
    from test_face import _face_project
    from uebridge import face
    root = _face_project(ctx)
    open_in_project(ctx, root)
    w = _win()
    assert w.face_btn.isEnabled(), w.face_btn.toolTip()
    assert "Board: not in this scene" in w.face_status.text(), w.face_status.text()
    assert "face_CTRL" in w.face_help.text(), w.face_help.text()
    lines = w.ensure_face()
    assert lines and lines[0].ok and "Face done" in lines[0].text, [l.text for l in lines]
    assert "Board: present" in w.face_status.text(), w.face_status.text()
    p = face.find_face_rig()
    p["controls"]["brows"].Translation = FBVector3d(1.0, -1.5, 0.0)
    jaw = p["controls"]["jaw"].Translation
    jaw.SetAnimated(True)
    fc = jaw.GetAnimationNode().Nodes[1].FCurve
    fc.KeyAdd(FBTime(0, 0, 0, 0), -2.0)
    FBPlayerControl().Goto(FBTime(0, 0, 0, 5))
    FBSystem().Scene.Evaluate()
    reset = w.reset_face_controls()
    assert reset[0].ok and "Reset" in reset[0].text, [l.text for l in reset]
    assert all(abs(v) < 1e-9 for v in p["controls"]["brows"].Translation), list(p["controls"]["brows"].Translation)
    keys = {k.Time.GetFrame(): k.Value for k in fc.Keys}
    assert keys == {0: -2.0, 5: 0.0}, "jaw keys after reset %s" % keys
    brows_node = p["controls"]["brows"].Translation.GetAnimationNode()
    assert brows_node is None or not any(len(n.FCurve.Keys) for n in brows_node.Nodes), "unkeyed control got a key"
    sel = w.select_face_controls()
    assert sel[0].ok and all(m.Selected for m in p["controls"].values()) and p["ctrl"].Selected, [l.text for l in sel]
    assert w.remove_face() == [] and face.find_face_rig() is not None, "removed without confirmation"
    w.confirm = lambda text: True
    gone = w.remove_face()
    assert gone[0].ok and face.find_face_rig() is None, [l.text for l in gone]
    assert "Board: not in this scene" in w.face_status.text(), w.face_status.text()
    _close(w)
    return "%s | %s | %s | %s" % (lines[0].text, reset[0].text, sel[0].text, gone[0].text)


class TakeHandlerWindow(QtWidgets.QMainWindow):
    """Stand-in for the owner's Take Handler (the class name and take_list are what takeselect looks for)."""

    def __init__(self, rows):
        super().__init__()
        self.take_list = QtWidgets.QListWidget()
        self.take_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setCentralWidget(self.take_list)
        for name in rows:
            it = QtWidgets.QListWidgetItem(name)
            it.take_name = name
            it.is_group = name.startswith("==") or name.startswith("--")
            self.take_list.addItem(it)
        self.show()

    def select(self, names):
        for i in range(self.take_list.count()):
            it = self.take_list.item(i)
            it.setSelected(it.take_name in names)

    def gone(self):
        self.hide()
        self.deleteLater()
        QtWidgets.QApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete.value)


def ui_takeselect(ctx):
    """Take Handler rows -> scene take names: order prefix mapped, group rows / hidden rows / unknown names dropped."""
    _app()
    assert takeselect.take_handler_window() is None, "a Take Handler window exists before the test"
    scene = ["== Attacks ==", "01 - Swing", "Idle", "Walk_1P", "02 - Kick_1P"]
    assert takeselect.selected_take_names(scene) == [], "no window must give []"
    th = TakeHandlerWindow(["== Attacks ==", "Swing", "Idle", "Ghost", "Kick_1P", "Walk_1P", "Hidden"])
    try:
        assert takeselect.take_handler_window() is th, "fake Take Handler not found"
        th.take_list.item(6).setHidden(True)
        th.select(["== Attacks ==", "Swing", "Ghost", "Kick_1P", "Walk_1P", "Hidden"])
        got = takeselect.selected_take_names(scene + ["Hidden"])
        assert got == ["01 - Swing", "02 - Kick_1P", "Walk_1P"], got
        assert takeselect.map_to_scene(["Idle", "Idle", "Swing"], scene) == ["Idle", "01 - Swing"]
        th.gone()
        assert takeselect.take_handler_window() is None, "a closed Take Handler is still found"
        assert takeselect.selected_take_names(scene) == []
    finally:
        import shiboken6
        if shiboken6.isValid(th):
            th.gone()
    return "selection %s" % got


def ui_targets(ctx):
    """model.targets_for: the twin / bake takes from a selection, and the current-take fallback."""
    root = make_project(ctx)
    open_in_project(ctx, root)
    copy_take("Walk", "Walk_1P")
    model = m.BridgeModel()
    model.reload()
    assert not model.error, model.error
    sel = ["Idle", "Walk_1P", "Swing"]
    assert model.targets_for("twin", sel) == ("selected", ["Idle", "Swing"]), model.targets_for("twin", sel)
    assert model.targets_for("bake", sel) == ("selected", ["Walk_1P"]), model.targets_for("bake", sel)
    sysm = FBSystem()
    sysm.CurrentTake = [t for t in sysm.Scene.Takes if t.Name == "Idle"][0]
    assert model.targets_for("twin", []) == ("current", ["Idle"]), model.targets_for("twin", [])
    assert model.targets_for("bake", []) == ("", []), model.targets_for("bake", [])
    sysm.CurrentTake = [t for t in sysm.Scene.Takes if t.Name == "Walk_1P"][0]
    assert model.targets_for("twin", []) == ("", []), model.targets_for("twin", [])
    assert model.targets_for("bake", []) == ("current", ["Walk_1P"]), model.targets_for("bake", [])
    assert model.targets_for("bake", ["Idle"]) == ("current", ["Walk_1P"]), "no 1P take in the selection: current take"
    return "twin / bake from selection and current take"


def ui_size(ctx):
    """The window shrinks to about 220 x 160, and its geometry round-trips through QSettings (a temp ini)."""
    w = _win()
    ms = w.minimumSize()
    assert ms.width() <= 260 and ms.height() <= 200, "minimumSize %dx%d" % (ms.width(), ms.height())
    hint = w.minimumSizeHint()
    w.resize(240, 180)
    assert (w.width(), w.height()) == (240, 180), "resized to %dx%d (minimumSizeHint %dx%d)" % (
        w.width(), w.height(), hint.width(), hint.height())
    for i in range(w.tabs.count()):
        assert isinstance(w.tabs.widget(i), QtWidgets.QScrollArea), "tab %d does not scroll" % i
    w.setGeometry(130, 140, 333, 222)
    _close(w)
    st = uw._settings()
    assert st.fileName().endswith("uebridge_test_settings.ini"), st.fileName()
    assert st.value(uw.GEOMETRY_KEY) is not None, "geometry not saved"
    w = _win()
    g = w.geometry()
    _close(w)
    assert (g.width(), g.height()) == (333, 222), "restored %dx%d" % (g.width(), g.height())
    return "min %dx%d, hint %dx%d, restored %dx%d" % (ms.width(), ms.height(), hint.width(), hint.height(),
                                                       g.width(), g.height())


def _set_take(name):
    sysm = FBSystem()
    sysm.CurrentTake = [t for t in sysm.Scene.Takes if t.Name == name][0]
    for _ in range(3):  # the take-change callback starts a 0 ms timer; take_changed runs from the event loop
        QtWidgets.QApplication.processEvents()


def uir_camera_btn(ctx):
    """The camera button on the rig copy: Add without a rig, hidden when current, "Update (N changes)" when outdated."""
    root = make_project(ctx)
    open_in_project(ctx, root)
    from uebridge import camera
    w = _win()
    try:
        assert camera.find_rig() is None, "test premise: the rig copy has no camera rig"
        assert w.cam_btn.text() == "Add camera control" and not w.cam_btn.isHidden(), w.cam_btn.text()
        w.confirm = lambda text: True
        assert "Camera control done" in w.ensure_camera()
        assert w.cam_btn.isHidden() and w.cam_status.text() == "Camera control: present", (
            w.cam_btn.text(), w.cam_status.text(), w.cam_btn.toolTip())
        t_current = w.cam_dry_seconds
        cen = camera.census()
        w.model.cfg["camera"]["rest_cm"] = dict(w.model.cfg["camera"]["rest_cm"], up=150.0)
        w._update_camera()
        assert camera.census() == cen, "the dry run changed the scene"
        assert not w.cam_btn.isHidden() and w.cam_btn.text().startswith("Update camera control (1 changes)"), w.cam_btn.text()
        assert "camera_OFFSET_PARENT (rest_cm)" in w.cam_btn.toolTip(), w.cam_btn.toolTip()
        w.ensure_camera()
        assert w.cam_btn.isHidden(), w.cam_btn.text()
    finally:
        _close(w)
    return "dry run %.1f ms on an up-to-date rig" % (t_current * 1000)


def uir_view(ctx):
    """First person tab on the rig copy: target notes from a fake Take Handler; "1P view mesh" leaves the viewer's camera,
    "See 1P view" switches it; "Follow the take" turns the mesh on for a 1P take and off again (Scene.OnTakeChange)."""
    from test_face import _face_project
    from uebridge import camera, face
    root = _face_project(ctx)
    open_in_project(ctx, root)
    copy_take("T-Pose", "Run")
    copy_take("T-Pose", "Run_1P")
    _set_take("T-Pose")
    w = _win()
    th = None
    try:
        # target notes: fallback, then a Take Handler selection that updates through its signal
        assert w.twin_targets.text() == "Current take: T-Pose", w.twin_targets.text()
        assert w.bake_targets.text() == m.NO_TARGET and not w.follow_btn.isEnabled(), w.bake_targets.text()
        th = TakeHandlerWindow(["Run", "Run_1P", "T-Pose"])
        w.tabs.setCurrentIndex(2)  # finds Take Handler and listens to its selection
        th.select(["Run", "Run_1P"])
        assert w.twin_targets.text() == "Selected takes: Run", w.twin_targets.text()
        assert w.bake_targets.text() == "Selected takes: Run_1P", w.bake_targets.text()
        assert w.twin_btn.isEnabled(), w.twin_btn.toolTip()
        th.select([])
        assert w.twin_targets.text() == "Current take: T-Pose", w.twin_targets.text()
        names = ["Run"] + ["X%d" % i for i in range(7)]
        assert m.face_names_text(names, 6) == "Run, X0, X1, X2, X3, X4 +2"

        # view buttons
        hide = w.model.cfg["camera"]["view"]["hide"]
        before = [bool(face._find_any(n).Show) for n in hide]
        assert not w.see_btn.isEnabled() and "No camera control" in w.see_btn.toolTip(), w.see_btn.toolTip()
        assert w.mesh_btn.isEnabled() and w.mesh_btn.isCheckable() and not w.mesh_btn.isChecked(), w.mesh_btn.toolTip()
        w.confirm = lambda text: True
        w.ensure_camera()
        assert w.see_btn.isEnabled(), w.see_btn.toolTip()
        rig_cam = camera.find_rig()["camera"].Name
        pane0 = FBSystem().Renderer.GetCameraInPane(0).LongName
        on = w.set_first_person_view(True)
        assert on and all(l.ok for l in on), [l.text for l in on]
        assert w.mesh_btn.isChecked() and w.fpv_status.text().startswith("First-person view: on"), w.fpv_status.text()
        assert not any(face._find_any(n).Show for n in hide), "meshes still shown"
        assert FBSystem().Renderer.GetCameraInPane(0).LongName == pane0, "the mesh button changed the viewer's camera"
        off = w.set_first_person_view(False)
        assert off and all(l.ok for l in off) and not w.mesh_btn.isChecked(), [l.text for l in off]
        assert [bool(face._find_any(n).Show) for n in hide] == before, "meshes not restored"
        see = w.look_through_camera()
        assert see[0].ok and FBSystem().Renderer.GetCameraInPane(0).Name == rig_cam, [l.text for l in see]
        assert not w.mesh_btn.isChecked(), "See 1P view turned the mesh view on"

        # follow the take (driven by Scene.OnTakeChange -> 0 ms timer -> take_changed)
        assert w.follow_take_cb.isChecked(), "Follow the take is off by default"
        _set_take("Run_1P")
        assert w.mesh_btn.isChecked(), "1P take did not turn the mesh view on: %s" % w.status_label.text()
        assert w.bake_targets.text() == "Current take: Run_1P", w.bake_targets.text()
        _set_take("Run")
        assert not w.mesh_btn.isChecked(), "3P take did not turn the mesh view off: %s" % w.status_label.text()
        w.set_first_person_view(True)  # a manual click stays until the next take change
        w.take_changed()
        assert w.mesh_btn.isChecked(), "manual state overridden without a take change"
        w.follow_take_cb.setChecked(False)
        _set_take("T-Pose")
        assert w.mesh_btn.isChecked(), "followed the take while switched off"
        w.set_first_person_view(False)

        w.model.cfg["camera"].pop("view")
        w._update_view()
        assert not w.mesh_btn.isEnabled() and w.mesh_btn.toolTip() == m.NO_VIEW_BLOCK, w.mesh_btn.toolTip()
        assert w.set_first_person_view(True) == [], "ran while disabled"
    finally:
        if th is not None:
            th.gone()
        _close(w)
    # the callback is gone with the window: a take change must not reach it
    _set_take("Run_1P")
    return "%s | %s | %s" % (on[-1].text, off[-1].text, see[0].text)


def all_tests() -> list:
    return [
        ("F1:UI1:list_folder", "F1", ui1_list_and_folder),
        ("F1:UI2:check_export", "F1", ui2_check_and_export),
        ("F1:UI3:problem_take", "F1", ui3_problem_take),
        ("new:UI4:unsaved", "new", ui4_unsaved),
        ("F1:UI5:game_tab", "F1", ui5_game_tab),
        ("F1:UI6:modules_missing", "F1", ui6_modules_missing),
        ("F1:UI7:reopen", "F1", ui7_reopen),
        ("real:UIr:export", "real", uir_real_export),
        ("real:UIr:twin_follow", "real", uir_twin_follow),
        ("rig:UIr:face_tab", "rig", uir_face_tab),
        ("rig:UIr:view", "rig", uir_view),
        ("rig:UIr:camera_btn", "rig", uir_camera_btn),
        ("new:UI8:takeselect", "new", ui_takeselect),
        ("F1:UI9:targets", "F1", ui_targets),
        ("new:UI10:size", "new", ui_size),
    ]
