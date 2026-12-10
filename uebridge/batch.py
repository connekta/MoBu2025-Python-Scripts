"""Batch layer (no Qt): plan the jobs of a scene's takes, export them, write sidecars, queue them for Unreal, keep history."""
import os
import stat
import traceback
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from uebridge import BridgeError
from uebridge.mobu import boot
from uebridge import project as pj
from uebridge import scene as sc
from uebridge import scenefile as sf
from uebridge.export import ExportJob, ExportResult, export_take, scene_fps
from uebridge.takes import TakeInfo, parse_takes

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

FPS_TOLERANCE = 1e-3


@dataclass
class BridgeJob:
    take: TakeInfo
    asset: Optional[str] = None
    fbx: Optional[str] = None
    sidecar: Optional[str] = None
    kind: str = "3P"
    pair_asset: Optional[str] = None
    family: Optional[str] = None
    start: int = 0
    stop: int = 0
    problems: List[str] = field(default_factory=list)
    verify_message: Optional[str] = None
    face_curves: List[str] = field(default_factory=list)  # face curve names written into the file (empty = no face animation)


# MARK: Plan

def current_scene_path() -> str:
    path = FBApplication().FBXFileName
    if not path:
        raise BridgeError("The scene was never saved; save it inside the project first")
    return path


def _read_only(path: str) -> bool:
    return os.path.exists(path) and not (os.stat(path).st_mode & stat.S_IWRITE)


def plan(scene_path: Optional[str] = None, only: Optional[List[str]] = None):
    """(cfg, data, jobs). Per-take problems land in job.problems; only scene-wide problems raise BridgeError."""
    scene_path = scene_path or current_scene_path()
    cfg = pj.config_for_scene(scene_path)
    data = sf.load(scene_path)
    names = [t.Name for t in FBSystem().Scene.Takes if not t.Name.startswith(sc.TEMP_TAKE_PREFIX)]
    infos = parse_takes(names, cfg["pair_suffix"])
    by_name = {t.name: t for t in infos}
    if only is not None:
        missing = [n for n in only if n not in by_name]
        if missing:
            raise BridgeError("No take named %s in the scene" % ", ".join(repr(n) for n in missing))
        wanted = set(only)
    else:
        # CRITICAL: a take the scene data has never seen counts as checked (a fresh scene exports everything).
        wanted = set(n for n in names if (data["takes"].get(n) or {}).get("checked", True))
    fps = scene_fps()
    fps_problem = None
    if abs(fps - float(cfg["fps"])) > FPS_TOLERANCE:
        fps_problem = "scene frame rate %g fps differs from the project's %g fps" % (fps, float(cfg["fps"]))

    jobs = []
    for ti in infos:
        if ti.is_header or ti.skip or ti.name not in wanted:
            continue
        job = BridgeJob(take=ti, kind=ti.kind)
        job.start, job.stop = sc.take_span(sc.find_take(ti.name))
        job.family = sf.family_for(data, ti, cfg, infos)
        if fps_problem:
            job.problems.append(fps_problem)
        try:
            job.asset = sf.resolve_asset(cfg, data, ti, infos)
            job.fbx = pj.asset_to_fbx(cfg, job.asset)
            job.sidecar = pj.sidecar_path(job.fbx)
        except BridgeError as e:
            job.problems.append(str(e))
        if ti.kind == "1P":
            # Owner 2026-12-10: a first-person take may stand alone or have another range than its third-person take.
            # pair_asset is only a pointer for the game (null = no third-person clip); it never blocks the export.
            pair = by_name.get(ti.pair_name)
            if pair is not None and not pair.is_header and not pair.skip:
                try:
                    job.pair_asset = sf.resolve_asset(cfg, data, pair, infos)
                except BridgeError:
                    job.pair_asset = None
        if job.fbx and _read_only(job.fbx):
            job.problems.append("target file is read-only (checked out elsewhere?): %s" % job.fbx)
        jobs.append(job)

    seen = {}
    for job in jobs:
        if not job.asset:
            continue
        key = job.asset.lower()
        if key in seen:
            other = seen[key]
            msg = "takes %r and %r both export to %s" % (other.take.name, job.take.name, job.asset)
            for j in (other, job):
                if msg not in j.problems:
                    j.problems.append(msg)
        else:
            seen[key] = job
    return cfg, data, jobs


# MARK: Run

def _default_curve_provider(cfg: dict) -> Optional[Callable]:
    try:
        from uebridge import camera  # written separately; absent = no camera support
    except ImportError:
        return None
    cam_cfg = cfg.get("camera") or {}

    def provider(job, joints):
        return camera.curves_for_export(job.take.name, joints, job.start, job.stop, job.family, cam_cfg)
    return provider


def _face_curves(cfg: dict, job: BridgeJob, notes: list) -> dict:
    """The take's face curves ({} without a face block, a face board or face animation); samples the job's take, so call
    it before the export of that take starts. The caller's SceneGuard restores the current take. notes gets the
    "posed but not keyed" line (face.curves_for_export), also when no curve is returned."""
    if not isinstance(cfg.get("face"), dict):
        return {}
    try:
        from uebridge import face
    except ImportError:
        return {}
    if face.find_face_rig() is None:
        return {}
    FBSystem().CurrentTake = sc.find_take(job.take.name)
    return face.curves_for_export(cfg, job.start, job.stop, notes=notes)


def _history_entry(job: BridgeJob, res: ExportResult) -> dict:
    entry = {"utc": pj.utc_now(), "ok": bool(res.ok), "fbx": job.fbx, "frames": res.frame_count or (job.stop - job.start + 1),
             "seconds": round(res.seconds, 3), "error": None if res.ok else (res.error or "failed")}
    if res.warnings:
        entry["warnings"] = list(res.warnings)
    return entry


def _reject(path: str) -> str:
    rejected = path + ".rejected"
    if os.path.exists(rejected):
        os.remove(rejected)
    os.replace(path, rejected)
    return rejected


def _run_one(cfg, job: BridgeJob, joints, scene_path, verify, queue, curve_provider) -> ExportResult:
    curves = None
    if job.kind == "1P" and curve_provider is not None:
        try:
            curves = curve_provider(job, joints)
        except BridgeError as e:
            return ExportResult(ok=False, path=job.fbx, error="camera curves: %s" % e)
        except Exception:
            return ExportResult(ok=False, path=job.fbx, error="camera curves: " + traceback.format_exc())
    warnings = []  # face notes + name clashes; added to the result's warnings ("WARNING: ..." on the result line)
    try:
        face_curves = _face_curves(cfg, job, warnings)
    except BridgeError as e:
        return ExportResult(ok=False, path=job.fbx, error="face curves: %s" % e)
    except Exception:
        return ExportResult(ok=False, path=job.fbx, error="face curves: " + traceback.format_exc())
    if face_curves:
        curves = dict(curves or {})
        for name, values in face_curves.items():
            if name in curves:
                warnings.append("face curve %s has the name of a camera curve; the face curve was skipped" % name)
                continue
            curves[name] = values
            job.face_curves.append(name)
    sampled = None
    if verify:
        FBSystem().CurrentTake = sc.find_take(job.take.name)
        from uebridge import verify as vf
        sampled = vf.sample_before(joints, job.start, job.stop)
    res = export_take(ExportJob(take_name=job.take.name, path=os.path.normpath(job.fbx), joints=joints, curves=curves))
    res.warnings.extend(warnings)
    if not res.ok:
        return res
    if verify:
        from uebridge import verify as vf
        try:
            ok, msg = vf.compare_file(job.fbx, sampled, job.start)
        except Exception as e:
            ok, msg = False, "verify could not read the file: %s" % e
        job.verify_message = msg
        if not ok:
            res.ok = False
            res.error = "%s; kept as %s" % (msg, pj.norm(_reject(job.fbx)))
            return res
    side = pj.build_sidecar(cfg, job.fbx, scene_path, job.take.name, job.asset, job.kind, job.pair_asset,
                            res.start, res.stop, res.fps, [j.LongName for j in joints],
                            camera_family=job.family, curves=list(curves or {}))
    job.sidecar = pj.write_sidecar(job.fbx, side)
    if queue:
        pj.queue_import(cfg, job.asset, job.fbx, job.sidecar)
    return res


def run(cfg: dict, data: dict, jobs: List[BridgeJob], scene_path: Optional[str] = None, progress=None, verify: bool = False,
        queue: bool = True, curve_provider=None) -> list:
    """[(job, ExportResult)] in job order. Never raises for a per-job failure; saves the scene data at the end."""
    scene_path = scene_path or current_scene_path()
    if curve_provider is None:
        curve_provider = _default_curve_provider(cfg)
    results = []
    n = len(jobs)
    try:
        with sc.SceneGuard():
            joints = sc.joints_of()
            for i, job in enumerate(jobs):
                if progress:
                    progress(i, n, job, None)
                if job.problems:
                    res = ExportResult(ok=False, path=job.fbx or "", error="; ".join(job.problems))
                else:
                    try:
                        res = _run_one(cfg, job, joints, scene_path, verify, queue, curve_provider)
                    except Exception:
                        res = ExportResult(ok=False, path=job.fbx or "", error=traceback.format_exc())
                sf.add_history(data, job.take.name, _history_entry(job, res))
                results.append((job, res))
                if progress:
                    progress(i, n, job, res)
    finally:
        sf.save(scene_path, data)
    return results
