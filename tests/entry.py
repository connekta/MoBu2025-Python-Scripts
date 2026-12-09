"""mobupy entry: builds fixture F1, runs every test on a freshly reopened scene, writes result.json LAST.

Env: UEB_OUT (output folder), UEB_FILTER (substring of test ids), UEB_REAL_SCENES (folder with MC_Test2H.fbx).
"""
import json
import os
import shutil
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (REPO, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from uebridge.mobu import boot  # noqa: E402

boot()
from pyfbsdk import *  # noqa: E402,F401,F403

OUT = os.environ.get("UEB_OUT") or os.path.join(os.environ.get("TEMP", "."), "uebridge_tests", time.strftime("%Y%m%d-%H%M%S"))
FILTER = os.environ.get("UEB_FILTER", "")
REAL = os.environ.get("UEB_REAL_SCENES", "")
# scene keys a test may ask for: "F1" (script-built fixture), "real" / "rig" (COPIES of the owner's files), "new" (empty scene)
REAL_FILES = {"real": "MC_Test2H.fbx", "rig": "MC_MoBu.fbx"}


def main() -> dict:
    os.makedirs(OUT, exist_ok=True)
    result = {"out": OUT, "tests": [], "setup": {}}
    FBSystem().SuspendMessageBoxes = True
    app = FBApplication()

    import glob
    import importlib
    from fixture import build_fixture  # noqa: E402
    import test_export as te  # noqa: E402  (Ctx and KnownIssue live there)

    # Every tests/test_*.py with an all_tests() -> [(test_id, scene_key, callable(ctx))] is picked up.
    tests = []
    for path in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_*.py"))):
        mod = importlib.import_module(os.path.splitext(os.path.basename(path))[0])
        if hasattr(mod, "all_tests"):
            tests.extend(t for t in mod.all_tests() if FILTER.lower() in t[0].lower())
    scenes = {}
    if any(t[1] == "F1" for t in tests):
        f1 = os.path.join(OUT, "fixture_F1.fbx")
        t0 = time.time()
        try:
            result["setup"]["F1"] = build_fixture(f1)
            result["setup"]["F1"]["seconds"] = round(time.time() - t0, 3)
            scenes["F1"] = f1
        except Exception:
            result["setup"]["F1_error"] = traceback.format_exc()
    for key, fname in REAL_FILES.items():
        if not any(t[1] == key for t in tests):
            continue
        src = os.path.join(REAL, fname) if REAL else ""
        if src and os.path.isfile(src):
            # CRITICAL: tests only ever open a COPY in the run folder, so no save can touch the source.
            dst_dir = os.path.join(OUT, key)
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, fname)
            shutil.copy2(src, dst)
            fbm = os.path.splitext(src)[0] + ".fbm"
            if os.path.isdir(fbm):
                shutil.copytree(fbm, os.path.splitext(dst)[0] + ".fbm", dirs_exist_ok=True)
            scenes[key] = dst
        else:
            result["setup"][key + "_skipped"] = "no %s in %r" % (fname, REAL)
    scenes["new"] = None

    for test_id, scene_key, fn in tests:
        row = {"id": test_id, "status": "SKIP", "message": "", "seconds": 0.0}
        t0 = time.time()
        if scene_key not in scenes:
            row["message"] = result["setup"].get(scene_key + "_skipped") or "fixture not built"
            if scene_key == "F1":
                row["status"] = "FAIL"
        else:
            try:
                if scenes[scene_key] is None:
                    app.FileNew()
                elif not app.FileOpen(scenes[scene_key], False):
                    raise AssertionError("FileOpen failed: %s" % scenes[scene_key])
                info = fn(te.Ctx(scene_key, scenes[scene_key], OUT, test_id.replace(":", "_")))
                row["status"] = "PASS"
                row["message"] = info or ""
            except te.KnownIssue as e:
                row["status"] = "XFAIL"
                row["message"] = "known issue: " + str(e)
            except AssertionError as e:
                row["status"] = "FAIL"
                row["message"] = str(e)
            except Exception:
                row["status"] = "FAIL"
                row["message"] = "EXCEPTION " + traceback.format_exc()
        row["seconds"] = round(time.time() - t0, 3)
        result["tests"].append(row)
        print("%s %s (%.2fs) %s" % (row["status"], test_id, row["seconds"], row["message"][:300]), flush=True)
    return result


if __name__ == "__main__":
    try:
        res = main()
    except Exception:
        res = {"out": OUT, "tests": [], "fatal": traceback.format_exc()}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "result.json"), "w") as f:
        json.dump(res, f, indent=1, default=str)
