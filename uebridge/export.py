"""Export core (no Qt): bake one take onto the joints in a temp copy and save only the joints and that take."""
import os
import time
import traceback
from dataclasses import dataclass
from typing import Dict, List, Optional

from uebridge import BridgeError
from uebridge.mobu import boot
from uebridge import scene as sc

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

TEMP_TAKE = sc.TEMP_TAKE_PREFIX + "export"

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
            created, made_animated = [], []
            tmp = src.CopyTake(TEMP_TAKE)  # becomes the current take; keeps all layers
            try:
                sysm.CurrentTake = tmp
                # CRITICAL: one plot bakes HumanIK- and constraint-driven joints; it returns None.
                tmp.PlotTakeOnObjects(_plot_options(), list(job.joints))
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
                _remove_curves(top, created, made_animated)
        res.bytes = os.path.getsize(job.path)
        res.ok = True
    except BridgeError as e:
        res.error = str(e)
    except Exception:
        res.error = traceback.format_exc()
    res.seconds = time.time() - t_start
    return res
