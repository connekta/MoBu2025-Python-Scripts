"""Face maths (pure Python, no pyfbsdk): the face spec from the project files, board controls -> exported curve values,
curve values -> preview shape weights (what the game's face node does), and small helpers for the board builder.

Files (all named by the project config's "face" block, paths relative to the project root):
- controls file: the board layout; each control has a kind (2d / v / h) and per axis "pos" / "neg" side lists of
  [curve, gain]. A control moved fully to one side gives 1.0 on that side.
- parts file: the game's curve list (curves, shader_curves, signed_curves, aliases, in_betweens; only these keys are read).
"""
import os
from typing import Dict, List, Optional, Sequence, Tuple

from uebridge import BridgeError
from uebridge.project import read_json

KINDS = {"2d": ("x", "y"), "v": ("y",), "h": ("x",)}
SIDES = ("pos", "neg")


# MARK: Spec

def _abs(cfg: dict, rel: str) -> str:
    if os.path.isabs(rel):
        return rel
    root = cfg.get("root")
    if not root:
        raise BridgeError("The project config has no root folder (load it with project.load_config)")
    return os.path.join(root, rel)


def _rig_entries(entries, rig: str) -> list:
    return [e for e in (entries or []) if rig in (e.get("rigs") or [])]


def _check_side(ctrl_name: str, axis: str, side: str, items, known) -> List[Tuple[str, float]]:
    if not isinstance(items, list):
        raise BridgeError("Face control '%s': %s.%s is not a list of [curve, number]" % (ctrl_name, axis, side))
    out = []
    for it in items:
        if not (isinstance(it, (list, tuple)) and len(it) == 2 and isinstance(it[0], str)
                and isinstance(it[1], (int, float)) and not isinstance(it[1], bool)):
            raise BridgeError("Face control '%s': %s.%s must be [[curve, number], ...], got %r" % (ctrl_name, axis, side, it))
        if it[0] not in known:
            raise BridgeError("Face control '%s' names curve '%s', which is not a curve, shader curve or alias of this rig"
                              % (ctrl_name, it[0]))
        out.append((it[0], float(it[1])))
    return out


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _check_extra_curves(raw, known) -> List[dict]:
    """The controls file's extra_curves: curves that drive no shape (e.g. a gaze blend), each a fine property of its own."""
    if not isinstance(raw, list):
        raise BridgeError("The face controls file's 'extra_curves' must be a list, got %r" % (raw,))
    out, seen = [], set()
    for e in raw:
        name = e.get("name") if isinstance(e, dict) else None
        if not isinstance(name, str) or not name:
            raise BridgeError("An extra face curve has no name: %r" % (e,))
        if name in known or name in seen:
            raise BridgeError("Extra face curve '%s' is already a curve of this rig or listed twice" % name)
        seen.add(name)
        rng = e.get("range")
        if not (isinstance(rng, (list, tuple)) and len(rng) == 2 and all(_number(v) for v in rng) and rng[0] < rng[1]):
            raise BridgeError("Extra face curve '%s': range must be [low, high] numbers, got %r" % (name, rng))
        auto = e.get("auto_one_when", [])
        if not (isinstance(auto, list) and all(isinstance(a, str) for a in auto)):
            raise BridgeError("Extra face curve '%s': auto_one_when must be a list of curve names, got %r" % (name, auto))
        for a in auto:
            if a not in known:
                raise BridgeError("Extra face curve '%s': auto_one_when names curve '%s', which is not a curve, shader curve "
                                  "or alias of this rig" % (name, a))
        out.append({"name": name, "range": (float(rng[0]), float(rng[1])), "auto_one_when": list(auto)})
    return out


def load_spec(cfg: dict) -> dict:
    """The face spec: {"rig", "board", "controls", "ranges" {curve: (lo, hi)}, "aliases" {alias: [targets]},
    "in_betweens" [{"curve", "stages" [(morph, position)]}], "fine" [curve], "shader_curves" [curve],
    "extra_curves" [{"name", "range" (lo, hi), "auto_one_when" [curve]}]}.
    Every control's sides come back normalised as {"x": {"pos": [(curve, gain)], "neg": [...]}, ...} under "axes"."""
    face = cfg.get("face")
    if not isinstance(face, dict):
        raise BridgeError("The project config has no face block")
    for key in ("controls", "parts_json", "rig"):
        if not face.get(key):
            raise BridgeError("The project config's face block has no '%s'" % key)
    rig = face["rig"]
    board_file = read_json(_abs(cfg, face["controls"]))
    parts = read_json(_abs(cfg, face["parts_json"]))
    curves = list(parts.get("curves") or [])
    shader = list(parts.get("shader_curves") or [])
    signed = set(parts.get("signed_curves") or [])
    aliases = {a["alias"]: list(a.get("targets") or []) for a in _rig_entries(parts.get("aliases"), rig)}
    in_betweens = [{"curve": e["curve"], "stages": [(str(s[0]), float(s[1])) for s in e.get("stages") or []]}
                   for e in _rig_entries(parts.get("in_betweens"), rig)]

    ranges: Dict[str, Tuple[float, float]] = {}
    for c in curves + shader + list(aliases):
        ranges.setdefault(c, (-1.0, 1.0) if c in signed else (0.0, 1.0))
    stage_names = {s for e in in_betweens for s, _ in e["stages"]}
    fine: List[str] = []
    for c in curves + shader:
        if c not in stage_names and c not in fine:
            fine.append(c)

    fine_cfg = board_file.get("fine", "all")
    if isinstance(fine_cfg, list):
        fine = [c for c in fine if c in fine_cfg]
    elif fine_cfg != "all":
        raise BridgeError("The face controls file's 'fine' must be \"all\" or a list of curve names, got %r" % (fine_cfg,))

    controls = []
    seen = set()
    for raw in board_file.get("controls") or []:
        name = raw.get("name")
        if not name:
            raise BridgeError("A face control has no name: %r" % (raw,))
        if name in seen:
            raise BridgeError("Two face controls are named '%s'" % name)
        seen.add(name)
        kind = raw.get("kind")
        if kind not in KINDS:
            raise BridgeError("Face control '%s' has unknown kind %r (use 2d, v or h)" % (name, kind))
        axes = {}
        for axis in KINDS[kind]:
            block = raw.get(axis) or {}
            if not isinstance(block, dict):
                raise BridgeError("Face control '%s': axis %s is not an object with pos / neg lists" % (name, axis))
            axes[axis] = {side: _check_side(name, axis, side, block.get(side, []), ranges) for side in SIDES}
        c = dict(raw)
        c["axes"] = axes
        controls.append(c)

    extra_curves = _check_extra_curves(board_file.get("extra_curves", []), ranges)

    board = dict(board_file.get("board") or {})
    controls_path = _abs(cfg, face["controls"])
    picture_path = os.path.join(os.path.dirname(controls_path), board.get("picture") or "face_board.png")
    return {"rig": rig, "board": board, "controls": controls, "ranges": ranges,
            "aliases": aliases, "in_betweens": in_betweens, "fine": fine, "shader_curves": shader,
            "extra_curves": extra_curves, "controls_path": controls_path, "picture_path": picture_path}


def _clamp(v: float, rng: Tuple[float, float]) -> float:
    return min(max(v, rng[0]), rng[1])


# MARK: Export values

def curve_values(spec: dict, controls_xy: Dict[str, Sequence[float]], fine: Optional[Dict[str, float]] = None) -> Dict[str, float]:
    """Exported value of every curve of spec["ranges"]: sum of board sides (pos side = max(v, 0), neg side = max(-v, 0),
    times each gain) + the fine value, clamped to the curve's range. Aliases stay under their own names. Extra curves are
    their fine value only, clamped to their own range."""
    acc = {c: 0.0 for c in spec["ranges"]}
    for ctrl in spec["controls"]:
        xy = controls_xy.get(ctrl["name"])
        if xy is None:
            continue
        for axis, sides in ctrl["axes"].items():
            v = float(xy[0] if axis == "x" else xy[1])
            amount = {"pos": max(v, 0.0), "neg": max(-v, 0.0)}
            for side, items in sides.items():
                if amount[side] == 0.0:
                    continue
                for curve, gain in items:
                    acc[curve] += amount[side] * gain
    for curve, v in (fine or {}).items():
        if curve in acc:
            acc[curve] += float(v)
    out = {c: _clamp(v, spec["ranges"][c]) for c, v in acc.items()}
    for e in spec.get("extra_curves") or []:
        out[e["name"]] = _clamp(float((fine or {}).get(e["name"], 0.0)), e["range"])
    return out


def export_curves(spec: dict, per_frame_values: List[Dict[str, float]], zero_tolerance: float) -> Dict[str, List[float]]:
    """{curve: one value per frame} for a take's export, from curve_values of every frame. A curve whose |value| never
    exceeds zero_tolerance is dropped (in the game a curve present in a clip replaces the game's own face, even at 0).
    An extra curve that is all zero but whose auto_one_when names an exported curve is written as a constant 1.0."""
    rows = list(per_frame_values)
    if not rows:
        return {}
    tol = float(zero_tolerance)
    extras = spec.get("extra_curves") or []
    extra_names = {e["name"] for e in extras}

    def column(name):
        return [float(r.get(name, 0.0)) for r in rows]

    out: Dict[str, List[float]] = {}
    for name in rows[0]:
        if name in extra_names:
            continue
        vals = column(name)
        if any(abs(v) > tol for v in vals):
            out[name] = vals
    for e in extras:
        vals = column(e["name"])
        if any(abs(v) > tol for v in vals):
            out[e["name"]] = vals
        elif any(c in out for c in e["auto_one_when"]):
            out[e["name"]] = [1.0] * len(rows)
    return out


# MARK: Preview weights

def stage_keys(spec: dict, curve: str) -> List[Tuple[str, float]]:
    """[(shape, position)] of `curve`'s in-between stages, sorted by position, ending with (curve, 1.0); just
    [(curve, 1.0)] when the curve has no in-between entry for this rig."""
    for e in spec["in_betweens"]:
        if e["curve"] == curve:
            return sorted(e["stages"], key=lambda s: s[1]) + [(curve, 1.0)]
    return [(curve, 1.0)]


def _interpolate(keys: List[Tuple[str, float]], v: float) -> Dict[str, float]:
    """Piecewise-linear weights over rest (position 0, no shape) + keys; only the two keys around v get weight."""
    pts = [(None, 0.0)] + list(keys)
    out = {k: 0.0 for k, _ in keys}
    v = min(max(v, 0.0), pts[-1][1])
    for (a, pa), (b, pb) in zip(pts, pts[1:]):
        if pa <= v <= pb and pb > pa:
            t = (v - pa) / (pb - pa)
            if a is not None:
                out[a] = 1.0 - t
            out[b] = t
            break
    return out


def shape_weights(spec: dict, values: Dict[str, float], mesh_shapes) -> Dict[str, float]:
    """Preview weight per shape of a mesh that has `mesh_shapes` (curve units, 1.0 = full shape, negative allowed).
    Aliases add onto their targets (then clamp); an in-between entry is active only when the mesh has its curve and every
    stage morph, otherwise the curve is a plain linear shape and its stage morphs get 0. The parts file's in-between
    `partials` are ignored here (preview only)."""
    have = set(mesh_shapes)
    ranges = spec["ranges"]
    w = {c: float(v) for c, v in values.items() if c not in spec["aliases"]}
    for alias, targets in spec["aliases"].items():
        a = float(values.get(alias, 0.0))
        if a == 0.0:
            continue
        for t in targets:
            w[t] = _clamp(w.get(t, 0.0) + a, ranges.get(t, (0.0, 1.0)))
    for e in spec["in_betweens"]:
        curve = e["curve"]
        stages = [s for s, _ in e["stages"]]
        if curve in have and all(s in have for s in stages):
            w.update(_interpolate(stage_keys(spec, curve), w.get(curve, 0.0)))
        else:
            for s in stages:
                w[s] = 0.0
    return {n: w.get(n, 0.0) for n in mesh_shapes}


# MARK: Board helpers

def control_limits(control: dict, default_range: float) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """((xmin, xmax), (ymin, ymax)) travel in board cm (before the board's scale): `range` (or default_range) on each side
    that lists at least one curve, 0 on an empty side and on an axis the kind does not have."""
    rng = float(control.get("range", default_range))
    axes = control.get("axes")
    if axes is None:
        axes = {a: control.get(a) or {} for a in KINDS.get(control.get("kind"), ())}
    out = []
    for axis in ("x", "y"):
        sides = axes.get(axis) or {}
        out.append((-rng if sides.get("neg") else 0.0, rng if sides.get("pos") else 0.0))
    return out[0], out[1]


def control_range(control: dict, default_range: float) -> float:
    return float(control.get("range", default_range))


def control_value(control: dict, default_range: float, local_x: float, local_y: float) -> Tuple[float, float]:
    """A control's (x, y) value from its marker's local translation (board cm): divided by its range, clamped to its limits
    (so an empty side or a missing axis gives 0). The preview relation clamps the same way."""
    rng = control_range(control, default_range)
    (xl, xh), (yl, yh) = control_limits(control, default_range)
    return (min(max(local_x, xl), xh) / rng, min(max(local_y, yl), yh) / rng)


FINE_CTRL_INSET_CM = 2.0  # face_CTRL sits this far in from the picture's top-right corner (board cm)
BAR_WIDTH_CM = 1.2  # painted width of a v / h slider's travel bar (board cm)


def control_area(control: dict, default_range: float) -> Tuple[float, float, float, float]:
    """(xmin, xmax, ymin, ymax) of a control's painted travel area in board cm: its limits around `pos`; a v / h slider is a
    bar BAR_WIDTH_CM wide across its travel."""
    (xl, xh), (yl, yh) = control_limits(control, default_range)
    if control.get("kind") == "v":
        xl, xh = -BAR_WIDTH_CM / 2, BAR_WIDTH_CM / 2
    elif control.get("kind") == "h":
        yl, yh = -BAR_WIDTH_CM / 2, BAR_WIDTH_CM / 2
    px, py = (float(v) for v in control.get("pos", (0.0, 0.0)))
    return px + xl, px + xh, py + yl, py + yh


def board_extent(spec: dict) -> Tuple[float, float, float, float]:
    """(xmin, xmax, ymin, ymax) over every control's travel area, board cm (before the board's scale)."""
    dr = float(spec["board"].get("default_range", 2.0))
    areas = [control_area(c, dr) for c in spec["controls"]]
    if not areas:
        return 0.0, 0.0, 0.0, 0.0
    return (min(a[0] for a in areas), max(a[1] for a in areas), min(a[2] for a in areas), max(a[3] for a in areas))


def picture_layout(spec: dict) -> dict:
    """The board picture's size: centred on board (0, 0), covering every control plus board.margin_cm.
    {"px_per_cm", "width_px", "height_px", "width_cm", "height_cm", "ctrl_pos"} (cm = board cm the picture covers;
    ctrl_pos = where face_CTRL sits, near the top-right corner)."""
    b = spec["board"]
    ppc = float(b.get("picture_px_per_cm", 24))
    margin = float(b.get("margin_cm", 4.0))
    xl, xh, yl, yh = board_extent(spec)
    half_w = max(abs(xl), abs(xh)) + margin
    half_h = max(abs(yl), abs(yh)) + margin
    w, h = int(round(2 * half_w * ppc)), int(round(2 * half_h * ppc))
    return {"px_per_cm": ppc, "width_px": w, "height_px": h, "width_cm": w / ppc, "height_cm": h / ppc,
            "ctrl_pos": (w / ppc / 2 - FINE_CTRL_INSET_CM, h / ppc / 2 - FINE_CTRL_INSET_CM)}
