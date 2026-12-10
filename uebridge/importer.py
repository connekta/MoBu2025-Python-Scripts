"""Import (no Qt): an animation FBX as a NEW take whose motion ends on the animator's controls; first-person twins;
camera drafts.

Steps of import_fbx_as_take: prepare_fbx (FBX SDK: joints only, Y-up, cm, one take) -> the file's joint globals keyed onto the scene joints in a new take ->
motion onto the controls (markers through temporary reverse constraints, body through HumanIK PlotAnimation) ->
joint keys removed from the new take -> measured against the file. make_rebased_twin runs the same steps after the
first (_globals_onto_take) on globals computed from a 3P take (camera_math.rebase_globals).
"""
import os
import shutil
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from uebridge import BridgeError
from uebridge import scene as sc
from uebridge import takes as tk
from uebridge.export import _plot_options, scene_fps
from uebridge.fbxfile import _fbx, read_fbx
from uebridge.mobu import boot
from uebridge.verify import _rot3

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

TEMP_PREFIX = "__uebridge_imp_"
FLAT_EPS = 1e-4  # cm / degrees / scale: a channel within this of its base value carries nothing


# MARK: Prepare (FBX SDK only)

def _src_objects(fbx, scene, cls) -> list:
    crit = fbx.FbxCriteria.ObjectType(cls.ClassId)
    return [scene.GetSrcObject(crit, i) for i in range(scene.GetSrcObjectCount(crit))]


def _is_skeleton(fbx, node) -> bool:
    a = node.GetNodeAttribute()
    return a is not None and a.GetAttributeType() == fbx.FbxNodeAttribute.EType.eSkeleton


def _strip_ns(name: str) -> str:
    return name.rsplit(":", 1)[-1]


def _fps_of(fbx, gs) -> float:
    tm = gs.GetTimeMode()
    if tm == fbx.FbxTime.EMode.eCustom:
        return float(gs.GetCustomFrameRate())
    return float(fbx.FbxTime.GetFrameRate(tm))


def _axis_name(fbx, axis) -> str:
    up = axis.GetUpVector()
    up_v = up[0] if isinstance(up, (tuple, list)) else up
    E = fbx.FbxAxisSystem.EUpVector
    return {E.eXAxis: "X", E.eYAxis: "Y", E.eZAxis: "Z"}.get(up_v, str(up_v))


def load_sdk_scene(fbx, mgr, path: str):
    ios = fbx.FbxIOSettings.Create(mgr, fbx.IOSROOT)
    mgr.SetIOSettings(ios)
    imp = fbx.FbxImporter.Create(mgr, "")
    if not imp.Initialize(path, -1, ios):
        raise BridgeError("The FBX SDK cannot open %s: %s" % (path, imp.GetStatus().GetErrorString()))
    scene = fbx.FbxScene.Create(mgr, "uebridge_import")
    ok = imp.Import(scene)
    imp.Destroy()
    if not ok:
        raise BridgeError("The FBX SDK could not read %s" % path)
    return scene


def save_sdk_scene(fbx, mgr, scene, path: str) -> None:
    exp = fbx.FbxExporter.Create(mgr, "")
    fmt = mgr.GetIOPluginRegistry().GetNativeWriterFormat()
    if not exp.Initialize(path, fmt, mgr.GetIOSettings()):
        raise BridgeError("The FBX SDK cannot write %s: %s" % (path, exp.GetStatus().GetErrorString()))
    ok = exp.Export(scene)
    exp.Destroy()
    if not ok or not os.path.isfile(path):
        raise BridgeError("The FBX SDK could not write %s" % path)


def prepare_fbx(src_path: str, work_dir: str, keep_names=None) -> dict:
    """Write a cleaned copy of `src_path` into `work_dir`: skeleton joints only (no nulls, markers, meshes, constraints,
    characters, poses, materials, user properties), the first animation stack only, Y-up and cm. The source is never
    written. keep_names: joint names to keep (others are dropped like non-joints); namespaces in the file are stripped.

    Returns {path, take, start, stop, fps, joints, dropped_joints, removed_nodes, stripped_props, up_axis_in, unit_cm_in,
    converted, warnings}."""
    if not os.path.isfile(src_path):
        raise BridgeError("No such file: %s" % src_path)
    fbx = _fbx()
    os.makedirs(work_dir, exist_ok=True)
    mgr = fbx.FbxManager.Create()
    try:
        scene = load_sdk_scene(fbx, mgr, src_path)
        gs = scene.GetGlobalSettings()
        stacks = _src_objects(fbx, scene, fbx.FbxAnimStack)
        if not stacks:
            raise BridgeError("%s has no animation take" % os.path.basename(src_path))
        stack = stacks[0]
        layers = [stack.GetSrcObject(fbx.FbxCriteria.ObjectType(fbx.FbxAnimLayer.ClassId), i)
                  for i in range(stack.GetSrcObjectCount(fbx.FbxCriteria.ObjectType(fbx.FbxAnimLayer.ClassId)))]
        info = {"take": stack.GetName(), "up_axis_in": _axis_name(fbx, gs.GetAxisSystem()),
                "unit_cm_in": float(gs.GetSystemUnit().GetScaleFactor()), "converted": [], "warnings": []}

        root = scene.GetRootNode()
        nodes = []

        def walk(n):
            nodes.append(n)
            for i in range(n.GetChildCount()):
                walk(n.GetChild(i))

        for i in range(root.GetChildCount()):
            walk(root.GetChild(i))
        keep_set = set(keep_names) if keep_names is not None else None
        kept, dropped_joints, removed = [], [], []
        for n in nodes:
            if _is_skeleton(fbx, n):
                short = _strip_ns(n.GetName())
                if keep_set is None or short in keep_set:
                    kept.append(n)
                    continue
                dropped_joints.append(short)
            removed.append(n)
        kept_ids = set(id(n) for n in kept)
        removed_names = set(n.GetName() for n in removed)

        # Re-parent kept joints whose parent goes away to the nearest kept ancestor (or the scene root).
        for n in kept:
            p = n.GetParent()
            if p is None or p.GetName() not in removed_names or p == root:
                continue
            anc = p
            chain = []
            while anc is not None and anc != root and anc.GetName() in removed_names:
                chain.append(anc.GetName())
                anc = anc.GetParent()
            target = anc if anc is not None else root
            p.RemoveChild(n)
            target.AddChild(n)
            info["warnings"].append("joint '%s' was below '%s' (not kept); its motion may differ" % (n.GetName(), chain[0]))

        # Leaves first. CRITICAL: no attr.Destroy() after n.Destroy() (run-verified heap corruption); the sweep below
        # removes orphaned attributes.
        for n in reversed(removed):
            par = n.GetParent()
            if par is not None:
                par.RemoveChild(n)
            scene.RemoveNode(n)
            n.Destroy()

        # User properties on joints (curves for Unreal) would become new properties on the scene's joints.
        stripped = 0
        for n in kept:
            p = n.GetFirstProperty()
            user = []
            while p.IsValid():
                if p.GetFlag(fbx.FbxPropertyFlags.EFlags.eUserDefined):
                    user.append(p)
                p = n.GetNextProperty(p)
            for p in user:
                p.Destroy()
                stripped += 1
        for n in kept:
            short = _strip_ns(n.GetName())
            if short != n.GetName():
                n.SetName(short)

        # Everything that is not a kept node, its skeleton attribute, the first stack, its layers or their curves goes.
        keep_layers = set(id(x) for x in layers)
        for st in stacks[1:]:
            st.Destroy()
        for cn in _src_objects(fbx, scene, fbx.FbxAnimCurveNode):
            ok = False
            for i in range(cn.GetDstObjectCount()):
                o = cn.GetDstObject(i)
                if o is not None and o.GetClassId().Is(fbx.FbxAnimLayer.ClassId) and any(o == l for l in layers):
                    ok = True
            if ok:
                ok = False
                for i in range(cn.GetDstPropertyCount()):
                    pr = cn.GetDstProperty(i)
                    owner = pr.GetFbxObject() if pr.IsValid() else None
                    if owner is not None and any(owner == k for k in kept):
                        ok = True
            if not ok:
                cn.Destroy()
        for cv in _src_objects(fbx, scene, fbx.FbxAnimCurve):
            if cv.GetDstPropertyCount() == 0:
                cv.Destroy()
        keep_classes = (fbx.FbxNode, fbx.FbxSkeleton, fbx.FbxAnimStack, fbx.FbxAnimLayer, fbx.FbxAnimCurveNode,
                        fbx.FbxAnimCurve, fbx.FbxGlobalSettings)
        doomed = []
        for i in range(scene.GetSrcObjectCount()):
            o = scene.GetSrcObject(i)
            if o is None:
                continue
            cid = o.GetClassId()
            if any(cid.Is(c.ClassId) for c in keep_classes):
                continue
            if cid.GetName() in ("FbxAnimEvalClassic", "FbxDocumentInfo"):
                continue
            doomed.append(o)
        for o in doomed:
            o.Destroy()
        del keep_layers, kept_ids

        # MotionBuilder works in Y-up, centimetres.
        target_axis = fbx.FbxAxisSystem.MayaYUp
        if gs.GetAxisSystem() != target_axis:
            target_axis.ConvertScene(scene)
            info["converted"].append("axis %s-up -> Y-up" % info["up_axis_in"])
        if abs(info["unit_cm_in"] - 1.0) > 1e-9:
            fbx.FbxSystemUnit.cm.ConvertScene(scene)
            info["converted"].append("unit %g cm -> 1 cm" % info["unit_cm_in"])

        fps = _fps_of(fbx, gs)
        tm = gs.GetTimeMode()
        span = stack.GetLocalTimeSpan()
        if tm == fbx.FbxTime.EMode.eCustom:
            start = int(round(span.GetStart().GetSecondDouble() * fps))
            stop = int(round(span.GetStop().GetSecondDouble() * fps))
        else:
            start = int(span.GetStart().GetFrameCount(tm))
            stop = int(span.GetStop().GetFrameCount(tm))
        base = os.path.splitext(os.path.basename(src_path))[0]
        out = os.path.join(work_dir, base + "_prepared.fbx")
        if os.path.abspath(out).lower() == os.path.abspath(src_path).lower():
            raise BridgeError("The work folder is the source's folder; refusing to overwrite %s" % src_path)
        save_sdk_scene(fbx, mgr, scene, out)
        info.update({"path": out, "start": start, "stop": stop, "fps": fps,
                     "joints": [n.GetName() for n in kept], "dropped_joints": dropped_joints,
                     "removed_nodes": len(removed), "stripped_props": stripped})
        return info
    finally:
        mgr.Destroy()


# MARK: Scene lookup

@dataclass
class MarkerPair:
    joint: object
    marker: object
    constraints: list  # every constraint that drives `joint` from `marker` (Parent-Child, Scale From Scales, ...)


def _refs(c, group: int) -> list:
    try:
        return [c.ReferenceGet(group, i) for i in range(c.ReferenceGetCount(group))]
    except Exception:
        return []


def _constraint_links(c):
    """(children, sources) of a constraint; ([], []) for constraints without two reference groups (character solvers)."""
    try:
        if c.ReferenceGroupGetCount() < 2:
            return [], []
    except Exception:
        return [], []
    return [m for m in _refs(c, 0) if m is not None], [m for m in _refs(c, 1) if m is not None]


def marker_pairs(joints) -> List[MarkerPair]:
    """Controlify pairs: a non-joint model (the `<joint>_CTRL` marker) driving a joint through constraints."""
    by_joint: Dict[str, MarkerPair] = {}
    names = set(j.LongName for j in joints)
    for c in FBSystem().Scene.Constraints:
        kids, srcs = _constraint_links(c)
        if len(kids) != 1 or len(srcs) != 1:
            continue
        j, m = kids[0], srcs[0]
        if not sc.is_joint(j) or sc.is_joint(m) or j.LongName not in names:
            continue
        p = by_joint.get(j.LongName)
        if p is None:
            by_joint[j.LongName] = MarkerPair(j, m, [c])
        elif p.marker.LongName == m.LongName:
            p.constraints.append(c)
    return list(by_joint.values())


def driven_joint_names(character, joints) -> set:
    """Joints with a driver: mapped in HumanIK or the child of any constraint."""
    out = set()
    if character is not None:
        for nid in FBBodyNodeId.values.values():
            try:
                m = character.GetModel(nid)
            except Exception:
                m = None
            if m is not None:
                out.add(m.LongName)
    for c in FBSystem().Scene.Constraints:
        kids, _ = _constraint_links(c)
        out.update(k.LongName for k in kids)
    return out & set(j.LongName for j in joints)


def _animatable_props(model) -> list:
    return [p for p in model.PropertyList if p.IsAnimatable()]


def _curves_of(prop) -> list:
    return [fc for fc in sc._fcurves(prop) if fc is not None]


def unique_take_name(name: str) -> str:
    if sc.find_take(name) is None:
        return name
    cand = name + "_imp"
    i = 2
    while sc.find_take(cand) is not None:
        cand = "%s_imp%d" % (name, i)
        i += 1
    return cand


def _all_models() -> list:
    return [c for c in FBSystem().Scene.Components if isinstance(c, FBModel)]


# MARK: Import

@dataclass
class ImportResult:
    ok: bool = False
    take_name: str = ""
    error: Optional[str] = None
    start: int = 0
    stop: int = 0
    frame_count: int = 0
    worst_cm: float = 0.0
    worst_joint: str = ""
    worst_rot: float = 0.0
    message: str = ""
    seconds: float = 0.0
    missing: List[str] = field(default_factory=list)   # scene joints the file has no motion for
    extra: List[str] = field(default_factory=list)     # file joints the scene does not have (not created)
    kept_joint_keys: List[str] = field(default_factory=list)  # joints without a control that keep the file's keys
    invalid: List[str] = field(default_factory=list)  # file joints with NaN values: not imported (keep the rig's pose)


def _matrix(m) -> "FBMatrix":
    mat = FBMatrix()
    m.GetMatrix(mat)
    return mat


def _fbmatrix(values) -> "FBMatrix":
    mat = FBMatrix()
    for i in range(16):
        mat[i] = values[i]
    return mat


def _clear_take_keys(take, model) -> None:
    """Delete `model`'s keys on every layer of `take` (the CURRENT take)."""
    cur = take.GetCurrentLayer()
    try:
        for li in range(take.GetLayerCount()):
            take.SetCurrentLayer(li)
            for p in _animatable_props(model):
                if p.IsAnimated():
                    for fc in _curves_of(p):
                        fc.EditClear()
    finally:
        take.SetCurrentLayer(cur)


class _State:
    """What import_fbx_as_take changes and must give back. Everything by name: wrappers may go stale."""

    def __init__(self):
        self.constraints = {}   # constraint LongName -> Active (every constraint of the scene)
        self.inputs = {}        # character LongName -> ActiveInput
        self.temp_constraints = []
        self.animated = {}      # (model LongName, prop name) -> was animated
        self.base = {}          # (model LongName, prop name) -> [x, y, z] base value of Lcl Translation / Rotation / Scaling


def _constraint_by_name() -> dict:
    return {c.LongName: c for c in FBSystem().Scene.Constraints}


def _model_by_name() -> dict:
    return {m.LongName: m for m in _all_models()}


def _remember(state: _State, models) -> None:
    sysm = FBSystem()
    state.constraints = {c.LongName: c.Active for c in sysm.Scene.Constraints}
    state.inputs = {c.LongName: c.ActiveInput for c in sysm.Scene.Characters}
    for m in models:
        for p in _animatable_props(m):
            state.animated.setdefault((m.LongName, p.Name), p.IsAnimated())
        for p in (m.Translation, m.Rotation, m.Scaling):
            state.base.setdefault((m.LongName, p.Name), [float(x) for x in p.Data])


def _same_as_base(state: _State, owner: str, prop) -> bool:
    """True when every curve of `prop` in the current take is empty, or flat at the remembered base value."""
    base = state.base.get((owner, prop.Name))
    curves = _curves_of(prop)
    for i, fc in enumerate(curves):
        vals = [k.Value for k in fc.Keys]
        if not vals:
            continue
        if base is None or max(vals) - min(vals) > FLAT_EPS or abs(vals[0] - base[min(i, len(base) - 1)]) > FLAT_EPS:
            return False
    return True


def _settle(state: _State, take, joints, driven: set, markers) -> list:
    """(f) Driven joints lose their keys in the new take; a joint nothing drives loses a channel only where the file holds
    it at its base value. Properties that only became animated for this import and carry nothing are made static again,
    so the other takes do not gain empty curves. Returns the joints that keep keys."""
    kept = []
    for j in joints:
        if j.LongName in driven:
            _clear_take_keys(take, j)
            continue
        keep = False
        for p in (j.Translation, j.Rotation, j.Scaling):
            if p.IsAnimated() and _same_as_base(state, j.LongName, p):
                for fc in _curves_of(p):
                    fc.EditClear()
            elif p.IsAnimated():
                keep = True
        if keep:
            kept.append(j.LongName)
    for m in list(joints) + list(markers):
        for p in (m.Translation, m.Rotation, m.Scaling):
            if state.animated.get((m.LongName, p.Name), True) or not p.IsAnimated():
                continue
            if _same_as_base(state, m.LongName, p):
                base = state.base[(m.LongName, p.Name)]
                p.SetAnimated(False)
                p.Data = FBVector3d(*base)
    return kept


def _restore_animated(state: _State) -> None:
    """Failure path: SetAnimated(False) on the remembered properties that were not animated before, and every remembered
    Lcl Translation / Rotation / Scaling back to its base value (takes without keys show it)."""
    models = _model_by_name()
    for (owner, pname), was in state.animated.items():
        m = models.get(owner)
        p = m.PropertyList.Find(pname) if m is not None else None
        try:
            if p is not None and not was and p.IsAnimated():
                p.SetAnimated(False)
        except Exception:
            pass
    # CRITICAL: a key-less animated property shows a per-take value; after the failed take is dropped the current take
    # showed the plotted value (run-verified) and `Data =` does not stick there; SetCandidate does.
    for (owner, pname), base in state.base.items():
        m = models.get(owner)
        p = m.PropertyList.Find(pname) if m is not None else None
        try:
            if p is None:
                continue
            if p.IsAnimated():
                p.GetAnimationNode().SetCandidate([float(x) for x in base])
            else:
                p.Data = FBVector3d(*base)
        except Exception:
            pass
    FBSystem().Scene.Evaluate()


def _restore_rig(state: _State) -> None:
    for c in state.temp_constraints:
        try:
            c.Active = False
            c.FBDelete()
        except Exception:
            pass
    state.temp_constraints = []
    by = _constraint_by_name()
    for name, active in state.constraints.items():
        c = by.get(name)
        if c is not None and c.Active != active:
            c.Active = active
    for ch in FBSystem().Scene.Characters:
        want = state.inputs.get(ch.LongName)
        if want is not None and ch.ActiveInput != want:
            ch.ActiveInput = want


def _unroll(prev, cur) -> list:
    out = []
    for a, b in zip(prev, cur):
        while b - a > 180.0:
            b -= 360.0
        while b - a < -180.0:
            b += 360.0
        out.append(b)
    return out


def _depth_levels(joints) -> list:
    names = set(j.LongName for j in joints)
    depth = {}
    for j in joints:  # parents before children
        par = j.Parent
        depth[j.LongName] = depth[par.LongName] + 1 if par is not None and par.LongName in names else 0
    levels = {}
    for j in joints:
        levels.setdefault(depth[j.LongName], []).append(j)
    return [levels[k] for k in sorted(levels)]


DEGENERATE = 1e-6  # a global matrix row shorter than this: the joint is scaled to (almost) zero at that frame
# CRITICAL: the owner's rig turns the children of a joint whose control is scaled to exactly 0 into NaN rotations
# (run-verified, big_hand_l_CTRL keyed by hand), so imported zero scales are clamped to this (invisible) value.
MIN_SCALE = 1e-3


def _degenerate(m) -> bool:
    return any(sum(x * x for x in m[r * 4:r * 4 + 3]) < DEGENERATE * DEGENERATE for r in range(3))


def read_locals(path: str, names, frames: list) -> dict:
    """{joint name: [(T, R, S) per frame]} of the file's local translation / Euler rotation / scaling (FBX SDK)."""
    fbx = _fbx()
    mgr = fbx.FbxManager.Create()
    try:
        scene = load_sdk_scene(fbx, mgr, path)
        stacks = _src_objects(fbx, scene, fbx.FbxAnimStack)
        if stacks:
            scene.SetCurrentAnimationStack(stacks[0])
        tm = scene.GetGlobalSettings().GetTimeMode()
        times = []
        for f in frames:
            t = fbx.FbxTime()
            t.SetFrame(f, tm)
            times.append(t)
        want = set(names)
        out = {}
        crit = fbx.FbxCriteria.ObjectType(fbx.FbxNode.ClassId)
        for i in range(scene.GetSrcObjectCount(crit)):
            n = scene.GetSrcObject(crit, i)
            if n.GetName() not in want:
                continue
            out[n.GetName()] = [tuple([float(v[k]) for k in range(3)] for v in (n.EvaluateLocalTranslation(t),
                                n.EvaluateLocalRotation(t), n.EvaluateLocalScaling(t))) for t in times]
        return out
    finally:
        mgr.Destroy()


def _key_vector(prop, frames: list, col: list) -> None:
    if not prop.IsAnimated():
        prop.SetAnimated(True)
    node = prop.GetAnimationNode()
    for k in range(3):
        fc = node.Nodes[k].FCurve
        fc.EditClear()
        for f, vec in zip(frames, col):
            fc.KeyAdd(sc.frame_time(f), vec[k])


def _key_file_motion(take, joints, file_globals: dict, frames: list, locals_fn) -> dict:
    """Key each joint's local T/R/S in the CURRENT take so that its global matrix equals the file's at every frame.
    Locals come from MotionBuilder itself (SetMatrix global, GetVector local) so the scene's pre-rotations and pivots are
    honoured; the joints' base values are restored afterwards (other takes show them where they have no keys).

    A joint scaled to zero has no usable global matrix: at those frames it (and its children) get the source's own local
    T/R (locals_fn(names, frames) -> {name: [(T, R, S) per frame]}) and scale 1 ("safe" pose, so markers below can still
    be plotted); the true local scales are returned ({joint LongName: [local scale per frame]}, every joint) and written
    back by _apply_true_scales."""
    sysm = FBSystem()
    T, R, S = (FBModelTransformationType.kModelTranslation, FBModelTransformationType.kModelRotation,
               FBModelTransformationType.kModelScaling)
    v = FBVector3d()
    saved = {}
    for j in joints:
        vals = []
        for kind in (T, R, S):
            j.GetVector(v, kind, False)
            vals.append(FBVector3d(v[0], v[1], v[2]))
        saved[j.LongName] = vals
    degenerate = {j.Name for j in joints if any(_degenerate(m) for m in file_globals[j.Name])}
    locals_ = locals_fn(degenerate, frames) if degenerate else {}
    cols = {j.LongName: ([], [], []) for j in joints}
    true_scales = {j.LongName: [] for j in joints}
    levels = _depth_levels(joints)
    pc = FBPlayerControl()
    try:
        for i, f in enumerate(frames):
            pc.Goto(sc.frame_time(f))
            sysm.Scene.Evaluate()
            # CRITICAL: SetMatrix lands in the properties only at the next evaluation, and a global SetMatrix reads the
            # parent's last evaluated matrix: one evaluation per hierarchy level (run-verified). A local SetMatrix is
            # wrong for joints with rotation / scaling pivots (run-verified: weapon_r with a 37 cm pivot).
            fallback = set()
            for level in levels:
                for j in level:
                    if j.Name in degenerate and _degenerate(file_globals[j.Name][i]):
                        t_, r_, s_ = locals_[j.Name][i]
                        j.SetVector(FBVector3d(*t_), T, False)
                        j.SetVector(FBVector3d(*r_), R, False)
                        j.SetVector(FBVector3d(1.0, 1.0, 1.0), S, False)
                        fallback.add(j.LongName)
                        # Owner 2026-12-10: no joint is hidden by scale; a zero in a file (old big-hand clips) comes in as 1.
                        true_scales[j.LongName].append([x if abs(x) >= MIN_SCALE else 1.0 for x in s_])
                    else:
                        j.SetMatrix(_fbmatrix(file_globals[j.Name][i]), FBModelTransformationType.kModelTransformation, True)
                        true_scales[j.LongName].append(None)
                sysm.Scene.Evaluate()
            for j in joints:
                tcol, rcol, scol = cols[j.LongName]
                for kind, col in ((T, tcol), (R, rcol), (S, scol)):
                    j.GetVector(v, kind, False)
                    vec = [v[0], v[1], v[2]]
                    if kind == R and col:
                        vec = _unroll(col[-1], vec)
                    col.append(vec)
                if true_scales[j.LongName][-1] is None:
                    true_scales[j.LongName][-1] = list(scol[-1])
    finally:
        for j in joints:
            for kind, val in zip((T, R, S), saved[j.LongName]):
                j.SetVector(val, kind, False)
        sysm.Scene.Evaluate()
    for j in joints:
        for prop, col in zip((j.Translation, j.Rotation, j.Scaling), cols[j.LongName]):
            _key_vector(prop, frames, col)
    return true_scales


def _apply_true_scales(joints, true_scales: dict, frames: list) -> None:
    """Joints keyed with the "safe" scale 1 at zero-scale frames get their real scale keys back."""
    for j in joints:
        col = true_scales[j.LongName]
        fcs = _curves_of(j.Scaling) if j.Scaling.IsAnimated() else []
        if len(fcs) != 3:
            continue
        keyed = [[fc.Evaluate(sc.frame_time(f)) for fc in fcs] for f in frames]
        if any(abs(a - b) > FLAT_EPS for x, y in zip(col, keyed) for a, b in zip(x, y)):
            _key_vector(j.Scaling, frames, col)


def _scale_pairs(pairs: List[MarkerPair]) -> list:
    return [p for p in pairs if any("Scale" in c.Description for c in p.constraints)]


def _reverse_constraints(state: _State, pairs: List[MarkerPair], frame: int) -> dict:
    """(a)+(b): measure each marker's offset from its joint in the normal state, switch the marker -> joint constraints and
    the character input off, and drive each marker from its joint with that offset."""
    sysm = FBSystem()
    FBPlayerControl().Goto(sc.frame_time(frame))
    sysm.Scene.Evaluate()
    offsets = []
    for p in pairs:
        inv = FBMatrix()
        FBMatrixInverse(inv, _matrix(p.joint))
        off = FBMatrix()
        FBMatrixMult(off, inv, _matrix(p.marker))  # marker in joint space: marker = joint * off
        offsets.append(off)
    # marker local scale per joint local scale in the normal state (Scale From Scales constraints), for _to_controls
    ratios = {}
    v = FBVector3d()
    for p in _scale_pairs(pairs):
        p.joint.GetVector(v, FBModelTransformationType.kModelScaling, False)
        js = [v[0], v[1], v[2]]
        p.marker.GetVector(v, FBModelTransformationType.kModelScaling, False)
        ratios[p.joint.LongName] = [(v[k] / js[k]) if abs(js[k]) > DEGENERATE else 1.0 for k in range(3)]
    for p in pairs:
        for c in p.constraints:
            c.Active = False
    for ch in sysm.Scene.Characters:
        ch.ActiveInput = False
    mgr = FBConstraintManager()
    for p, off in zip(pairs, offsets):
        t, r, s = FBVector4d(), FBVector3d(), FBSVector()
        FBMatrixToTRS(t, r, s, off)
        c = mgr.TypeCreateConstraint("Parent/Child")
        if c is None:
            raise BridgeError("Could not create a Parent/Child constraint")
        state.temp_constraints.append(c)
        c.Name = TEMP_PREFIX + p.joint.Name
        c.ReferenceAdd(0, p.marker)
        c.ReferenceAdd(1, p.joint)
        # CRITICAL: run-verified (probe p3): child_global = parent_global * TRS(Offset T, Offset R, Offset S).
        base = p.joint.Name
        for suffix, val in ((".Offset T", FBVector3d(t[0], t[1], t[2])), (".Offset R", r),
                            (".Offset S", FBVector3d(s[0], s[1], s[2]))):
            prop = c.PropertyList.Find(base + suffix)
            if prop is None:
                raise BridgeError("Constraint '%s' has no property '%s%s'" % (c.Name, base, suffix))
            prop.Data = val
        c.Active = True
    sysm.Scene.Evaluate()
    bad = []
    for p, off in zip(pairs, offsets):
        want = FBMatrix()
        FBMatrixMult(want, _matrix(p.joint), off)
        got = _matrix(p.marker)
        err = max(abs(want[12 + k] - got[12 + k]) for k in range(3))
        if err > 0.01:
            bad.append("%s %.3f cm" % (p.marker.LongName, err))
    if bad:
        raise BridgeError("Reverse constraints do not reproduce the marker offsets: %s" % ", ".join(bad[:6]))
    return ratios


def _to_controls(take, state: _State, character, pairs: List[MarkerPair], frames: list, joints, true_scales: dict,
                 hooks: dict) -> None:
    """(a)-(e). Order: markers are plotted BEFORE the HumanIK plot so that every marker is baked while the whole skeleton
    still plays the file's keys exactly (character input off); the HumanIK plot then reads the same skeleton. Marker
    scales are keyed from the joints' true local scales (Scale From Scales pairs), not plotted."""
    ratios = _reverse_constraints(state, pairs, frames[0])
    po = _plot_options()
    if pairs:
        take.PlotTakeOnObjects(po, [p.marker for p in pairs])
    for c in state.temp_constraints:
        c.Active = False
        c.FBDelete()
    state.temp_constraints = []
    for p in _scale_pairs(pairs):
        r = ratios[p.joint.LongName]
        _key_vector(p.marker.Scaling, frames, [[s[k] * r[k] for k in range(3)] for s in true_scales[p.joint.LongName]])
    if "after_markers" in hooks:
        hooks["after_markers"]()
    if character is not None:
        ok = character.PlotAnimation(FBCharacterPlotWhere.kFBCharacterPlotOnControlRig, po)
        if ok is False:
            raise BridgeError("Plotting '%s' onto its control rig failed" % character.LongName)
    _apply_true_scales(joints, true_scales, frames)
    _restore_rig(state)
    FBSystem().Scene.Evaluate()


def _measure(file_globals: dict, joints, frames: list) -> tuple:
    """(worst_cm, joint@frame, worst_rot, rot joint@frame, zero_scaled) of the live joints (current take) against the
    file. A joint scaled to zero in the file is compared on translation only (its rotation is undefined, its scale is
    imported as 1); `zero_scaled` counts those samples. NaN counts as infinitely wrong."""
    live = sc.sample_globals(joints, frames)
    wt, wr = (0.0, "", None), (0.0, "", None)
    hidden = 0
    for j in joints:
        per, filed = live[j.LongName], file_globals[j.Name]
        for i, f in enumerate(frames):
            a, b = per[i], filed[i]
            et = max(abs(a[12 + k] - b[12 + k]) for k in range(3))
            if _degenerate(b):
                hidden += 1
                er = 0.0
            else:
                ra, sa = _rot3(a)
                rb, sb = _rot3(b)
                er = max(max(abs(ra[r][c] - rb[r][c]) for r in range(3) for c in range(3)),
                         max(abs(sa[k] - sb[k]) for k in range(3)))
            et = et if et == et else float("inf")  # NaN would never count as worse
            er = er if er == er else float("inf")
            if et > wt[0]:
                wt = (et, j.LongName, f)
            if er > wr[0]:
                wr = (er, j.LongName, f)
    return (wt[0], ("%s@%s" % (wt[1], wt[2]) if wt[1] else ""), wr[0], ("%s@%s" % (wr[1], wr[2]) if wr[1] else ""), hidden)


def _globals_onto_take(new_take, state: _State, character, joints, common, pairs: List[MarkerPair], wanted: dict,
                       frames: list, locals_fn, to_controls: bool, hooks: dict) -> tuple:
    """The part of an import after the wanted motion is known, shared with make_rebased_twin. `wanted`: {joint Name: [fb
    list per frame]} for every joint of `common`; `new_take` is the CURRENT take with ONE layer (its base layer current);
    `state` was filled by _remember before. Keys the joints, moves the motion onto the controls (to_controls), restores
    the rig and settles the joints' keys. Returns (kept joint names, _measure tuple)."""
    scene = FBSystem().Scene
    for ch in scene.Characters:
        ch.ActiveInput = False
    for p in pairs:
        for c in p.constraints:
            c.Active = False
    true_scales = _key_file_motion(new_take, common, wanted, frames, locals_fn)
    if "after_keys" in hooks:
        hooks["after_keys"]()
    measured = None
    if not to_controls:
        # The joints' keys are the result; measured while the rig is still off (it overrides them when on).
        _apply_true_scales(common, true_scales, frames)
        for f in (frames[-1], frames[0]):
            FBPlayerControl().Goto(sc.frame_time(f))
            scene.Evaluate()
        measured = _measure(wanted, common, frames)
    _restore_rig(state)
    if "after_take" in hooks:
        hooks["after_take"]()

    if to_controls:
        _to_controls(new_take, state, character, pairs, frames, common, true_scales, hooks)
        if "after_rig" in hooks:
            hooks["after_rig"]()
        kept = _settle(state, new_take, common, driven_joint_names(character, joints), [p.marker for p in pairs])
    else:
        kept = _settle(state, new_take, common, set(), [])
    # CRITICAL: an Evaluate at the unchanged time after the plots left constraint-driven joints stale (run-verified:
    # weapon_r 137 cm off at the first frame); moving the time forces a full evaluation.
    for f in (frames[-1], frames[0]):
        FBPlayerControl().Goto(sc.frame_time(f))
        scene.Evaluate()
    return kept, measured or _measure(wanted, common, frames)


def import_fbx_as_take(fbx_path: str, take_name: Optional[str] = None, character=None, to_controls: bool = True,
                       work_dir: Optional[str] = None, _hooks: Optional[dict] = None) -> ImportResult:
    """Never raises. Adds the FBX's motion as a new take (appended, made current). With to_controls the motion ends on the
    Controlify markers and the HumanIK control rig and the joints keep no keys in the new take (joints without any
    control keep the file's keys when those move). Other takes, constraints, character inputs and selection are left as
    they were. On failure the new take and every temp object are removed.

    The file is NOT merged: its joints' global motion (read with the FBX SDK) is keyed onto the scene's joints. CRITICAL:
    FileMerge was dropped because (run-verified) it deletes scene-joint user properties the file lacks and replaces the
    joint objects. A file whose frame rate differs from the scene's is refused (switching the scene's rate would
    shift every other take's frame range). _hooks: test seam {step: callable} at "after_take", "after_markers", "after_rig"."""
    t0 = time.time()
    res = ImportResult()
    hooks = _hooks or {}
    sysm = FBSystem()
    scene = sysm.Scene
    own_tmp = work_dir is None
    work = work_dir or tempfile.mkdtemp(prefix="uebridge_import_")
    state = _State()
    prev_take = sysm.CurrentTake
    prev_time = FBTime(sysm.LocalTime)
    selected = [m.LongName for m in sc._selected_models()]
    new_take = None
    models_before = set(m.LongName for m in _all_models())
    try:
        if not fbx_path or not os.path.isfile(fbx_path):
            raise BridgeError("No such file: %s" % fbx_path)
        if character is None or isinstance(character, str):
            character = sc.find_character(character or None)  # None when the scene has none; raises when several
        joints = sc.joints_of(character) if character is not None else sc.joints_of(None)
        by_name = {j.Name: j for j in joints}
        info = prepare_fbx(fbx_path, work, keep_names=set(by_name))
        res.extra = sorted(info["dropped_joints"])
        in_file = set(info["joints"])
        common = [j for j in joints if j.Name in in_file]  # scene order: parents before children
        res.missing = sorted(set(by_name) - in_file)
        if not common:
            raise BridgeError("The file's joints and the scene's joints have nothing in common (file: %s; scene: %s)"
                              % (", ".join(res.extra[:8]) or "no joints", ", ".join(sorted(by_name)[:8])))
        fps = scene_fps()
        if fps and abs(info["fps"] - fps) > 0.01:
            raise BridgeError("The file runs at %g fps, the scene at %g fps; set the scene's frame rate first"
                              % (info["fps"], fps))
        res.start, res.stop = info["start"], info["stop"]
        res.frame_count = res.stop - res.start + 1
        frames = list(range(res.start, res.stop + 1))
        d = read_fbx(info["path"])
        if d["frames"] != frames:
            raise BridgeError("The prepared file has frames %s..%s, expected %d..%d"
                              % (d["frames"][:1], d["frames"][-1:], res.start, res.stop))
        file_globals = d["globals"]
        # Old exporter files can hold NaN (run-verified: Jog_Fwd's big-hand fingers below a zero-scaled big_hand).
        res.invalid = sorted(n for n in in_file if any(x != x for m in file_globals.get(n, []) for x in m))
        if res.invalid:
            in_file -= set(res.invalid)
            common = [j for j in common if j.Name in in_file]
            if not common:
                raise BridgeError("Every common joint has NaN values in the file")
        res.take_name = unique_take_name(take_name or info["take"])

        pairs = [p for p in marker_pairs(joints) if p.joint.Name in in_file]
        _remember(state, common + [p.marker for p in pairs])

        new_take = FBTake(res.take_name)
        scene.Takes.append(new_take)
        sysm.CurrentTake = new_take
        new_take.LocalTimeSpan = FBTimeSpan(sc.frame_time(res.start), sc.frame_time(res.stop))
        # CRITICAL: a script-made FBTake has an extra empty layer and it is the CURRENT one (run-verified): keys would land
        # on it as additive offsets. One base layer only.
        while new_take.GetLayerCount() > 1:
            new_take.RemoveLayer(new_take.GetLayerCount() - 1)
        new_take.SetCurrentLayer(0)
        prepared = info["path"]
        kept, measured = _globals_onto_take(new_take, state, character, joints, common, pairs, file_globals, frames,
                                            lambda names, fr: read_locals(prepared, names, fr), to_controls, hooks)
        res.kept_joint_keys = kept
        res.worst_cm, res.worst_joint, res.worst_rot, worst_rot_at, hidden = measured
        parts = ["take '%s' %d-%d (%d frames), %d joints" % (res.take_name, res.start, res.stop, res.frame_count, len(common))]
        parts.append(("%d markers + control rig keyed" % len(pairs)) if to_controls else
                     "keys on the joints only (the rig overrides them while its inputs and constraints are on)")
        parts.append("worst %.3f cm (%s), rotation/scale %.2e (%s)" % (res.worst_cm, res.worst_joint, res.worst_rot, worst_rot_at))
        if info["converted"]:
            parts.append("converted: " + ", ".join(info["converted"]))
        if hidden:
            parts.append("%d joint samples have scale 0 in the file: imported with scale 1 (nothing is hidden by scale)" % hidden)
        if res.invalid:
            parts.append("%d joints have no valid transform in the file (scaled to 0 in the game clip) and keep their rest "
                         "pose at scale 1: %s" % (len(res.invalid), ", ".join(res.invalid[:8])))
        if res.missing:
            parts.append("%d scene joints not in the file (no keys): %s" % (len(res.missing), ", ".join(res.missing[:8])))
        if res.extra:
            parts.append("%d file joints not in the scene (ignored): %s" % (len(res.extra), ", ".join(res.extra[:8])))
        if kept:
            parts.append("%d joints %s: %s" % (len(kept), "without a control keep the file's keys" if to_controls else
                                                "keyed", ", ".join(kept[:8])))
        parts.extend(info["warnings"])
        res.message = "; ".join(parts)
        res.ok = True
    except BridgeError as e:
        res.error = str(e)
    except Exception:
        res.error = traceback.format_exc()
    finally:
        if not res.ok:
            try:
                _restore_rig(state)
                scene.Evaluate()
                if prev_take is not None:
                    sysm.CurrentTake = prev_take
                if new_take is not None:
                    new_take.FBDelete()
                for m in [m for m in _all_models() if m.LongName not in models_before]:
                    m.FBDelete()
                FBPlayerControl().Goto(prev_time)
                scene.Evaluate()
                _restore_animated(state)  # last: SetCandidate must come after every take switch and time change
            except Exception:
                res.error = (res.error or "") + "\nCleanup failed too:\n" + traceback.format_exc()
        try:
            want = set(selected)
            for m in sc._selected_models():
                if m.LongName not in want:
                    m.Selected = False
            for m in _all_models():
                if m.LongName in want and not m.Selected:
                    m.Selected = True
            scene.Evaluate()
        except Exception:
            pass
        if own_tmp:
            shutil.rmtree(work, ignore_errors=True)
    res.seconds = time.time() - t0
    return res


# MARK: Take list

def _takes_folder():
    takes = list(FBSystem().Scene.Takes)
    if not takes:
        return None
    for i in range(takes[0].GetDstCount()):
        d = takes[0].GetDst(i)
        if isinstance(d, FBFolder) and d.Name == "Takes":
            return d
    return None


def move_take(take, index: int) -> bool:
    """Put `take` at position `index` of the take list (the technique TakeHandler.py uses: MoveSrcAt on the "Takes"
    folder, whose first sources are the takes in list order). True when the list order is the wanted one afterwards."""
    sysm = FBSystem()
    names = [t.Name for t in sysm.Scene.Takes]
    want = [n for n in names if n != take.Name]
    want.insert(index, take.Name)
    if names == want:
        return True
    fold = _takes_folder()
    if fold is None:
        return False
    src = -1
    for k in range(fold.GetSrcCount()):
        if fold.GetSrc(k) == take:
            src = k
            break
    if src < 0:
        return False
    cur = sysm.CurrentTake
    fold.MoveSrcAt(src, index)
    if cur is not None:
        sysm.CurrentTake = cur
    return [t.Name for t in sysm.Scene.Takes] == want


def _twin_plan(take_name: str, cfg: dict) -> tuple:
    """(source take, twin name, header label, header name) or BridgeError when a twin of `take_name` is refused."""
    suffix = (cfg or {}).get("pair_suffix", "_1P")
    src = sc.find_take(take_name)
    if src is None:
        raise BridgeError("No take named '%s'" % take_name)
    if tk.is_header(take_name):
        raise BridgeError("'%s' is a group header, not an animation take" % take_name)
    if suffix and take_name.endswith(suffix):
        raise BridgeError("'%s' is already a first-person take" % take_name)
    twin = take_name + suffix
    if sc.find_take(twin) is not None:
        raise BridgeError("A take named '%s' exists already" % twin)
    info = {t.name: t for t in tk.parse_takes([t.Name for t in FBSystem().Scene.Takes], suffix)}[take_name]
    label = (info.group_label + " 1P") if info.group_label else "1P"
    return src, twin, label, "== %s ==" % label


def _file_twin(copy, twin: str, label: str, header: str, msgs: list) -> None:
    """Puts the twin take last in the group of header `header` (created, an empty take, when missing); notes in `msgs`."""
    sysm = FBSystem()
    names = [t.Name for t in sysm.Scene.Takes]
    hdr_idx = next((i for i, n in enumerate(names) if tk.is_header(n) and tk.header_label(n) == label), None)
    if hdr_idx is None:
        h = FBTake(header)
        sysm.Scene.Takes.append(h)
        while h.GetLayerCount() > 1:  # a take made by script carries an extra empty layer
            h.RemoveLayer(h.GetLayerCount() - 1)
        sysm.CurrentTake = copy
        msgs.append("header '%s' created" % header)
        names = [t.Name for t in sysm.Scene.Takes]
        hdr_idx = names.index(header)
    # Last take of the header's group (stop at the next header), with the twin itself left out of the count.
    others = [n for n in names if n != twin]
    hi = others.index(names[hdr_idx])
    end = hi
    for i in range(hi + 1, len(others)):
        if tk.is_header(others[i]):
            break
        end = i
    target = end + 1
    if move_take(copy, target):
        msgs.append("placed under '%s'" % names[hdr_idx])
    else:
        msgs.append("could NOT move it under '%s'; it stays at position %d" % (
            names[hdr_idx], [t.Name for t in sysm.Scene.Takes].index(twin)))
    sysm.CurrentTake = copy


def make_twin(take_name: str, cfg: dict) -> tuple:
    """(twin_name, message). Copies the 3P take (keys, layers, range) to `<name><pair_suffix>` and files it under the
    header `== <Label> 1P ==` mirroring the 3P take's group (`== 1P ==` before any header). The header is created
    (an empty take) when missing. The twin becomes the current take. Raises BridgeError when refused."""
    sysm = FBSystem()
    src, twin, label, header = _twin_plan(take_name, cfg)
    sysm.CurrentTake = src
    copy = src.CopyTake(twin)
    if copy is None or sc.find_take(twin) is None:
        raise BridgeError("CopyTake('%s') failed" % twin)
    sysm.CurrentTake = copy
    msgs = ["'%s' copied from '%s'" % (twin, take_name)]
    _file_twin(copy, twin, label, header, msgs)
    return twin, "; ".join(msgs)


DEFAULT_BLEND_BACK_S = 0.25  # camera.follow.blend_back_s when missing
REBASE_WARN_CM = 0.1  # a re-based twin whose joints miss the wanted motion by more is flagged (= the UI's import threshold)


def _scene_locals(joints, frames: list) -> dict:
    """{joint Name: [(T, R, S) per frame]} of the joints' local transforms in the CURRENT take (degenerate-joint fallback)."""
    sysm = FBSystem()
    pc = FBPlayerControl()
    v = FBVector3d()
    out = {j.Name: [] for j in joints}
    kinds = (FBModelTransformationType.kModelTranslation, FBModelTransformationType.kModelRotation,
             FBModelTransformationType.kModelScaling)
    sc.preroll(frames[0])
    for f in frames:
        pc.Goto(sc.frame_time(f))
        sysm.Scene.Evaluate()
        for j in joints:
            vals = []
            for kind in kinds:
                j.GetVector(v, kind, False)
                vals.append([v[0], v[1], v[2]])
            out[j.Name].append(tuple(vals))
    return out


def make_rebased_twin(take_name: str, cfg: dict, amount: Optional[float] = None, rotation_amount: Optional[float] = None,
                      smooth_frames: Optional[int] = None, blend_back_s: Optional[float] = None, family: str = "cam",
                      _hooks: Optional[dict] = None) -> tuple:
    """(twin_name, message). A first-person twin RE-BASED to the camera (README §6): the root holds its zero pose on every
    frame, every other joint moves rigidly so that camera.follow.pin_joint sits at pin_rest_cm + the camera's travel
    (camera_math.rebase_globals: travel from the first frame, eased back to 0 over blend_back_s), and the camera gets that
    travel plus the head's turn. The result is keyed onto the
    controls with the import's machinery on a copy of the 3P take merged to ONE layer (everything that is not the body
    carries over); no constraint, model or layer is left behind and the 3P take is untouched. Without a camera control
    the camera stays at rest and the travel is 0. None numbers fall back to camera.follow. Raises BridgeError when
    refused or when it fails (the twin is then removed and the scene restored)."""
    from uebridge import camera
    from uebridge import camera_math as cm
    t0 = time.time()
    cam_cfg = (cfg or {}).get("camera") or {}
    fol = cam_cfg.get("follow") if isinstance(cam_cfg.get("follow"), dict) else {}
    rb = camera.rebase_config(cam_cfg)
    if rb is None:
        raise BridgeError("camera.follow has no re-basing (rebase, pin_joint, pin_rest_cm)")
    src, twin, label, header = _twin_plan(take_name, cfg)
    character = sc.find_character()
    if character is None:
        raise BridgeError("The scene has no character; a re-based twin needs one")
    joints = sc.joints_of(character)
    by_name = {j.Name: j for j in joints}
    root = joints[0]
    pin = rb["pin_joint"]
    head_name = fol.get("rotation_joint") or ""
    missing = [n for n in (pin, head_name) if n not in by_name]
    if missing:
        raise BridgeError("camera.follow names joints the scene does not have: %s" % ", ".join(repr(n) for n in missing))
    rig = camera.find_rig(character)
    amount = float(fol.get("amount", 0.0) if amount is None else amount)
    rotation_amount = float(fol.get("rotation_amount", 1.0) if rotation_amount is None else rotation_amount)
    smooth_frames = int(fol.get("smooth_frames", 0) if smooth_frames is None else smooth_frames)
    blend_back_s = max(0.0, float(fol.get("blend_back_s", DEFAULT_BLEND_BACK_S) if blend_back_s is None else blend_back_s))
    if rig is None:
        amount = 0.0
    axes = fol.get("position_axes")
    axes = None if axes is None else list(axes)
    hooks = _hooks or {}
    sysm = FBSystem()
    scene = sysm.Scene
    start, stop = sc.take_span(src)
    frames = list(range(start, stop + 1))

    # The 3P take's full evaluation (every layer), read before anything changes.
    with sc.SceneGuard():
        sysm.CurrentTake = src
        sampled = sc.sample_globals(joints, frames)
    g3p = {j.Name: sampled[j.LongName] for j in joints}
    invalid = sorted(n for n, per in g3p.items() if any(x != x for m in per for x in m))
    if root.Name in invalid or pin in invalid:
        raise BridgeError("The root or the pin joint has no valid transform (NaN) in '%s'" % take_name)
    common = [j for j in joints if j.Name not in invalid]
    try:
        wanted, travel = cm.rebase_globals({j.Name: g3p[j.Name] for j in common}, root.Name, pin,
                                           camera.root_zero_global(root), camera.root_rest_rotation(root),
                                           rb["pin_rest_game"], amount, smooth_frames, axes,
                                           blend_back_s * float(scene_fps() or 30.0))
    except ValueError as e:
        raise BridgeError("camera.follow: %s" % e)
    degenerate = [j for j in common if any(_degenerate(m) for m in wanted[j.Name])]
    pre_locals = {}
    if degenerate:
        with sc.SceneGuard():
            sysm.CurrentTake = src
            pre_locals = _scene_locals(degenerate, frames)
    curves = None
    if rig is not None:
        zero = camera.root_zero_global(root)
        try:
            curves = cm.follow_curves([zero] * len(frames), [wanted[pin]], g3p[head_name], camera.root_rest_rotation(root),
                                      family, 0.0, rotation_amount, smooth_frames, axes, bool(fol.get("roll", True)))
        except ValueError as e:
            raise BridgeError("camera.follow: %s" % e)
        for k, ch in enumerate(("x", "y", "z")):
            curves["%s_%s" % (family, ch)] = [row[k] for row in travel]

    state = _State()
    prev_take = sysm.CurrentTake
    prev_time = FBTime(sysm.LocalTime)
    selected = [m.LongName for m in sc._selected_models()]
    models_before = set(m.LongName for m in _all_models())
    headers_before = set(t.Name for t in scene.Takes)
    pairs = [p for p in marker_pairs(joints) if p.joint.Name in set(j.Name for j in common)]
    copy = None
    ok = False
    try:
        _remember(state, common + [p.marker for p in pairs])
        sysm.CurrentTake = src
        copy = src.CopyTake(twin)
        if copy is None or sc.find_take(twin) is None:
            raise BridgeError("CopyTake('%s') failed" % twin)
        sysm.CurrentTake = copy
        layers = copy.GetLayerCount()
        if layers > 1:
            # CRITICAL: run-verified (Attack_02, 4 layers): every model's globals after this merge equal the 3P take's
            # within 5e-5; the plot below writes on the base layer, so upper layers would add on top of the result.
            copy.MergeLayers(FBAnimationLayerMergeOptions.kFBAnimLayerMerge_AllLayers_CompleteScene, True,
                             FBMergeLayerMode.kFBMergeLayerModeAutomatic, True)
            if copy.GetLayerCount() != 1:
                raise BridgeError("Merging the twin's %d layers left %d" % (layers, copy.GetLayerCount()))
        copy.SetCurrentLayer(0)
        if "after_take" in hooks:
            hooks["after_take"]()
        kept, measured = _globals_onto_take(copy, state, character, joints, common, pairs, wanted, frames,
                                            lambda names, fr: {n: pre_locals[n] for n in names}, True,
                                            {k: v for k, v in hooks.items() if k != "after_take"})
        worst_cm, worst_joint, worst_rot, worst_rot_at, _hidden = measured
        cam_msg = "no camera control in this scene, camera left at rest (no travel)"
        if curves is not None:
            camera.apply_curves(twin, curves, family, cam_cfg, start, character)
            span = max(max(abs(v) for v in row) for row in travel) if travel else 0.0
            sm = ("smoothed over %d frames" % smooth_frames) if smooth_frames > 1 else "not smoothed"
            cam_msg = "camera follows the head: travel %g %% (up to %.2f cm, blend back %g s), rotation %g %%, %s" % (
                round(amount * 100.0, 1), span, blend_back_s, round(rotation_amount * 100.0, 1), sm)
            end_off = max(abs(v) for v in travel[-1]) if travel else 0.0
            if end_off > 0.01:
                cam_msg += "; WARNING: the camera ends %.2f cm off its zero pose (no blend back)" % end_off
        if "after_camera" in hooks:
            hooks["after_camera"]()
        msgs = ["'%s' re-based from '%s' (%d frames): root on its zero pose, %s pinned to the camera" % (
            twin, take_name, len(frames), pin)]
        if layers > 1:
            msgs.append("%d layers merged into one" % layers)
        msgs.append("%d markers + control rig keyed, worst %.3f cm (%s), rotation/scale %.2e (%s)" % (
            len(pairs), worst_cm, worst_joint, worst_rot, worst_rot_at))
        if worst_cm > REBASE_WARN_CM:
            msgs.append("WARNING: the twin does NOT follow the re-based motion there (a joint the rig drives itself?)")
        if invalid:
            msgs.append("%d joints with NaN in the 3P take left out: %s" % (len(invalid), ", ".join(invalid[:8])))
        if kept:
            msgs.append("%d joints without a control keep keys: %s" % (len(kept), ", ".join(kept[:8])))
        msgs.append(cam_msg)
        _file_twin(copy, twin, label, header, msgs)
        msgs.append("%.1f s" % (time.time() - t0))
        ok = True
        return twin, "; ".join(msgs)
    finally:
        if not ok:
            try:
                _restore_rig(state)
                scene.Evaluate()
                if prev_take is not None:
                    sysm.CurrentTake = prev_take
                for t in [t for t in scene.Takes if t.Name not in headers_before]:
                    t.FBDelete()
                for m in [m for m in _all_models() if m.LongName not in models_before]:
                    m.FBDelete()
                FBPlayerControl().Goto(prev_time)
                scene.Evaluate()
                _restore_animated(state)  # last: SetCandidate must come after every take switch and time change
            except Exception:
                traceback.print_exc()
        try:
            want = set(selected)
            for m in sc._selected_models():
                if m.LongName not in want:
                    m.Selected = False
            for m in _all_models():
                if m.LongName in want and not m.Selected:
                    m.Selected = True
            scene.Evaluate()
        except Exception:
            pass


# MARK: Drafts

def apply_draft(take_name: str, draft_path: str, cfg: dict) -> str:
    """Key a first-person camera draft (JSON written by the game, schema 1) onto the camera control of `take_name`
    through camera.apply_curves. Arm and weapon changes from a draft are NOT handled here (no real draft exists yet).
    Raises BridgeError on a bad draft (schema, frame count or fps against the take, curve lengths, missing camera module)."""
    import json
    if not os.path.isfile(draft_path):
        raise BridgeError("No such draft: %s" % draft_path)
    try:
        with open(draft_path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise BridgeError("Cannot read the draft %s: %s" % (draft_path, e))
    if d.get("schema") != 1:
        raise BridgeError("Draft schema %r is not supported (want 1)" % d.get("schema"))
    take = sc.find_take(take_name)
    if take is None:
        raise BridgeError("No take named '%s'" % take_name)
    start, stop = sc.take_span(take)
    n = stop - start + 1
    fc = d.get("frame_count")
    if fc != n:
        raise BridgeError("The draft has %r frames; take '%s' has %d (%d-%d)" % (fc, take_name, n, start, stop))
    fps = scene_fps()
    dfps = float(d.get("fps") or 0.0)
    if fps and abs(dfps - fps) > 0.01:
        raise BridgeError("The draft runs at %g fps, the scene at %g fps" % (dfps, fps))
    family = d.get("family")
    curves = d.get("curves") or {}
    if not family or not curves:
        raise BridgeError("The draft has no family or no curves")
    bad = [k for k, v in curves.items() if not isinstance(v, list) or len(v) != n]
    if bad:
        raise BridgeError("Draft curves with a length other than %d: %s" % (n, ", ".join(sorted(bad))))
    try:
        from uebridge import camera
    except ImportError as e:
        raise BridgeError("The camera module is not available: %s" % e)
    cam_cfg = (cfg or {}).get("camera", {})
    camera.apply_curves(take_name, curves, family, cam_cfg, start)
    return "draft %s: %d curves x %d frames (family %s) keyed on take '%s'" % (
        d.get("asset", os.path.basename(draft_path)), len(curves), n, family, take_name)
