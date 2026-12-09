# UE Bridge tests (headless, mobupy.exe)

Run: `powershell -NoProfile -ExecutionPolicy Bypass -File tests\run_tests.ps1 [-Filter T3] [-RealScenes <folder>] [-TimeoutSec 600]`
Output goes to `%TEMP%\uebridge_tests\<timestamp>\` (exports, fixture, result.json, stdout/stderr). Exit code 0 = all passed.
The runner uses a throwaway `MB_CONFIG_DIR` and fails if the owner's `Documents\MB\2025\config` changes. Real-scene rows open a
COPY of `MC_Test2H.fbx` from `-RealScenes` (SKIP when it is missing). `fixture.py` builds F1 (HumanIK + control rig, Parent/Child
marker, null under a hand, takes incl. one at 100-125). Every test reopens its scene fresh.

- T1 only joints: the file has skeleton nodes only, named exactly like the exported joints; no constraint/character/camera/mesh.
- T2 one take: exactly one anim stack, named like the take, same start/stop, 30 fps.
- T3 same motion: every joint's global matrix per frame in the file equals live evaluation before export (0.01 cm, 1e-3).
- T3known (XFAIL): F1 HipTurn, a hips-effector rotation on the script-made character bakes wrong translations (see report).
- T6 / T6c scene untouched: `snapshot()` identical before/after an export (without / with curves).
- T7 range: a take at 100-125 exports 100-125.
- T5c curves: `curves` arrive as animated user properties on the top joint with the right values; the scene keeps none.
- T8a failures: bad folder, unknown take, wrong curve length give ok=False with a message and leave the scene identical.
- T12 timing: seconds per take (must be under 5 s).
