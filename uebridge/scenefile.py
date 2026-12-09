"""Per-scene bridge data `<scene base name>.uebridge.json` next to the scene file (pure Python).

Holds the group settings (game folder, camera family), per-take overrides, the checked state and the export history.
An unreadable file is never overwritten: load() raises, save() moves it aside first.
"""
import copy
import os
import time
from typing import Optional

from uebridge import BridgeError
from uebridge import project as pj
from uebridge.takes import TakeInfo, mirror_group_label

HISTORY_CAP = 20
_DEFAULTS = {"schema": 1, "prefix": "", "default_game_path": "", "groups": {}, "takes": {}, "ui": {"collapsed": {}}}


def path_for(scene_path: str) -> str:
    folder, fn = os.path.split(os.path.abspath(scene_path))
    return os.path.join(folder, os.path.splitext(fn)[0] + ".uebridge.json")


def defaults() -> dict:
    return copy.deepcopy(_DEFAULTS)


def load(scene_path: str) -> dict:
    path = path_for(scene_path)
    data = pj.read_json(path, None)  # raises BridgeError with the parser message for a broken file
    if data is None:
        return defaults()
    if not isinstance(data, dict):
        raise BridgeError("%s is not a JSON object" % pj.norm(path))
    out = defaults()
    out.update(data)
    for k in ("groups", "takes", "ui"):
        if not isinstance(out.get(k), dict):
            raise BridgeError("%s: '%s' is not an object" % (pj.norm(path), k))
    out["ui"].setdefault("collapsed", {})
    return out


def save(scene_path: str, data: dict) -> str:
    path = path_for(scene_path)
    if os.path.exists(path):
        try:
            pj.read_json(path)
        except BridgeError:
            base = os.path.splitext(path)[0]
            aside = "%s.broken-%s.json" % (base, time.strftime("%Y%m%d-%H%M%S"))
            n = 1
            while os.path.exists(aside):
                aside = "%s.broken-%s-%d.json" % (base, time.strftime("%Y%m%d-%H%M%S"), n)
                n += 1
            os.replace(path, aside)
    pj.write_json_atomic(path, data)
    return path


def take_entry(data: dict, take: str) -> dict:
    return data["takes"].setdefault(take, {"checked": True, "asset": None, "history": []})


def add_history(data: dict, take: str, entry: dict) -> None:
    e = take_entry(data, take)
    hist = e.setdefault("history", [])
    hist.append(entry)
    del hist[:-HISTORY_CAP]


def _group_settings(data: dict, take_info: TakeInfo, all_takes, key: str):
    """The take's group's `key`; for a '... 1P' group without it, the mirrored 3P group's."""
    g = data["groups"].get(take_info.group) or {}
    if g.get(key):
        return g[key]
    mirror = mirror_group_label(take_info.group_label) if take_info.group else None
    if mirror:
        for t in all_takes:
            if t.is_header and t.group_label == mirror:
                mg = data["groups"].get(t.name) or {}
                if mg.get(key):
                    return mg[key]
    return None


def resolve_asset(cfg: dict, data: dict, take_info: TakeInfo, all_takes) -> str:
    """The take's asset override, else <game_path>/<asset name>. Raises BridgeError."""
    own = (data["takes"].get(take_info.name) or {}).get("asset")
    if own:
        pj.relative_game_path(cfg, own)
        return pj.package_path(own)
    game_path = _group_settings(data, take_info, all_takes, "game_path") or data.get("default_game_path")
    if not game_path:
        raise BridgeError("No game folder set for group %r (take %r) and no default game path"
                          % (take_info.group or "(no group)", take_info.name))
    asset = game_path.rstrip("/") + "/" + pj.asset_name_for_take(take_info.name, data.get("prefix", ""))
    pj.relative_game_path(cfg, asset)
    return asset


def family_for(data: dict, take_info: TakeInfo, cfg: Optional[dict] = None, all_takes=()) -> str:
    """'act' / 'bob' through cfg camera.families (group family 'action' or 'bob'; default action)."""
    fam = _group_settings(data, take_info, all_takes, "family") or "action"
    families = ((cfg or {}).get("camera") or {}).get("families") or {"action": "act", "bob": "bob"}
    return families.get(fam) or families.get("action") or "act"
