"""Project config, mirror rule, sidecar, import queue and animation list (pure Python, no pyfbsdk).

The file contract is LumiFrog `Tools/motionbuilder/README.md` §1-§5. The Unreal side's `Tools/uebridge/uebridge_common.py`
implements the same rules; keep both in step (mirror rule, queue item key asset + queued_utc + fbx, atomic writes).
"""
import datetime
import hashlib
import json
import os
import re
import time
from typing import Optional

from uebridge import BridgeError, __version__

SCHEMA = 1
CONFIG_REL = "Tools/motionbuilder/uebridge_project.json"
REQUIRED_KEYS = ("export_root", "exchange_dir", "skeleton")
TOOL = "uebridge " + __version__
_MISSING = object()
_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm(path: str) -> str:
    """Absolute, forward slashes (the contract writes paths as C:/...)."""
    return os.path.abspath(path).replace("\\", "/")


# MARK: JSON files

def read_json(path: str, default=_MISSING):
    """Parsed JSON. A missing file returns `default` (or raises BridgeError without one); a file that is not JSON always
    raises BridgeError with the parser's message, so a caller never mistakes it for "empty" and overwrites it."""
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        if default is _MISSING:
            raise BridgeError("File not found: %s" % norm(path))
        return default
    except OSError as e:
        raise BridgeError("Cannot read %s: %s" % (norm(path), e))
    try:
        return json.loads(text)
    except ValueError as e:
        raise BridgeError("%s is not valid JSON: %s" % (norm(path), e))


def write_json_atomic(path: str, data, retries: int = 10, wait_s: float = 0.1) -> None:
    """Temp file in the same folder, then os.replace. Retries while the other side has the file open (Windows refuses)."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    last = None
    for _ in range(max(1, retries)):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            time.sleep(wait_s)
    try:
        os.remove(tmp)
    except OSError:
        pass
    raise BridgeError("Cannot replace %s: %s" % (norm(path), last))


def md5_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# MARK: Config

def find_project_root(start_dir: str) -> str:
    """Walk up from `start_dir` (a folder or a file) until <dir>/Tools/motionbuilder/uebridge_project.json exists."""
    d = os.path.abspath(start_dir)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    first = d
    while True:
        if os.path.isfile(os.path.join(d, CONFIG_REL)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            raise BridgeError("No project config (%s) found in %s or any folder above it" % (CONFIG_REL, norm(first)))
        d = parent


def load_config(root: str) -> dict:
    """The config plus absolute paths: root, export_root_abs, exchange_dir_abs, content_dir_abs."""
    path = os.path.join(root, CONFIG_REL)
    cfg = read_json(path)
    if not isinstance(cfg, dict):
        raise BridgeError("Project config %s is not a JSON object" % norm(path))
    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    if missing:
        raise BridgeError("Project config %s is missing: %s" % (norm(path), ", ".join(missing)))
    cfg = dict(cfg)
    cfg.setdefault("game_root", "/Game")
    cfg.setdefault("content_dir", "Content")
    cfg.setdefault("pair_suffix", "_1P")
    cfg.setdefault("fps", 30)
    cfg.setdefault("camera", {})
    cfg["root"] = norm(root)
    cfg["config_path"] = norm(path)
    cfg["export_root_abs"] = norm(os.path.join(root, cfg["export_root"]))
    cfg["exchange_dir_abs"] = norm(os.path.join(root, cfg["exchange_dir"]))
    cfg["content_dir_abs"] = norm(os.path.join(root, cfg["content_dir"]))
    return cfg


def config_for_scene(scene_path: str) -> dict:
    return load_config(find_project_root(os.path.dirname(os.path.abspath(scene_path))))


# MARK: Mirror rule (contract §2)

def package_path(asset) -> str:
    """'/Game/A/B.B' or '/Game/A/B' -> '/Game/A/B'."""
    if not asset:
        return ""
    s = str(asset).strip().strip('"')
    slash = s.rfind("/")
    dot = s.find(".", slash + 1)
    if dot >= 0:
        s = s[:dot]
    return s.rstrip("/")


def relative_game_path(cfg: dict, asset: str) -> str:
    """'/Game/A/B/Name' -> 'A/B/Name'. Refuses paths outside game_root and empty / '.' / '..' parts."""
    p = package_path(asset)
    root = cfg["game_root"].rstrip("/") + "/"
    if not p.startswith(root) or len(p) <= len(root):
        raise BridgeError("Asset path %r is not under %s" % (asset, cfg["game_root"]))
    rel = p[len(root):]
    if any(part in ("", ".", "..") for part in rel.split("/")):
        raise BridgeError("Asset path %r has an empty, '.' or '..' part" % asset)
    return rel


def asset_to_fbx(cfg: dict, asset: str) -> str:
    return norm(os.path.join(cfg["export_root_abs"], *relative_game_path(cfg, asset).split("/")) + ".fbx")


def fbx_to_asset(cfg: dict, fbx: str) -> str:
    full = norm(fbx)
    root = cfg["export_root_abs"].rstrip("/") + "/"
    if not os.path.normcase(full).startswith(os.path.normcase(root)):
        raise BridgeError("%s is not below the export root %s" % (full, cfg["export_root_abs"]))
    if not full.lower().endswith(".fbx"):
        raise BridgeError("%s is not an .fbx file" % full)
    return cfg["game_root"].rstrip("/") + "/" + full[len(root):-4]


def sidecar_path(fbx: str) -> str:
    return fbx + ".json"


def asset_name_for_take(take_name: str, prefix: str = "") -> str:
    """Spaces and '-' become '_'; the result must be [A-Za-z0-9_]+."""
    name = (prefix or "") + take_name.strip().replace(" ", "_").replace("-", "_")
    if not _ASSET_NAME_RE.match(name):
        bad = sorted(set(c for c in name if not re.match(r"[A-Za-z0-9_]", c)))
        raise BridgeError("Take %r gives the asset name %r with characters Unreal does not allow: %s"
                          % (take_name, name, " ".join(repr(c) for c in bad) or "(empty name)"))
    return name


# MARK: Sidecar (contract §3)

def joint_hash(joint_names) -> str:
    return hashlib.md5("\n".join(joint_names).encode("utf-8")).hexdigest()


def build_sidecar(cfg: dict, fbx: str, scene: str, take: str, asset: str, kind: str, pair_asset: Optional[str],
                  start: int, stop: int, fps: float, joint_names, camera_family: Optional[str] = None,
                  curves=None) -> dict:
    """The contract's fields, in its order. fbx_md5 / fbx_bytes come from the written file."""
    joint_names = list(joint_names)
    return {
        "schema": SCHEMA, "tool": TOOL,
        "scene": norm(scene) if scene else None, "take": take,
        "asset": package_path(asset),
        "kind": kind,
        "pair_asset": package_path(pair_asset) if pair_asset else None,
        "start": int(start), "stop": int(stop), "frame_count": int(stop) - int(start) + 1, "fps": float(fps),
        "joint_count": len(joint_names), "joint_hash": joint_hash(joint_names),
        "skeleton": cfg["skeleton"],
        "camera_family": camera_family if kind == "1P" else None,
        "curves": sorted(curves or []),
        "exported_utc": utc_now(),
        "fbx_bytes": os.path.getsize(fbx),
        "fbx_md5": md5_file(fbx),
    }


def write_sidecar(fbx: str, sidecar: dict) -> str:
    path = sidecar_path(fbx)
    write_json_atomic(path, sidecar)
    return path


# MARK: Import queue (contract §4)

def queue_path(cfg: dict) -> str:
    return os.path.join(cfg["exchange_dir_abs"], "import_queue.json")


def index_path(cfg: dict) -> str:
    return os.path.join(cfg["exchange_dir_abs"], "anim_index.json")


def load_queue(cfg: dict) -> list:
    """Items; a missing file = []. An unreadable queue raises BridgeError (never overwritten with an empty list)."""
    path = queue_path(cfg)
    data = read_json(path, None)
    if data is None:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise BridgeError("Import queue %s is not {'schema':1,'items':[...]}; fix or delete it" % norm(path))
    return [i for i in data["items"] if isinstance(i, dict)]


def queue_import(cfg: dict, asset: str, fbx: str, sidecar: str) -> dict:
    """Adds (or replaces) the asset's item. Returns the new item."""
    asset = package_path(asset)
    items = [i for i in load_queue(cfg) if package_path(i.get("asset")) != asset]
    # CRITICAL: Unreal removes a processed item by the exact strings (asset, queued_utc, fbx). Milliseconds here, so a
    # re-export queued while Unreal is importing the previous one never shares its key and is not dropped unimported.
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    item = {"asset": asset, "fbx": norm(fbx), "sidecar": norm(sidecar), "queued_utc": stamp}
    items.append(item)
    write_json_atomic(queue_path(cfg), {"schema": SCHEMA, "items": items})
    return item


# MARK: Animation list (contract §5)

def _with_fbx(cfg: dict, entry: dict) -> dict:
    e = dict(entry)
    try:
        e["fbx"] = asset_to_fbx(cfg, e.get("asset", ""))
        e["fbx_exists"] = os.path.isfile(e["fbx"])
    except BridgeError:
        e["fbx"] = None
        e["fbx_exists"] = False
    return e


def list_game_animations(cfg: dict) -> list:
    """Unreal's anim_index.json when it exists, else .uasset files below the config's listing roots (names only)."""
    idx = index_path(cfg)
    if os.path.isfile(idx):
        data = read_json(idx)
        if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
            raise BridgeError("Animation index %s has no 'assets' list" % norm(idx))
        out = []
        for a in data["assets"]:
            if isinstance(a, dict) and a.get("asset"):
                e = dict(a)
                e["asset"] = package_path(e["asset"])
                e["source"] = "index"
                out.append(_with_fbx(cfg, e))
        return sorted(out, key=lambda e: e["asset"].lower())
    listing = cfg.get("listing") or {}
    must = listing.get("must_contain") or ""
    game_root = cfg["game_root"].rstrip("/")
    out = []
    for root in listing.get("roots") or [game_root]:
        try:
            rel = relative_game_path(cfg, root)
        except BridgeError:
            if package_path(root) != game_root:
                continue
            rel = ""
        folder = os.path.join(cfg["content_dir_abs"], *[p for p in rel.split("/") if p])
        for dirpath, _dirs, files in os.walk(folder):
            for fn in files:
                if not fn.lower().endswith(".uasset"):
                    continue
                full = norm(os.path.join(dirpath, fn))
                below = full[len(cfg["content_dir_abs"].rstrip("/")) + 1:-len(".uasset")]
                asset = game_root + "/" + below
                if must and must not in asset:
                    continue
                out.append(_with_fbx(cfg, {"asset": asset, "source": "listing"}))
    seen, uniq = set(), []
    for e in sorted(out, key=lambda e: e["asset"].lower()):
        if e["asset"] not in seen:
            seen.add(e["asset"])
            uniq.append(e)
    return uniq
