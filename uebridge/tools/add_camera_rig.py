"""Adds (or updates) the first-person camera rig in a scene, headless.

  mobupy.exe add_camera_rig.py --scene <fbx> --project-config <uebridge_project.json> [--out <fbx>] [--dry-run]

Prints ONE JSON object (created / updated, counts before and after, unexpected_changes). Exit code 0 only when
unexpected_changes is empty and the save returned True (or --dry-run). The caller isolates MotionBuilder's config
(MB_CONFIG_DIR); this script does not.
"""
import argparse
import json
import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from uebridge.mobu import boot  # noqa: E402

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

from uebridge import camera  # noqa: E402


def _parse(argv):
    ap = argparse.ArgumentParser(prog="add_camera_rig")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--project-config", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--character", default=None)
    ap.add_argument("--dry-run", action="store_true")
    return ap.parse_args(argv)


def run(argv) -> dict:
    a = _parse(argv)
    res = {"scene": a.scene, "out": None if a.dry_run else (a.out or a.scene), "dry_run": a.dry_run, "ok": False}
    FBSystem().SuspendMessageBoxes = True
    with open(a.project_config, "r", encoding="utf-8") as f:
        cam_cfg = json.load(f)["camera"]
    if not FBApplication().FileOpen(a.scene, False):
        res["error"] = "FileOpen failed: %s" % a.scene
        res["unexpected_changes"] = [res["error"]]
        return res
    before = camera.census(a.character)
    rep = camera.ensure_camera_rig(cam_cfg, a.character)
    after = camera.census(a.character)
    res.update(rep)
    res["before"] = camera.census_counts(before)
    res["after"] = camera.census_counts(after)
    res["unexpected_changes"] = camera.unexpected_changes(before, after, camera.rig_long_names(a.character))
    if a.dry_run:
        res["saved"] = None
    else:
        out = os.path.abspath(a.out or a.scene)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        res["saved"] = bool(FBApplication().FileSave(out))
    res["ok"] = not res["unexpected_changes"] and (a.dry_run or res["saved"] is True)
    return res


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        res = run(argv)
    except SystemExit as e:  # argparse
        return int(e.code or 2)
    except Exception:
        import traceback
        res = {"ok": False, "error": traceback.format_exc(), "unexpected_changes": ["exception"]}
    print(json.dumps(res, default=str))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.exit(code)
