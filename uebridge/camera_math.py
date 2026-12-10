"""First-person camera maths (pure Python, no pyfbsdk): camera control relative to the character <-> the game's curves.

Conventions used in this module:
- A "matrix" is a nested list in COLUMN-vector form: M[row][col], v_world = M . v_local. The columns of the 3x3 part are the
  local axes expressed in the parent/world frame, the 4th column is the translation.
- An "fb list" is the 16 floats of a MotionBuilder FBMatrix as `scene.matrix_to_list` returns them.
  CRITICAL: run-measured (tests/test_camera.py new:FBMatrixLayout): fb[4*c + r] == M[r][c], i.e. fb[0:3] is the local X axis
  in world, fb[4:7] Y, fb[8:11] Z, fb[12:15] the translation.
- MotionBuilder is right-handed Y-up; the character faces +Z, its left is +X. The game (Unreal) is left-handed:
  X forward, Y right, Z up, so (x, y, z)_game = (z, -x, y)_mobu.
- Unreal FRotator / matrix formulas are copied from the engine source (cited below); they were READ, not run in Unreal.
"""
import math
from typing import Dict, List, Optional, Sequence

CHANNELS = ("x", "y", "z", "pitch", "yaw", "roll")

# MARK: Small linear algebra

Mat = List[List[float]]


def identity(n: int = 4) -> Mat:
    return [[1.0 if r == c else 0.0 for c in range(n)] for r in range(n)]


def mat_mul(a: Mat, b: Mat) -> Mat:
    n, m, k = len(a), len(b[0]), len(b)
    return [[sum(a[r][i] * b[i][c] for i in range(k)) for c in range(m)] for r in range(n)]


def transpose(a: Mat) -> Mat:
    return [list(row) for row in zip(*a)]


def mat_vec(a: Mat, v: Sequence[float]) -> List[float]:
    return [sum(a[r][i] * v[i] for i in range(len(v))) for r in range(len(a))]


def _orthonormalize(r: Mat) -> Mat:
    """Gram-Schmidt on the columns (X, then Y, Z = X x Y); removes scale and float drift."""
    x = [r[0][0], r[1][0], r[2][0]]
    y = [r[0][1], r[1][1], r[2][1]]
    nx = math.sqrt(sum(v * v for v in x)) or 1.0
    x = [v / nx for v in x]
    d = sum(a * b for a, b in zip(x, y))
    y = [b - d * a for a, b in zip(x, y)]
    ny = math.sqrt(sum(v * v for v in y)) or 1.0
    y = [v / ny for v in y]
    z = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
    return [[x[i], y[i], z[i]] for i in range(3)]


def make_transform(rot3: Mat, t: Sequence[float]) -> Mat:
    return [[rot3[0][0], rot3[0][1], rot3[0][2], t[0]],
            [rot3[1][0], rot3[1][1], rot3[1][2], t[1]],
            [rot3[2][0], rot3[2][1], rot3[2][2], t[2]],
            [0.0, 0.0, 0.0, 1.0]]


def rot3_of(m: Mat) -> Mat:
    return [row[:3] for row in m[:3]]


def trans_of(m: Mat) -> List[float]:
    return [m[0][3], m[1][3], m[2][3]]


def rigid_inverse(m: Mat) -> Mat:
    rt = transpose(rot3_of(m))
    t = mat_vec(rt, trans_of(m))
    return make_transform(rt, [-v for v in t])


def from_fb(fb: Sequence[float], orthonormal: bool = True) -> Mat:
    """16 FBMatrix floats -> 4x4 column-vector matrix (rotation orthonormalised unless asked not to)."""
    m = [[float(fb[4 * c + r]) for c in range(4)] for r in range(4)]
    if orthonormal:
        m = make_transform(_orthonormalize(rot3_of(m)), trans_of(m))
    return m


def to_fb(m: Mat) -> List[float]:
    return [float(m[r][c]) for c in range(4) for r in range(4)]


def as_rot3(x) -> Mat:
    """A rotation given as 16 fb floats, a 4x4 or a 3x3 nested list -> orthonormal 3x3."""
    if x is None:
        return identity(3)
    if len(x) == 16 and not isinstance(x[0], (list, tuple)):
        return rot3_of(from_fb(x))
    return _orthonormalize([list(row[:3]) for row in x[:3]])


# MARK: MotionBuilder euler (rotation order XYZ)

def _rx(a: float) -> Mat:
    c, s = math.cos(a), math.sin(a)
    return [[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]]


def _ry(a: float) -> Mat:
    c, s = math.cos(a), math.sin(a)
    return [[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]]


def _rz(a: float) -> Mat:
    c, s = math.cos(a), math.sin(a)
    return [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]]


def euler_xyz_to_matrix(rx: float, ry: float, rz: float) -> Mat:
    """MotionBuilder rotation (degrees) with order kFBEulerXYZ: X applied first, so R = Rz . Ry . Rx (run-checked against
    FBModel.GetMatrix in tests/test_camera.py new:FBMatrixLayout)."""
    return mat_mul(_rz(math.radians(rz)), mat_mul(_ry(math.radians(ry)), _rx(math.radians(rx))))


def matrix_to_euler_xyz(r: Mat, prev: Optional[Sequence[float]] = None) -> List[float]:
    """Inverse of euler_xyz_to_matrix (degrees). With `prev`, picks the equivalent solution closest to it (no flips)."""
    sy = max(-1.0, min(1.0, -r[2][0]))
    ry = math.asin(sy)
    if abs(sy) < 1.0 - 1e-12:
        rx = math.atan2(r[2][1], r[2][2])
        rz = math.atan2(r[1][0], r[0][0])
    else:  # gimbal: put everything into X
        rz = 0.0
        rx = math.atan2(-r[1][2], r[1][1])  # R = Ry(+-90) . Rx: row 1 is (0, cos rx, -sin rx)
    a = [math.degrees(rx), math.degrees(ry), math.degrees(rz)]
    if prev is None:
        return a
    b = [a[0] + 180.0, 180.0 - a[1], a[2] + 180.0]  # the other solution of the same matrix
    best = None
    for cand in (a, b):
        c = [_near(v, p) for v, p in zip(cand, prev)]
        d = sum(abs(v - p) for v, p in zip(c, prev))
        if best is None or d < best[0]:
            best = (d, c)
    return best[1]


def _near(v: float, ref: float) -> float:
    return v + 360.0 * round((ref - v) / 360.0)


def unwrap_degrees(values: Sequence[float]) -> List[float]:
    out: List[float] = []
    for v in values:
        out.append(v if not out else _near(v, out[-1]))
    return out


# MARK: Axes MotionBuilder <-> game

# CRITICAL: game = P . mobu. det(P) = -1 (right- to left-handed), so P R P^T is still a proper rotation but its sense flips;
# that flip is what makes "look up" = minus a rotation about MotionBuilder X come out as plus pitch.
P = [[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
PT = transpose(P)


def mobu_to_game(v: Sequence[float]) -> List[float]:
    return mat_vec(P, v)


def game_to_mobu(v: Sequence[float]) -> List[float]:
    return mat_vec(PT, v)


def rest_eye_game(cam_cfg: dict) -> List[float]:
    r = cam_cfg["rest_cm"]
    return [float(r["forward"]), float(r["right"]), float(r["up"])]


def rest_eye_mobu(cam_cfg: dict) -> List[float]:
    return game_to_mobu(rest_eye_game(cam_cfg))


# MARK: Unreal FRotator (engine source, read not run)

def rotator_to_matrix(pitch: float, yaw: float, roll: float) -> Mat:
    """Unreal's FRotationMatrix(FRotator) 3x3, Unreal layout: ROW i is the rotated axis i (X fwd, Y right, Z up).
    Copied from C:/UE5-AS/Engine/Source/Runtime/Core/Public/Math/RotationTranslationMatrix.h lines 64-85."""
    sp, cp = math.sin(math.radians(pitch)), math.cos(math.radians(pitch))
    sy, cy = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    sr, cr = math.sin(math.radians(roll)), math.cos(math.radians(roll))
    return [[cp * cy, cp * sy, sp],
            [sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp],
            [-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp]]


def matrix_to_rotator(m: Mat) -> List[float]:
    """(pitch, yaw, roll) degrees from an Unreal-layout 3x3 (rows = axes). TMatrix::Rotator(),
    C:/UE5-AS/Engine/Source/Runtime/Core/Private/Math/UnrealMath.cpp lines 596-616. Pitch is in [-90, 90]."""
    x, y, z = m[0], m[1], m[2]
    pitch = math.degrees(math.atan2(x[2], math.sqrt(x[0] * x[0] + x[1] * x[1])))
    yaw = math.degrees(math.atan2(x[1], x[0]))
    sya = rotator_to_matrix(pitch, yaw, 0.0)[1]
    roll = math.degrees(math.atan2(sum(a * b for a, b in zip(z, sya)), sum(a * b for a, b in zip(y, sya))))
    return [pitch, yaw, roll]


def mobu_rot_to_rotator(r_mobu: Mat) -> List[float]:
    """A rotation relative to the character frame (MotionBuilder axes, column form) -> Unreal (pitch, yaw, roll)."""
    rg = mat_mul(P, mat_mul(r_mobu, PT))  # column form in game axes
    return matrix_to_rotator(transpose(rg))  # Unreal rows = our columns


def rotator_to_mobu_rot(pitch: float, yaw: float, roll: float) -> Mat:
    rg = transpose(rotator_to_matrix(pitch, yaw, roll))
    return mat_mul(PT, mat_mul(rg, P))


# MARK: Character frame and curves

def character_frame(root_global: Mat, root_rest_rot: Mat) -> Mat:
    """F = RootGlobal . inverse(RootRest): the root's frame with its rest tilt removed (identity in the stance pose)."""
    return mat_mul(root_global, make_transform(transpose(root_rest_rot), [0.0, 0.0, 0.0]))


def relative_to_character(root_fb: Sequence[float], cam_fb: Sequence[float], rest3: Mat) -> Mat:
    """C = inverse(F) . CameraGlobal."""
    f = character_frame(from_fb(root_fb), rest3)
    return mat_mul(rigid_inverse(f), from_fb(cam_fb))


def curve_names(family: str) -> List[str]:
    return ["%s_%s" % (family, ch) for ch in CHANNELS]


def to_curves(root_globals: Sequence[Sequence[float]], cam_globals: Sequence[Sequence[float]], root_rest_rot,
              cam_cfg: dict, family: str) -> Dict[str, List[float]]:
    """Per frame fb lists of the root joint and of camera_CTRL -> {"<family>_x".."<family>_roll": [one float per frame]}.
    Translation: cm offset from cam_cfg rest_cm in the game's axes. Rotation: Unreal FRotator; yaw and roll unwrapped."""
    if len(root_globals) != len(cam_globals):
        raise ValueError("root has %d frames, camera %d" % (len(root_globals), len(cam_globals)))
    rest3 = as_rot3(root_rest_rot)
    eye = rest_eye_game(cam_cfg)
    cols: List[List[float]] = [[] for _ in CHANNELS]
    for rg, cg in zip(root_globals, cam_globals):
        c = relative_to_character(rg, cg, rest3)
        pos = mobu_to_game(trans_of(c))
        rot = mobu_rot_to_rotator(rot3_of(c))
        for i, v in enumerate([pos[0] - eye[0], pos[1] - eye[1], pos[2] - eye[2]] + rot):
            cols[i].append(v)
    cols[4] = unwrap_degrees(cols[4])
    cols[5] = unwrap_degrees(cols[5])
    return {name: col for name, col in zip(curve_names(family), cols)}


# MARK: Follow the head

def _rot_to_quat(r: Mat) -> List[float]:
    """(w, x, y, z) of a proper 3x3 rotation (Shepperd's method), w >= 0 so the angle is the short way round."""
    tr = r[0][0] + r[1][1] + r[2][2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = [0.25 * s, (r[2][1] - r[1][2]) / s, (r[0][2] - r[2][0]) / s, (r[1][0] - r[0][1]) / s]
    elif r[0][0] > r[1][1] and r[0][0] > r[2][2]:
        s = math.sqrt(1.0 + r[0][0] - r[1][1] - r[2][2]) * 2.0
        q = [(r[2][1] - r[1][2]) / s, 0.25 * s, (r[0][1] + r[1][0]) / s, (r[0][2] + r[2][0]) / s]
    elif r[1][1] > r[2][2]:
        s = math.sqrt(1.0 + r[1][1] - r[0][0] - r[2][2]) * 2.0
        q = [(r[0][2] - r[2][0]) / s, (r[0][1] + r[1][0]) / s, 0.25 * s, (r[1][2] + r[2][1]) / s]
    else:
        s = math.sqrt(1.0 + r[2][2] - r[0][0] - r[1][1]) * 2.0
        q = [(r[1][0] - r[0][1]) / s, (r[0][2] + r[2][0]) / s, (r[1][2] + r[2][1]) / s, 0.25 * s]
    return q if q[0] >= 0.0 else [-v for v in q]


def _quat_to_rot(q: Sequence[float]) -> Mat:
    w, x, y, z = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]]


def scale_rotation(r: Mat, amount: float) -> Mat:
    """Same axis, angle * amount (identity when the angle is ~0)."""
    w, x, y, z = _rot_to_quat(r)
    n = math.sqrt(x * x + y * y + z * z)
    if n < 1e-12:
        return identity(3)
    half = math.atan2(n, w) * float(amount)
    s = math.sin(half) / n
    return _quat_to_rot([math.cos(half), x * s, y * s, z * s])


def smooth(values: Sequence[float], width: int) -> List[float]:
    """Centred moving average over `width` frames; the radius shrinks at the ends, so the first and last value stay."""
    r = int(width or 0) // 2
    n = len(values)
    if r <= 0:
        return [float(v) for v in values]
    out = []
    for i in range(n):
        k = min(r, i, n - 1 - i)
        out.append(sum(values[i - k:i + k + 1]) / float(2 * k + 1))
    return out


def follow_curves(root_globals: Sequence[Sequence[float]], eye_globals: Sequence[Sequence[Sequence[float]]],
                  head_globals: Sequence[Sequence[float]], root_rest_rot, family: str, amount: float = 1.0,
                  rotation_amount: float = 1.0, smooth_frames: int = 0, position_axes: Optional[Sequence[str]] = None,
                  roll: bool = True) -> Dict[str, List[float]]:
    """The head's motion since the first frame as camera curves. Per frame fb lists of the root, of each position joint
    (eye_globals[joint][frame]; their translations are averaged) and of the rotation joint. Position = amount x the eye
    midpoint's move in the character frame (game axes); rotation = the head's turn in the character frame since the first
    frame, its angle x rotation_amount. With 1 / 1 / 0 this equals to_curves of a control on the eye midpoint turning with
    the head, minus its first-frame position. position_axes (subset of "x", "y", "z", game axes; None = all) and roll=False
    write 0 into the channels they leave out, on every frame, after scaling and smoothing."""
    n = len(root_globals)
    if len(head_globals) != n or any(len(e) != n for e in eye_globals) or not eye_globals:
        raise ValueError("follow_curves: frame counts differ (root %d, head %d, eyes %s)"
                         % (n, len(head_globals), [len(e) for e in eye_globals]))
    rest3 = as_rot3(root_rest_rot)
    cols: List[List[float]] = [[] for _ in CHANNELS]
    p0 = None
    h0t = None
    for i in range(n):
        inv_f = rigid_inverse(character_frame(from_fb(root_globals[i]), rest3))
        mid = [sum(float(e[i][12 + k]) for e in eye_globals) / len(eye_globals) for k in range(3)]
        p = mobu_to_game(mat_vec(inv_f, mid + [1.0])[:3])
        h = rot3_of(mat_mul(inv_f, from_fb(head_globals[i])))
        if p0 is None:
            p0, h0t = p, transpose(h)
        d = scale_rotation(mat_mul(h, h0t), rotation_amount)
        for k, v in enumerate([amount * (p[j] - p0[j]) for j in range(3)] + mobu_rot_to_rotator(d)):
            cols[k].append(v)
    cols[4] = unwrap_degrees(cols[4])
    cols[5] = unwrap_degrees(cols[5])
    cols = [smooth(c, smooth_frames) for c in cols]
    keep = set(CHANNELS[:3] if position_axes is None else [str(a).lower() for a in position_axes])
    bad = keep - set(CHANNELS[:3])
    if bad:
        raise ValueError("follow position_axes: %s are not x / y / z" % sorted(bad))
    for k in range(3):
        if CHANNELS[k] not in keep:
            cols[k] = [0.0] * n
    if not roll:
        # Zeroing roll keeps the look direction exactly: an Unreal rotator's forward vector (row 0 of rotator_to_matrix:
        # cos p cos y, cos p sin y, sin p) does not depend on roll (tests/test_camera.py new:Cam:RollForward).
        cols[5] = [0.0] * n
    return {name: col for name, col in zip(curve_names(family), cols)}


# MARK: Re-base a take to the camera (first-person twin)

def blend_back_weights(n: int, blend_frames: float) -> List[float]:
    """Per frame weight of the camera's travel: 1, then over the last `blend_frames` frames a smoothstep ease to exactly 0
    on the last frame. blend_frames >= n - 1: the ease spans the whole take; <= 0: no blend back (all 1)."""
    if n <= 0:
        return []
    last = n - 1
    if blend_frames <= 0.0 or last == 0:
        return [1.0] * n
    start = max(0.0, last - float(blend_frames))
    span = last - start
    out = []
    for i in range(n):
        if i <= start:
            out.append(1.0)
        else:
            x = min(1.0, (i - start) / span)
            out.append(1.0 - x * x * (3.0 - 2.0 * x))
    out[-1] = 0.0
    return out


DEFAULT_BLEND_BACK_FRAMES = 8  # camera.follow.blend_back_frames when missing
ROTATION_CHANNELS = CHANNELS[3:]


def blend_back_curves(curves: Dict[str, Sequence[float]], family: str, blend_frames: float,
                      channels: Sequence[str] = CHANNELS) -> Dict[str, List[float]]:
    """A copy of `curves` whose "<family>_<channel>" curves (channels: names from CHANNELS) are multiplied by
    blend_back_weights: unchanged before the last `blend_frames` frames, exactly 0 on the last frame. Rotation channels are
    rotator angles, so the camera turns back to its zero pose over the same frames as the position. 0 = unchanged."""
    out = {k: [float(v) for v in vals] for k, vals in curves.items()}
    for ch in channels:
        key = "%s_%s" % (family, ch)
        if key in out and out[key]:
            w = blend_back_weights(len(out[key]), blend_frames)
            out[key] = [v * wi for v, wi in zip(out[key], w)]
    return out


def rebase_globals(joint_globals: Dict[str, Sequence[Sequence[float]]], root: str, pin: str,
                   root_zero_fb: Sequence[float], root_rest_rot, pin_rest_game: Sequence[float], amount: float = 0.0,
                   smooth_frames: int = 0, position_axes: Optional[Sequence[str]] = None,
                   blend_frames: float = 0.0) -> tuple:
    """A take's joint globals (fb lists per frame) re-based to a static first-person camera. Returns
    (new globals {name: [fb per frame]}, travel [[x, y, z] per frame, game axes, cm]).

    The character frame is the root on its zero pose (root_zero_fb, the same every frame; no root motion). d(t) = the pin's
    position in that frame; travel a(t) = amount x smooth(d(t) - d(first)) x w(t) on position_axes only (None = all), with
    a(first) = 0 exactly and w = blend_back_weights(n, blend_frames) (eases the travel back to exactly 0 on the last frame;
    blend_frames 0 = no blend back, the camera may end off zero). Every joint but the root moves by the same world vector
    P_rest + a(t) - pin(t): rotations and offsets to the pin are kept, so the pin sits at P_rest + a(t)."""
    names = list(joint_globals)
    if root not in joint_globals or pin not in joint_globals:
        raise ValueError("rebase: no globals for %s" % ", ".join(n for n in (root, pin) if n not in joint_globals))
    n = len(joint_globals[pin])
    bad = [k for k in names if len(joint_globals[k]) != n]
    if bad:
        raise ValueError("rebase: frame counts differ (%s)" % ", ".join(bad[:6]))
    keep = set(CHANNELS[:3] if position_axes is None else [str(a).lower() for a in position_axes])
    if keep - set(CHANNELS[:3]):
        raise ValueError("position_axes: %s are not x / y / z" % sorted(keep - set(CHANNELS[:3])))
    f0 = character_frame(from_fb(root_zero_fb), as_rot3(root_rest_rot))
    inv0 = rigid_inverse(f0)
    rest_m = game_to_mobu([float(v) for v in pin_rest_game])
    d = [mobu_to_game(mat_vec(inv0, [float(g[12]), float(g[13]), float(g[14]), 1.0])[:3]) for g in joint_globals[pin]]
    w = blend_back_weights(n, blend_frames)
    cols = []
    for k in range(3):
        if CHANNELS[k] in keep and n:
            sm = smooth([row[k] - d[0][k] for row in d], smooth_frames)
            col = [float(amount) * (v - sm[0]) * wi for v, wi in zip(sm, w)]
            col[0] = 0.0
            cols.append(col)
        else:
            cols.append([0.0] * n)
    travel = [[cols[0][i], cols[1][i], cols[2][i]] for i in range(n)]
    shift = []
    for i in range(n):
        want = mat_vec(f0, [a + b for a, b in zip(rest_m, game_to_mobu(travel[i]))] + [1.0])[:3]
        pin_t = joint_globals[pin][i]
        shift.append([want[k] - float(pin_t[12 + k]) for k in range(3)])
    out: Dict[str, List[List[float]]] = {}
    for name in names:
        if name == root:
            out[name] = [[float(x) for x in root_zero_fb] for _ in range(n)]
            continue
        col = []
        for i, g in enumerate(joint_globals[name]):
            m = [float(x) for x in g]
            for k in range(3):
                m[12 + k] += shift[i][k]
            col.append(m)
        out[name] = col
    return out, travel


def from_curves(curves: Dict[str, Sequence[float]], family: str, cam_cfg: dict) -> List[dict]:
    """Inverse of to_curves: per frame {"t": xyz, "R": 3x3, "euler_xyz": rx ry rz, "matrix": 4x4} of the control relative
    to the character frame, in MotionBuilder axes (t includes the rest eye position). Missing channels count as 0."""
    names = curve_names(family)
    n = max((len(curves[k]) for k in names if k in curves), default=0)
    get = [curves.get(k) or [0.0] * n for k in names]
    eye = rest_eye_game(cam_cfg)
    out: List[dict] = []
    prev = None
    for i in range(n):
        x, y, z, pitch, yaw, roll = (float(col[i]) for col in get)
        t = game_to_mobu([x + eye[0], y + eye[1], z + eye[2]])
        r = rotator_to_mobu_rot(pitch, yaw, roll)
        e = matrix_to_euler_xyz(r, prev)
        prev = e
        out.append({"t": t, "R": r, "euler_xyz": e, "matrix": make_transform(r, t)})
    return out
