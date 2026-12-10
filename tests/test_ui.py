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
from uebridge import scenefile as sf  # noqa: E402
from uebridge.ui import model as m  # noqa: E402
from uebridge.ui import window as uw  # noqa: E402
from test_batch import copy_take, make_project, open_in_project  # noqa: E402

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


def uir_twin_follow(ctx):
    """make_twins through the model with camera.follow on_twin: no rig = said so, twin kept; with the rig = baked."""
    root = make_project(ctx)
    open_in_project(ctx, root)
    model = m.BridgeModel()
    model.reload()
    assert not model.error, model.error
    fol = model.follow_config()
    assert fol and fol.get("on_twin"), "the project config has no camera.follow with on_twin: %s" % fol
    lines = model.make_twins(["Attack_01"])
    assert len(lines) == 1 and "no camera control in this scene" in lines[0], lines
    assert "Attack_01_1P" in [t.Name for t in FBSystem().Scene.Takes], "twin missing without a rig"
    assert "Camera control done" in model.ensure_camera(), "rig build failed"
    lines2 = model.make_twins(["Attack_02"])
    assert len(lines2) == 1 and "follows the head" in lines2[0], lines2
    keys = _base_keys("Attack_02_1P", "camera_CTRL")
    assert keys > 0, "camera_CTRL has no keys in Attack_02_1P"
    assert _base_keys("Attack_02", "camera_CTRL") == 0, "the 3P take's camera_CTRL got keys"
    lines3 = model.bake_head_follow(["Attack_02_1P", "Attack_01"], 0.5, 0.5, 3)
    assert "follows the head: position 50 %" in lines3[0] and "not a first-person take" in lines3[1], lines3
    w = _win()
    assert w.follow_row.isEnabled(), w.follow_row.toolTip()
    vals = (w.follow_pos.value(), w.follow_rot.value(), w.follow_smooth.value())
    assert vals == (int(round(fol["amount"] * 100)), int(round(fol["rotation_amount"] * 100)), fol["smooth_frames"]), vals
    _close(w)
    return "%s | %s | %d keys | %s | spins %s" % (lines[0][-60:], lines2[0][-110:], keys, lines3, vals)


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


def uir_view(ctx):
    """The First person tab's view button on the rig copy: on, off, and disabled without a camera.view block."""
    from test_face import _face_project
    from uebridge import face
    root = _face_project(ctx)
    open_in_project(ctx, root)
    w = _win()
    hide = w.model.cfg["camera"]["view"]["hide"]
    before = [bool(face._find_any(n).Show) for n in hide]
    assert w.fpv_btn.isEnabled() and w.fpv_btn.isCheckable() and not w.fpv_btn.isChecked(), w.fpv_btn.toolTip()
    assert "nothing of this is exported" in w.fpv_btn.toolTip(), w.fpv_btn.toolTip()
    assert w.fpv_status.text().startswith("First-person view: off"), w.fpv_status.text()
    on = w.set_first_person_view(True)
    assert on and all(l.ok for l in on), [l.text for l in on]
    assert w.fpv_btn.isChecked() and w.fpv_status.text().startswith("First-person view: on"), w.fpv_status.text()
    assert not any(face._find_any(n).Show for n in hide), "meshes still shown"
    off = w.set_first_person_view(False)
    assert off and all(l.ok for l in off) and not w.fpv_btn.isChecked(), [l.text for l in off]
    assert [bool(face._find_any(n).Show) for n in hide] == before, "meshes not restored"
    w.model.cfg["camera"].pop("view")
    w._update_view()
    assert not w.fpv_btn.isEnabled() and w.fpv_btn.toolTip() == m.NO_VIEW_BLOCK, w.fpv_btn.toolTip()
    assert w.set_first_person_view(True) == [], "ran while disabled"
    _close(w)
    return "%s | %s" % (on[-2].text, off[-1].text)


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
    ]
