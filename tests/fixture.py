"""Fixture F1: a small HumanIK character with a control rig, built from script and saved as FBX.

root (FBModelRoot) > pelvis > ... UE-mannequin-like joints, Y-up, cm, T-pose. A null under hand_l (must not be exported).
Marker weapon_r_CTRL drives joint weapon_r through an active Parent/Child constraint ("Controlify style").
Takes: "== Attacks ==" (empty header), Idle 0-30, Walk 0-40 (effector + marker keys, plus an extra layer), Swing 100-125,
"Old [X]", HipTurn 0-20 (hips effector rotation: a KNOWN bake mismatch, see test_export.t3_known).
`variant` is only for debugging the HumanIK bake: "skelroot", "noref", "hik2016".
"""
from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

J = [("root", None, (0, 0, 0)), ("pelvis", "root", (0, 95, 0)), ("spine_01", "pelvis", (0, 105, 0)),
     ("spine_02", "spine_01", (0, 118, 0)), ("neck_01", "spine_02", (0, 145, 0)), ("head", "neck_01", (0, 155, 0)),
     ("clavicle_l", "spine_02", (5, 140, 0)), ("upperarm_l", "clavicle_l", (17, 140, 0)),
     ("lowerarm_l", "upperarm_l", (45, 140, 0)), ("hand_l", "lowerarm_l", (70, 140, 0)),
     ("clavicle_r", "spine_02", (-5, 140, 0)), ("upperarm_r", "clavicle_r", (-17, 140, 0)),
     ("lowerarm_r", "upperarm_r", (-45, 140, 0)), ("hand_r", "lowerarm_r", (-70, 140, 0)),
     ("weapon_r", "hand_r", (-78, 140, 0)),
     ("thigh_l", "pelvis", (10, 92, 0)), ("calf_l", "thigh_l", (10, 50, 0)), ("foot_l", "calf_l", (10, 8, 0)),
     ("thigh_r", "pelvis", (-10, 92, 0)), ("calf_r", "thigh_r", (-10, 50, 0)), ("foot_r", "calf_r", (-10, 8, 0)),
     ("camera", "root", (0, 160, -200))]
SLOTS = {"Reference": "root", "Hips": "pelvis", "Spine": "spine_01", "Spine1": "spine_02", "Neck": "neck_01", "Head": "head",
         "LeftShoulder": "clavicle_l", "LeftArm": "upperarm_l", "LeftForeArm": "lowerarm_l", "LeftHand": "hand_l",
         "RightShoulder": "clavicle_r", "RightArm": "upperarm_r", "RightForeArm": "lowerarm_r", "RightHand": "hand_r",
         "LeftUpLeg": "thigh_l", "LeftLeg": "calf_l", "LeftFoot": "foot_l",
         "RightUpLeg": "thigh_r", "RightLeg": "calf_r", "RightFoot": "foot_r"}
JOINT_NAMES = [j[0] for j in J]


def _key(prop, frame, values):
    prop.SetAnimated(True)
    node = prop.GetAnimationNode()
    if len(node.Nodes):
        for i, v in enumerate(values):
            node.Nodes[i].FCurve.KeyAdd(FBTime(0, 0, 0, frame), v)
    else:
        node.FCurve.KeyAdd(FBTime(0, 0, 0, frame), values[0])


def build_fixture(save_path: str, variant: str = "") -> dict:
    """Builds F1 into the current (empty) scene and saves it to `save_path`. Returns facts about the build."""
    info = {}
    sysm = FBSystem()
    sysm.SuspendMessageBoxes = True
    FBApplication().FileNew()
    FBPlayerControl().SetTransportFps(FBTimeMode.kFBTimeMode30Frames)
    M = {}
    for name, parent, pos in J:
        m = FBModelRoot(name) if parent is None and variant != "skelroot" else FBModelSkeleton(name)
        m.Show = True
        if parent:
            m.Parent = M[parent]
        m.SetVector(FBVector3d(*pos), FBModelTransformationType.kModelTranslation, True)
        M[name] = m
    null = FBModelNull("Null")  # finger-tip style null: must NOT be exported
    null.Parent = M["hand_l"]
    null.SetVector(FBVector3d(75, 140, 0), FBModelTransformationType.kModelTranslation, True)
    sysm.Scene.Evaluate()

    ch = FBCharacter("Fixture")
    for slot, jn in SLOTS.items():
        if variant == "noref" and slot == "Reference":
            continue
        ch.PropertyList.Find(slot + "Link").append(M[jn])
    # The owner's rig uses "MB Character Solver" (selector 3). A script-made character defaults to "HIK 2016 Solver",
    # whose limb stretch shows in live evaluation but is NOT kept by a plot (run-verified: up to 159 cm off in T3).
    if variant != "hik2016":
        ch.PropertyList.Find("CharacterSolverSelector").Data = 3
    info["characterize"] = ch.SetCharacterizeOn(True)
    info["characterize_error"] = ch.GetCharacterizeError()
    ch.CreateControlRig(True)
    ch.ActiveInput = True
    info["solver"] = ch.PropertyList.Find("CharacterCurrentSolverName").Data

    fov = M["camera"].PropertyCreate("lumi_fov", FBPropertyType.kFBPT_double, "Number", True, True, None)
    ctrl = FBModelMarker("weapon_r_CTRL")
    ctrl.Show = True
    ctrl.SetVector(FBVector3d(-78, 140, 0), FBModelTransformationType.kModelTranslation, True)
    pc = FBConstraintManager().TypeCreateConstraint("Parent/Child")
    pc.Name = "weapon_r_PC"
    pc.ReferenceAdd(0, M["weapon_r"])
    pc.ReferenceAdd(1, ctrl)
    pc.Snap()
    pc.Active = True

    # CRITICAL: with the ankles pinned (default reach 100) a hips move bends the legs, and on this script-made character
    # the plot then writes local translations that differ from live evaluation (run-verified, 14 cm). Feet follow FK here.
    for eid in (FBEffectorId.kFBLeftAnkleEffectorId, FBEffectorId.kFBRightAnkleEffectorId):
        for pn in ("IK Reach Translation", "IK Reach Rotation"):
            ch.GetEffectorModel(eid).PropertyList.Find(pn).Data = 0.0
    hips = ch.GetEffectorModel(FBEffectorId.kFBHipsEffectorId)
    wrist = ch.GetEffectorModel(FBEffectorId.kFBRightWristEffectorId)
    takes = list(sysm.Scene.Takes)
    header = takes[0]
    header.Name = "== Attacks =="
    header.LocalTimeSpan = FBTimeSpan(FBTime(0, 0, 0, 0), FBTime(0, 0, 0, 10))

    def new_take(name, a, b):
        tk = FBTake(name)
        sysm.Scene.Takes.append(tk)
        sysm.CurrentTake = tk
        tk.LocalTimeSpan = FBTimeSpan(FBTime(0, 0, 0, a), FBTime(0, 0, 0, b))
        return tk

    new_take("Idle", 0, 30)
    _key(hips.Translation, 0, (0, 95, 0)); _key(hips.Translation, 15, (0, 92, 0)); _key(hips.Translation, 30, (0, 95, 0))

    walk = new_take("Walk", 0, 40)
    _key(hips.Translation, 0, (0, 95, 0)); _key(hips.Translation, 20, (5, 100, 25)); _key(hips.Translation, 40, (0, 95, 50))
    _key(wrist.Translation, 0, (-70, 140, 0)); _key(wrist.Translation, 20, (-55, 120, 20)); _key(wrist.Translation, 40, (-60, 150, 30))
    _key(ctrl.Translation, 0, (-78, 140, 0)); _key(ctrl.Translation, 40, (-70, 160, 40))
    _key(ctrl.Rotation, 0, (0, 0, 0)); _key(ctrl.Rotation, 20, (45, 10, 0)); _key(ctrl.Rotation, 40, (0, 20, 90))
    _key(M["camera"].Translation, 0, (0, 160, -200)); _key(M["camera"].Translation, 40, (20, 160, -200))
    _key(fov, 0, (60.0,)); _key(fov, 40, (80.0,))
    try:  # an additive layer on top: T3 must see its effect in the bake
        walk.CreateNewLayer()
        walk.SetCurrentLayer(walk.GetLayerCount() - 1)
        _key(hips.Translation, 0, (0, 0, 0)); _key(hips.Translation, 20, (0, 10, 0)); _key(hips.Translation, 40, (0, 0, 0))
        walk.SetCurrentLayer(0)
        info["walk_layers"] = walk.GetLayerCount()
    except Exception as e:
        info["walk_layer_error"] = repr(e)

    new_take("Swing", 100, 125)
    _key(hips.Translation, 100, (0, 95, 0)); _key(hips.Translation, 125, (0, 90, 10))
    _key(wrist.Translation, 100, (-70, 140, 0)); _key(wrist.Translation, 112, (-40, 170, 30)); _key(wrist.Translation, 125, (-50, 110, 40))
    _key(ctrl.Rotation, 100, (0, 0, 0)); _key(ctrl.Rotation, 125, (90, 0, 0))

    new_take("Old [X]", 0, 20)
    _key(hips.Translation, 0, (0, 95, 0)); _key(hips.Translation, 20, (0, 80, 0))

    new_take("HipTurn", 0, 20)
    _key(hips.Rotation, 0, (0, 0, 0)); _key(hips.Rotation, 20, (0, 30, 0))

    sysm.CurrentTake = header
    sysm.Scene.Evaluate()
    info["takes"] = [t.Name for t in sysm.Scene.Takes]
    info["saved"] = FBApplication().FileSave(save_path)
    return info
