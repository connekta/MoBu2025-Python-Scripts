"""Export core (no Qt): bake one take onto the joints in a temp copy and save only the joints and that take."""
import math
import os
import re
import struct
import time
import traceback
import zlib
from array import array
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from uebridge import BridgeError
from uebridge.mobu import boot
from uebridge import scene as sc

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

TEMP_TAKE = sc.TEMP_TAKE_PREFIX + "export"
MIN_SCALE = 1e-3   # a zero scale is raised to this for the export
_ZERO_SCALE = 1e-6

_FPS_BY_MODE = {
    "kFBTimeMode24Frames": 24.0, "kFBTimeMode25Frames": 25.0, "kFBTimeMode30Frames": 30.0,
    "kFBTimeMode2997Frames": 29.97, "kFBTimeMode2997Frames_Drop": 29.97, "kFBTimeMode48Frames": 48.0,
    "kFBTimeMode50Frames": 50.0, "kFBTimeMode60Frames": 60.0, "kFBTimeMode5994Frames": 59.94,
    "kFBTimeMode100Frames": 100.0, "kFBTimeMode120Frames": 120.0, "kFBTimeMode1000Frames": 1000.0,
}


@dataclass
class ExportJob:
    take_name: str
    path: str
    joints: list
    file_take_name: Optional[str] = None
    curves: Optional[Dict[str, List[float]]] = None  # one value per frame of the take's span, keyed on joints[0]
    ascii: bool = False


@dataclass
class ExportResult:
    ok: bool = False
    path: str = ""
    error: Optional[str] = None
    start: int = 0
    stop: int = 0
    fps: float = 0.0
    frame_count: int = 0
    joint_count: int = 0
    seconds: float = 0.0
    bytes: int = 0
    warnings: List[str] = field(default_factory=list)


def scene_fps() -> float:
    pc = FBPlayerControl()
    try:
        v = float(pc.GetTransportFpsValue())
        if v > 0:
            return v
    except Exception:
        pass
    mode = pc.GetTransportFps()
    return _FPS_BY_MODE.get(str(mode).split(".")[-1], 0.0)


def take_span(take) -> tuple:
    return sc.take_span(take)


def _plot_options():
    po = FBPlotOptions()
    po.PlotOnFrame = True
    po.PlotPeriod = FBTime(0, 0, 0, 1)
    po.PlotAllTakes = False
    po.UseConstantKeyReducer = False
    po.PlotTranslationOnRootOnly = False
    po.RotationFilterToApply = FBRotationFilter.kFBRotationFilterUnroll
    return po


def _save_options(temp_take: str, dest_name: str, joints: list, ascii: bool):
    o = FBFbxOptions(False)
    o.SetAll(FBElementAction.kFBElementActionDiscard, False)
    o.Bones = FBElementAction.kFBElementActionSave
    o.BonesAnimation = True
    o.Models = FBElementAction.kFBElementActionSave
    o.ModelsAnimation = True
    for s in ("BaseCameras", "CameraSwitcherSettings", "CurrentCameraSettings", "GlobalLightingSettings"):
        setattr(o, s, False)
    # CRITICAL: discarding TransportSettings writes frame rate "default" instead of the scene's (30 fps).
    o.TransportSettings = True
    o.EmbedMedia = False
    o.UseASCIIFormat = bool(ascii)
    o.UpdateRecentFiles = False
    found = False
    for i in range(o.GetTakeCount()):
        sel = o.GetTakeName(i) == temp_take
        o.SetTakeSelect(i, sel)
        if sel:
            found = True
            o.SetTakeDestinationName(i, dest_name)
    if not found:
        raise BridgeError("Temp take '%s' not offered by FBFbxOptions" % temp_take)
    # CRITICAL: a plain Python list; an FBComponentList is not accepted here.
    o.SetObjectsToSave(list(joints))
    return o


def _write_curves(top, curves: Dict[str, List[float]], start: int, stop: int, created: list, made_animated: list) -> None:
    """Key each curve on `top` in the CURRENT take (the temp copy), one linear key per frame."""
    n = stop - start + 1
    for name, values in curves.items():
        if len(values) != n:
            raise BridgeError("Curve '%s' has %d values; the take has %d frames (%d-%d)" % (name, len(values), n, start, stop))
        prop = top.PropertyList.Find(name)
        is_new = prop is None
        if is_new:
            prop = top.PropertyCreate(name, FBPropertyType.kFBPT_double, "Number", True, True, None)
            if prop is None:
                raise BridgeError("Could not create property '%s' on '%s'" % (name, top.LongName))
            created.append(prop)
        elif not prop.IsUserProperty():
            raise BridgeError("'%s' on '%s' is a built-in property, not a curve slot" % (name, top.LongName))
        if not prop.IsAnimated():
            prop.SetAnimated(True)
            if not is_new:
                made_animated.append(prop)
        node = prop.GetAnimationNode()
        fc = node.FCurve
        fc.EditClear()  # only the temp take's keys; other takes keep theirs
        for i, v in enumerate(values):
            k = fc.KeyAdd(sc.frame_time(start + i), float(v))
            try:
                fc.Keys[k].Interpolation = FBInterpolation.kFBInterpolationLinear
            except Exception:
                pass


def _remove_curves(top, created: list, made_animated: list) -> None:
    for prop in made_animated:
        try:
            prop.SetAnimated(False)
        except Exception:
            pass
    for prop in created:
        top.PropertyRemove(prop)


# MARK: Zero scale

def _clamp_models(take, models, start: int, raised_static: list, changed: list) -> None:
    """One pass of _clamp_zero_scales over `models`."""
    animated = []
    for m in models:
        p = m.Scaling
        if p.IsAnimated():
            animated.append((m, p))
            continue
        v = [float(x) for x in p.Data]
        if any(abs(x) < _ZERO_SCALE for x in v):
            raised_static.append((p, v))
            p.Data = FBVector3d(*[MIN_SCALE if abs(x) < _ZERO_SCALE else x for x in v])
            changed.append(m.LongName)
    n_layers = take.GetLayerCount()
    cur_layer = take.GetCurrentLayer()
    try:
        # CRITICAL: the base layer only. Reading a curve on another layer creates an empty curve there, which changes
        # what the take evaluates to (scene.snapshot has the run). A zero on an upper layer is caught by find_nonfinite.
        for li in (0,):
            if cur_layer != 0:
                take.SetCurrentLayer(0)
            for m, p in animated:
                node = p.GetAnimationNode()
                if node is None:
                    continue
                hit = False
                data = None
                for i, c in enumerate(node.Nodes):
                    fc = c.FCurve
                    if fc is None:
                        continue
                    n = len(fc.Keys)
                    if n:
                        # KeyGetValue is ~13x faster than reading FBFCurveKey.Value (35k baked keys: 6 ms vs 80 ms).
                        get = fc.KeyGetValue
                        for k in range(n):
                            if abs(get(k)) < _ZERO_SCALE:
                                fc.KeySetValue(k, MIN_SCALE)
                                hit = True
                    elif li == 0:
                        if data is None:
                            data = p.Data
                        if abs(data[i]) < _ZERO_SCALE:
                            fc.KeyAdd(sc.frame_time(start), MIN_SCALE)
                            hit = True
                if hit and m.LongName not in changed:
                    changed.append(m.LongName)
    finally:
        if cur_layer != 0:
            take.SetCurrentLayer(cur_layer)


def _clamp_zero_scales(take, start: int, raised_static: list) -> List[str]:
    """Raise every scale of exactly 0 to MIN_SCALE in `take`, the CURRENT temp copy: zero keys on the base layer; a key-less
    base-layer curve holding 0 gets one MIN_SCALE key at `start` (temp take only). A non-animated zero is raised in place
    and appended to `raised_static` for _restore_static_scales. Non-joint models first, then joints.
    Returns the LongNames of the models changed."""
    changed = []
    models = [m for m in FBSystem().Scene.Components if isinstance(m, FBModel)]
    _clamp_models(take, [m for m in models if not sc.is_joint(m)], start, raised_static, changed)
    if changed:
        # CRITICAL: a joint's Data is its EVALUATED scale; a joint driven by a zero control reads 0 until re-evaluated,
        # and raising (then restoring) that value would write 0 into the joint's own base scale.
        pc, scn = FBPlayerControl(), FBSystem().Scene
        for f in (start + 1, start):
            pc.Goto(sc.frame_time(f))
            scn.Evaluate()
    _clamp_models(take, [m for m in models if sc.is_joint(m)], start, raised_static, changed)
    return changed

def _restore_static_scales(raised_static: list) -> None:
    """Puts back the non-animated scales _clamp_zero_scales raised. Call with the animator's take current."""
    for p, v in raised_static:
        try:
            # CRITICAL: Scaling.Data = 0 is refused (it reads 1 afterwards); an animation node candidate of 0 sticks.
            p.SetAnimated(True)
            p.GetAnimationNode().SetCandidate(v)
            p.SetAnimated(False)
        except Exception:
            pass


def _zero_scale_warning(name: str) -> str:
    return "%s: scale 0 raised to %g for the export (a zero scale leaves the joints it drives without a valid transform)" % (
        name, MIN_SCALE)


# MARK: Non-finite check

_ASCII_NONFINITE = re.compile(rb"[,:\s]-?(?:nan|inf|1\.#[a-z]+\d*)(?:\(\w+\))?(?!\w)", re.I)


def find_nonfinite(path: str) -> tuple:
    """(count, model names) of NaN / inf values in a written FBX: key values and scalar properties under Objects
    (binary; names only for values inside a Model's own properties), any number (ASCII, no names).
    Reads the file bytes only, no FBX SDK."""
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"Kaydara FBX Binary"):
        return len(_ASCII_NONFINITE.findall(data)), []
    wide = struct.unpack_from("<I", data, 23)[0] >= 7500
    hdr = struct.Struct("<QQQB" if wide else "<IIIB")
    keys = bytearray()
    bad = [0]
    models = []

    def hit(owner, n):
        bad[0] += n
        if n and owner and owner not in models:
            models.append(owner)

    def walk(pos, end, inside, owner):
        while pos + hdr.size <= end:
            eo, nprops, _plen, nl = hdr.unpack_from(data, pos)
            if eo == 0:
                return
            name = data[pos + hdr.size:pos + hdr.size + nl]
            if not inside and name != b"Objects":
                pos = eo
                continue
            p = pos + hdr.size + nl
            strings = []
            for _ in range(nprops):
                t = data[p]
                p += 1
                if t in b"fdlib":
                    _n, enc, cl = struct.unpack_from("<III", data, p)
                    p += 12
                    # CRITICAL: only KeyValueFloat among float arrays; KeyAttrDataFloat packs ints into float slots.
                    if t == 0x64 or (t == 0x66 and name == b"KeyValueFloat"):
                        raw = zlib.decompress(data[p:p + cl]) if enc else data[p:p + cl]
                        if t == 0x66:
                            keys.extend(raw)
                        else:
                            a = array("d")
                            a.frombytes(raw)
                            hit(owner, sum(1 for v in a if not math.isfinite(v)))
                    p += cl
                elif t in b"SR":
                    n = struct.unpack_from("<I", data, p)[0]
                    if name == b"Model" and t == 0x53:
                        strings.append(data[p + 4:p + 4 + n])
                    p += 4 + n
                elif t == 0x44:  # D
                    hit(owner, not math.isfinite(struct.unpack_from("<d", data, p)[0]))
                    p += 8
                elif t == 0x46:  # F
                    hit(owner, not math.isfinite(struct.unpack_from("<f", data, p)[0]))
                    p += 4
                else:
                    p += {0x59: 2, 0x43: 1, 0x49: 4, 0x4C: 8}[t]
            if p < eo:
                sub = owner
                if name == b"Model" and strings:
                    sub = strings[0].split(b"\x00\x01")[0].decode("utf-8", "replace")
                walk(p, eo, True, sub)
            pos = eo

    walk(27, len(data), False, None)
    a = array("f")
    a.frombytes(bytes(keys))
    if not math.isfinite(sum(a)):
        hit(None, sum(1 for v in a if not math.isfinite(v)))
    return bad[0], models


def _nonfinite_joints(path: str) -> List[str]:
    """Joints whose global matrix holds NaN / inf on some frame of the file (slow: only for the error message)."""
    try:
        from uebridge.fbxfile import read_fbx
        d = read_fbx(path)
    except Exception:
        return []
    return [n for n, frames in d["globals"].items() if any(not math.isfinite(v) for m in frames for v in m)]


def _reject_nonfinite(path: str, count: int, models: List[str]) -> str:
    names = list(models) + [n for n in _nonfinite_joints(path) if n not in models]
    rejected = path + ".rejected"
    try:
        if os.path.exists(rejected):
            os.remove(rejected)
        os.replace(path, rejected)
        kept = "kept as %s" % rejected
    except OSError as e:
        try:
            os.remove(path)
            kept = "removed"
        except OSError:
            kept = "could not be moved away (%s)" % e
    if names:
        what = "%d joints (%s%s)" % (len(names), ", ".join(names[:5]), ", ..." if len(names) > 5 else "")
    else:
        what = "%d values" % count
    return "The written take holds NaN / inf on %s; a zero scale on a joint or a control is the usual cause. The file was %s" % (
        what, kept)


def _verify_file(path: str, save_ok, t_start: float) -> Optional[str]:
    if save_ok is not True:
        return "FileSave returned %r" % (save_ok,)
    if not os.path.isfile(path):
        return "FileSave returned True but the file does not exist: %s" % path
    size = os.path.getsize(path)
    if size <= 0:
        return "The written file is empty: %s" % path
    mtime = os.path.getmtime(path)
    if mtime < t_start - 0.05:
        return "The file was not rewritten (modified %.3f s before the export started): %s" % (t_start - mtime, path)
    return None


def export_take(job: ExportJob) -> ExportResult:
    """Never raises. The scene is left as it was (take, time, selection, character input, curves, properties)."""
    t_start = time.time()
    res = ExportResult(path=job.path, joint_count=len(job.joints or []), fps=0.0)
    sysm = FBSystem()
    try:
        if not job.joints:
            raise BridgeError("No joints to export")
        folder = os.path.dirname(os.path.abspath(job.path))
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            raise BridgeError("Cannot create the target folder '%s': %s" % (folder, e))
        if not os.path.isdir(folder):
            raise BridgeError("The target folder is not a folder: %s" % folder)
        res.fps = scene_fps()
        with sc.SceneGuard():
            src = sc.find_take(job.take_name)
            if src is None:
                raise BridgeError("No take named '%s'" % job.take_name)
            res.start, res.stop = sc.take_span(src)
            res.frame_count = res.stop - res.start + 1
            sysm.CurrentTake = src
            top = job.joints[0]
            created, made_animated, raised_static = [], [], []
            tmp = src.CopyTake(TEMP_TAKE)  # becomes the current take; keeps all layers
            try:
                sysm.CurrentTake = tmp
                res.warnings = [_zero_scale_warning(n) for n in _clamp_zero_scales(tmp, res.start, raised_static)]
                # CRITICAL: one plot bakes HumanIK- and constraint-driven joints; it returns None.
                tmp.PlotTakeOnObjects(_plot_options(), list(job.joints))
                # CRITICAL: the file's static Lcl values come from the LAST evaluation (another take, or before the
                # clamp); a NaN there fails the export even when every key is finite.
                FBPlayerControl().Goto(sc.frame_time(res.start))
                sysm.Scene.Evaluate()
                if job.curves:
                    _write_curves(top, job.curves, res.start, res.stop, created, made_animated)
                opts = _save_options(TEMP_TAKE, job.file_take_name or job.take_name, job.joints, job.ascii)
                save_ok = FBApplication().FileSave(job.path, opts)
                err = _verify_file(job.path, save_ok, t_start)
                if err:
                    raise BridgeError(err)
            finally:
                sysm.CurrentTake = src
                tmp.FBDelete()
                _restore_static_scales(raised_static)
                _remove_curves(top, created, made_animated)
        try:
            bad, bad_models = find_nonfinite(job.path)
        except Exception as e:  # the scan reads the file's bytes itself; its own failure must not fail a good export
            bad, bad_models = 0, []
            res.warnings.append("the file could not be checked for NaN / inf (%s: %s)" % (type(e).__name__, e))
        if bad:
            raise BridgeError(_reject_nonfinite(job.path, bad, bad_models))
        res.bytes = os.path.getsize(job.path)
        res.ok = True
    except BridgeError as e:
        res.error = str(e)
    except Exception:
        res.error = traceback.format_exc()
    res.seconds = time.time() - t_start
    return res
