"""Read an exported FBX with the FBX SDK Python module `fbx` (no pyfbsdk; runs in mobupy or MotionBuilder's python.exe).

`fbx` is only importable from MotionBuilder's bundled interpreter; it is imported lazily inside read_fbx.
"""
from uebridge import BridgeError


def _fbx():
    try:
        import fbx  # noqa: F401
    except ImportError as e:
        raise BridgeError("The FBX SDK Python module 'fbx' cannot be imported (%s); run inside MotionBuilder or with its "
                          "bundled python.exe" % e)
    return fbx


def _node_type(fbx, node) -> str:
    a = node.GetNodeAttribute()
    if a is None:
        return "other"
    E = fbx.FbxNodeAttribute.EType
    return {E.eSkeleton: "skeleton", E.eNull: "null", E.eMarker: "marker", E.eMesh: "mesh",
            E.eCamera: "camera", E.eLight: "light"}.get(a.GetAttributeType(), "other")


def _objects(fbx, scene, cls) -> list:
    crit = fbx.FbxCriteria.ObjectType(cls.ClassId)
    return [scene.GetSrcObject(crit, i) for i in range(scene.GetSrcObjectCount(crit))]


def _amatrix_to_list(m) -> list:
    return [float(m.Get(r, c)) for r in range(4) for c in range(4)]


def _eval_curve(curve, t) -> float:
    v = curve.Evaluate(t)
    return float(v[0] if isinstance(v, (tuple, list)) else v)


def read_fbx(path: str, matrices: bool = True) -> dict:
    """{path, fps, up_axis, unit_cm, node_count, types{type:{count,names}}, stacks[{name,start,stop}], constraints,
    characters, frames, globals{joint:[16 floats per frame]} (when matrices), user_props{node:[{name,type,animated,keys,
    values}]}}. Node names are in file (depth-first) order."""
    fbx = _fbx()
    mgr = fbx.FbxManager.Create()
    try:
        ios = fbx.FbxIOSettings.Create(mgr, fbx.IOSROOT)
        mgr.SetIOSettings(ios)
        imp = fbx.FbxImporter.Create(mgr, "")
        if not imp.Initialize(path, -1, ios):
            raise IOError("FBX SDK cannot open %s: %s" % (path, imp.GetStatus().GetErrorString()))
        scene = fbx.FbxScene.Create(mgr, "s")
        if not imp.Import(scene):
            raise IOError("FBX SDK import failed for %s" % path)
        imp.Destroy()

        gs = scene.GetGlobalSettings()
        tm = gs.GetTimeMode()
        up = gs.GetAxisSystem().GetUpVector()
        up_v = up[0] if isinstance(up, (tuple, list)) else up
        E = fbx.FbxAxisSystem.EUpVector
        up_axis = {E.eXAxis: "X", E.eYAxis: "Y", E.eZAxis: "Z"}.get(up_v, str(up_v))

        nodes = []

        def walk(n):
            nodes.append(n)
            for i in range(n.GetChildCount()):
                walk(n.GetChild(i))

        root = scene.GetRootNode()
        for i in range(root.GetChildCount()):
            walk(root.GetChild(i))

        types = {}
        for n in nodes:
            types.setdefault(_node_type(fbx, n), []).append(n.GetName())

        stacks = []
        for st in _objects(fbx, scene, fbx.FbxAnimStack):
            sp = st.GetLocalTimeSpan()
            stacks.append({"name": st.GetName(), "start": int(sp.GetStart().GetFrameCount(tm)),
                           "stop": int(sp.GetStop().GetFrameCount(tm))})

        out = {
            "path": path,
            "fps": float(fbx.FbxTime.GetFrameRate(tm)),
            "up_axis": up_axis,
            "unit_cm": float(gs.GetSystemUnit().GetScaleFactor()),
            "node_count": len(nodes),
            "types": {k: {"count": len(v), "names": v} for k, v in types.items()},
            "stacks": stacks,
            "constraints": len(_objects(fbx, scene, fbx.FbxConstraint)),
            "characters": len(_objects(fbx, scene, fbx.FbxCharacter)),
            "globals": {},
            "user_props": {},
        }

        frames = []
        layer = None
        if stacks:
            st = _objects(fbx, scene, fbx.FbxAnimStack)[0]
            scene.SetCurrentAnimationStack(st)
            layer = st.GetSrcObject(fbx.FbxCriteria.ObjectType(fbx.FbxAnimLayer.ClassId), 0)
            frames = list(range(stacks[0]["start"], stacks[0]["stop"] + 1))
        out["frames"] = frames
        times = []
        for f in frames:
            t = fbx.FbxTime()
            t.SetFrame(f, tm)
            times.append(t)

        if matrices:
            for n in nodes:
                if _node_type(fbx, n) != "skeleton":
                    continue
                out["globals"][n.GetName()] = [_amatrix_to_list(n.EvaluateGlobalTransform(t)) for t in times]

        for n in nodes:
            p = n.GetFirstProperty()
            while p.IsValid():
                if p.GetFlag(fbx.FbxPropertyFlags.EFlags.eUserDefined):
                    curve = None
                    if layer is not None:
                        cn = p.GetCurveNode(layer)
                        if cn and cn.GetChannelsCount() and cn.GetCurveCount(0):
                            curve = cn.GetCurve(0, 0)
                    entry = {"name": str(p.GetName()), "type": str(p.GetPropertyDataType().GetName()),
                             "animated": curve is not None and curve.KeyGetCount() > 0,
                             "keys": curve.KeyGetCount() if curve is not None else 0,
                             "values": [_eval_curve(curve, t) for t in times] if curve is not None else []}
                    out["user_props"].setdefault(n.GetName(), []).append(entry)
                p = n.GetNextProperty(p)
        return out
    finally:
        mgr.Destroy()


def summary(data: dict) -> dict:
    s = dict(data)
    s.pop("globals", None)
    s["user_props"] = {n: [{k: v for k, v in e.items() if k != "values"} for e in lst] for n, lst in data["user_props"].items()}
    s["types"] = {k: v["count"] for k, v in data["types"].items()}
    s.pop("frames", None)
    return s
