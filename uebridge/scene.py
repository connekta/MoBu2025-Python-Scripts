"""Scene helpers (no Qt): joints, characters, a guard that restores scene state, sampling, snapshots."""
import hashlib

from uebridge import BridgeError
from uebridge.mobu import boot

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

# CRITICAL: FBModelRoot is NOT a subclass of FBModelSkeleton (the real rig's top joint `root` is one).
JOINT_TYPES = (FBModelSkeleton, FBModelRoot)
TEMP_TAKE_PREFIX = "__uebridge_"


def is_joint(m) -> bool:
    return isinstance(m, JOINT_TYPES)


def frame_time(frame: int) -> "FBTime":
    return FBTime(0, 0, 0, int(frame))


# MARK: Characters and joints

def find_character(name=None):
    """The character named `name` (Name or LongName); without a name the only character, or None if there is none."""
    chars = list(FBSystem().Scene.Characters)
    if name:
        for c in chars:
            if c.Name == name or c.LongName == name:
                return c
        raise BridgeError("No character named '%s' (scene has: %s)" % (name, ", ".join(c.LongName for c in chars) or "none"))
    if not chars:
        return None
    if len(chars) > 1:
        raise BridgeError("The scene has %d characters (%s); name the one to export"
                          % (len(chars), ", ".join(c.LongName for c in chars)))
    return chars[0]


def _joint_tree(top) -> list:
    """`top` and every joint below it, parents before children. Descends through joints only (skips nulls etc.)."""
    out = []
    stack = [top]
    while stack:
        m = stack.pop()
        out.append(m)
        kids = [c for c in m.Children if is_joint(c)]
        stack.extend(reversed(kids))
    return out


def top_joint_of(model):
    """Walk up from `model` while the parent is a joint."""
    m = model
    while m.Parent is not None and is_joint(m.Parent):
        m = m.Parent
    return m


def joints_of(character=None, top=None) -> list:
    """The skeleton's joints, parents before children.

    character: FBCharacter or its name. Without character and top, the scene's only character is used; with several
    characters a BridgeError is raised; with none, every joint in the scene is returned.
    """
    if isinstance(character, str):
        character = find_character(character)
    if character is None and top is None:
        character = find_character()  # raises when several exist
    if character is not None and top is None:
        hips = character.GetModel(FBBodyNodeId.kFBHipsNodeId)
        if hips is None or not is_joint(hips):
            raise BridgeError("Character '%s' has no hips joint" % character.LongName)
        top = top_joint_of(hips)
    if top is not None:
        if not is_joint(top):
            raise BridgeError("'%s' is not a joint" % top.LongName)
        joints = _joint_tree(top)
    else:
        roots = [m for m in FBSystem().Scene.Components
                 if is_joint(m) and not (m.Parent is not None and is_joint(m.Parent))]
        joints = []
        for r in roots:
            joints.extend(_joint_tree(r))
    if not joints:
        raise BridgeError("No joint found in the scene")
    return joints


def find_take(name):
    for t in FBSystem().Scene.Takes:
        if t.Name == name:
            return t
    return None


def take_span(take) -> tuple:
    span = take.LocalTimeSpan
    return span.GetStart().GetFrame(), span.GetStop().GetFrame()


def _selected_models() -> list:
    return [c for c in FBSystem().Scene.Components if isinstance(c, FBModel) and c.Selected]


def delete_temp_takes() -> int:
    sysm = FBSystem()
    temps = [t for t in sysm.Scene.Takes if t.Name.startswith(TEMP_TAKE_PREFIX)]
    cur = sysm.CurrentTake
    if temps and cur is not None and cur.Name.startswith(TEMP_TAKE_PREFIX):
        keep = [t for t in sysm.Scene.Takes if not t.Name.startswith(TEMP_TAKE_PREFIX)]
        if keep:
            sysm.CurrentTake = keep[0]
    for t in temps:
        t.FBDelete()
    return len(temps)


# MARK: Guard

class SceneGuard:
    """Restores current take, local time, model selection and every character's ActiveInput on exit.
    Deletes takes named `__uebridge_*` on entry (crashed run) and on exit."""

    def __enter__(self):
        sysm = FBSystem()
        delete_temp_takes()
        self.take = sysm.CurrentTake
        self.time = FBTime(sysm.LocalTime)
        self.selected = _selected_models()
        self.inputs = [(c, c.ActiveInput) for c in sysm.Scene.Characters]
        return self

    def __exit__(self, exc_type, exc, tb):
        sysm = FBSystem()
        try:
            if self.take is not None:
                sysm.CurrentTake = self.take
            delete_temp_takes()
            for c, active in self.inputs:
                if c.ActiveInput != active:
                    c.ActiveInput = active
            # pyfbsdk may hand out a new wrapper per access, so compare by name, not identity.
            want = set(m.LongName for m in self.selected)
            for m in _selected_models():
                if m.LongName not in want:
                    m.Selected = False
            for m in self.selected:
                if not m.Selected:
                    m.Selected = True
            FBPlayerControl().Goto(self.time)
            sysm.Scene.Evaluate()
        except Exception:
            if exc_type is None:
                raise
        return False


# MARK: Sampling

def matrix_to_list(m) -> list:
    return [float(m[i]) for i in range(16)]


def sample_globals(models, frames) -> dict:
    """{LongName: [16 floats per frame]} of each model's global matrix, evaluated live at each frame."""
    sysm = FBSystem()
    pc = FBPlayerControl()
    saved = FBTime(sysm.LocalTime)
    out = {m.LongName: [] for m in models}
    mat = FBMatrix()
    try:
        preroll(frames[0] if frames else 0)
        for f in frames:
            pc.Goto(frame_time(f))
            sysm.Scene.Evaluate()
            for m in models:
                m.GetMatrix(mat)  # global by default
                out[m.LongName].append(matrix_to_list(mat))
    finally:
        pc.Goto(saved)
        sysm.Scene.Evaluate()
    return out


def preroll(first_frame: int) -> None:
    """CRITICAL: the first Evaluate after a take switch or a key edit can return the previous state (run: a camera
    sampled at the take's first frame read the other take's value). Evaluate one other frame first."""
    FBPlayerControl().Goto(frame_time(int(first_frame) + 1))
    FBSystem().Scene.Evaluate()


# MARK: Snapshot

def _fcurves(prop) -> list:
    node = prop.GetAnimationNode()
    if node is None:
        return []
    return [n.FCurve for n in node.Nodes] if len(node.Nodes) else [node.FCurve]


def snapshot() -> dict:
    """Scene state for tests and debug checks: takes, characters, constraints, selection, user properties, curve hashes
    of the BASE layer, local pose of every marker and null at each take's start, middle and end ("poses").
    Restores current take, layer and time.
    CRITICAL: never read a curve (FCurve, Nodes[i], KeyCount) on a non-base layer: the read CREATES an empty curve there,
    which changes what the take evaluates to and is saved with the scene (run: the next plot of a 4-layer take wrote NaN
    on 112 joints, also after save + reopen). The upper layers are covered by "poses"."""
    sysm = FBSystem()
    scene = sysm.Scene
    cur = sysm.CurrentTake
    saved_time = FBTime(sysm.LocalTime)
    h = {}
    h["takes"] = [(t.Name,) + take_span(t) + (t.GetLayerCount(),) for t in scene.Takes]
    h["current"] = cur.Name if cur else None
    h["time"] = saved_time.GetFrame()
    h["chars"] = [(c.LongName, c.ActiveInput, str(c.InputType)) for c in scene.Characters]
    h["constraints"] = [(c.LongName, c.Active) for c in scene.Constraints]
    h["selected"] = sorted(m.LongName for m in _selected_models())
    models = [c for c in scene.Components if isinstance(c, FBModel)]
    h["user_props"] = {m.LongName: sorted(p.Name for p in m.PropertyList if p.IsUserProperty())
                       for m in models if is_joint(m)}
    curves = {}
    poses = {}
    pc = FBPlayerControl()
    vec = FBVector3d()
    controls = [m for m in models if isinstance(m, (FBModelMarker, FBModelNull))]
    for t in scene.Takes:
        sysm.CurrentTake = t
        cur_layer = t.GetCurrentLayer()
        for li in (0,):
            if cur_layer != 0:
                t.SetCurrentLayer(0)
            for m in models:
                for p in m.PropertyList:
                    if not (p.IsAnimatable() and p.IsAnimated()):
                        continue
                    for i, fc in enumerate(_fcurves(p)):
                        if fc is None:
                            continue
                        s = ";".join("%d:%.5f" % (k.Time.Get(), k.Value) for k in fc.Keys)
                        curves["%s|%d|%s|%s|%d" % (t.Name, li, m.LongName, p.Name, i)] = hashlib.md5(s.encode()).hexdigest()
        if cur_layer != 0:
            t.SetCurrentLayer(cur_layer)
        # What the owner SEES on his controls (all layers together): catches values carried over between takes
        # and any change on an upper layer.
        first, last = take_span(t)
        preroll(first)
        for f in sorted({first, (first + last) // 2, last}):
            pc.Goto(frame_time(f))
            scene.Evaluate()
            for m in controls:
                m.GetVector(vec, FBModelTransformationType.kModelTranslation, False)
                tr = tuple(round(vec[i], 4) + 0.0 for i in range(3))
                m.GetVector(vec, FBModelTransformationType.kModelRotation, False)
                ro = tuple(round(vec[i], 4) + 0.0 for i in range(3))
                key = "%s|%s" % (t.Name, m.LongName)
                poses[key] = poses.get(key, ()) + tr + ro
    if cur is not None:
        sysm.CurrentTake = cur
    FBPlayerControl().Goto(saved_time)
    scene.Evaluate()
    h["curves"] = curves
    h["poses"] = poses
    h["file"] = FBApplication().FBXFileName
    return h


def diff_snapshots(a: dict, b: dict) -> dict:
    """{} when identical; otherwise {key: (a, b)} and for curves the first 20 changed keys."""
    d = {}
    for k in sorted(set(a) | set(b)):
        if k in ("curves", "user_props", "poses"):
            continue
        if a.get(k) != b.get(k):
            d[k] = (a.get(k), b.get(k))
    ua, ub = a.get("user_props", {}), b.get("user_props", {})
    up = {n: (ua.get(n), ub.get(n)) for n in sorted(set(ua) | set(ub)) if ua.get(n) != ub.get(n)}
    if up:
        d["user_props"] = up
    ca, cb = a.get("curves", {}), b.get("curves", {})
    changed = sorted(k for k in set(ca) | set(cb) if ca.get(k) != cb.get(k))
    if changed:
        d["curves_changed"] = {"count": len(changed), "first": changed[:20]}
    pa, pb = a.get("poses", {}), b.get("poses", {})
    moved = sorted(k for k in set(pa) | set(pb) if pa.get(k) != pb.get(k))
    if moved:
        d["poses_changed"] = {"count": len(moved), "first": [(k, pa.get(k), pb.get(k)) for k in moved[:20]]}
    return d
