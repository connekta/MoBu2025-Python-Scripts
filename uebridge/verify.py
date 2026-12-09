"""The "Verify" option: every joint's global matrix per frame in the written file against a live sample taken before export."""
import math

from uebridge import scene as sc
from uebridge.fbxfile import read_fbx


def sample_before(joints, start: int, stop: int) -> dict:
    """Live global matrices of `joints` on the CURRENT take, frames start..stop."""
    return sc.sample_globals(joints, list(range(int(start), int(stop) + 1)))


def _rot3(m):
    """Upper 3x3 with each row normalised (removes scale) + the row lengths."""
    rows, scales = [], []
    for r in range(3):
        v = m[r * 4:r * 4 + 3]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        rows.append([x / n for x in v])
        scales.append(n)
    return rows, scales


def _no_transform(m) -> bool:
    """NaN / inf, or an axis of zero length (a zero scale on the joint or above it)."""
    if not all(math.isfinite(v) for v in m):
        return True
    return any(sum(x * x for x in m[r * 4:r * 4 + 3]) < 1e-12 for r in range(3))


def compare_file(path: str, sampled: dict, start: int, tol_cm: float = 0.01, tol_rot: float = 1e-3):
    """(ok, message). Same comparison as test T3: translation in cm, normalised rotation rows and scales."""
    n = len(next(iter(sampled.values()))) if sampled else 0
    frames = list(range(int(start), int(start) + n))
    d = read_fbx(path)
    if d["frames"] != frames:
        return False, "file frames %s..%s, expected %d..%d" % (
            (d["frames"][:1] or ["-"])[0], (d["frames"][-1:] or ["-"])[0], frames[0], frames[-1])
    missing = [j for j in sampled if j not in d["globals"]]
    if missing:
        return False, "%d joints missing in the file: %s" % (len(missing), ", ".join(missing[:8]))
    # CRITICAL: NaN never compares greater than a tolerance, so non-finite values must be failed explicitly.
    bad = [n for n in sampled if any(not math.isfinite(v) for m in d["globals"][n] for v in m)]
    if bad:
        return False, "NaN / inf in the file on %d joints: %s%s" % (len(bad), ", ".join(bad[:8]), ", ..." if len(bad) > 8 else "")
    # A joint scaled to zero in the scene (a hidden big hand) and the joints below it have no transform to compare with;
    # the export writes them with the scale raised (export.MIN_SCALE).
    skipped = set(n for n, per_frame in sampled.items() if any(_no_transform(m) for m in per_frame))
    if sampled and len(skipped) == len(sampled):
        return False, "no joint has a valid transform in the scene"
    worst_t = (0.0, None, None)
    worst_r = (0.0, None, None)
    for name, per_frame in sampled.items():
        if name in skipped:
            continue
        filed = d["globals"][name]
        for i, f in enumerate(frames):
            a, b = per_frame[i], filed[i]
            et = max(abs(a[12 + k] - b[12 + k]) for k in range(3))
            ra, sa = _rot3(a)
            rb, sb = _rot3(b)
            er = max(max(abs(ra[r][c] - rb[r][c]) for r in range(3) for c in range(3)),
                     max(abs(sa[k] - sb[k]) for k in range(3)))
            if et > worst_t[0]:
                worst_t = (et, name, f)
            if er > worst_r[0]:
                worst_r = (er, name, f)
    ok = worst_t[0] <= tol_cm and worst_r[0] <= tol_rot
    msg = "%s: worst translation %.4f cm (%s @ %s), worst rotation/scale %.2e (%s @ %s), %d joints x %d frames" % (
        "verified" if ok else "file differs from the scene", worst_t[0], worst_t[1], worst_t[2],
        worst_r[0], worst_r[1], worst_r[2], len(sampled) - len(skipped), len(frames))
    if skipped:
        msg += "; %d joints scaled to zero in the scene not compared" % len(skipped)
    return ok, msg
