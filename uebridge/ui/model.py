"""Window model (no Qt): the take list, group settings, export, game list, import and camera actions as plain objects.

Edits change `data` at once and are queued as small operations; flush() applies them to a FRESH load of the scene data
file and saves, so other data in that file (written by a batch run or by hand) is never lost.
"""
import datetime
import importlib
import os
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from uebridge import BridgeError
from uebridge.mobu import boot
from uebridge import batch
from uebridge import project as pj
from uebridge import scene as sc
from uebridge import scenefile as sf
from uebridge import unreal_link
from uebridge.export import scene_fps
from uebridge.takes import is_header, mirror_group_label, parse_takes

boot()
from pyfbsdk import FBApplication, FBSystem, FBTakeChangeType  # noqa: E402

NO_GROUP = ""
NO_GROUP_LABEL = "(no group)"
FAMILIES = ("action", "bob")
CAMERA_ATTRS = ("find_rig", "ensure_camera_rig")
IMPORTER_ATTRS = ("import_fbx_as_take", "make_twin")
FACE_ATTRS = ("find_face_rig", "ensure_face_rig", "remove_face_rig", "shapes_status", "reset_controls", "select_controls")
NO_FACE_BLOCK = "This project has no face block"
VIEW_ATTRS = ("set_first_person_view", "first_person_view_state")
NO_VIEW_BLOCK = "This project has no camera.view block"
NO_TARGET = "No take to work on (select takes in Take Handler)"


# MARK: Helpers

def optional_module(name: str, attrs=()) -> Tuple[Optional[object], str]:
    """(module, "") or (None, reason) for a uebridge module that other work may not have finished yet."""
    try:
        # CRITICAL: import_module honours sys.modules[name] = None (tests simulate a missing module that way);
        # `from uebridge import x` would find a cached package attribute instead.
        mod = importlib.import_module("uebridge." + name)
    except ImportError:
        return None, "not available yet (uebridge.%s is missing)" % name
    except Exception as e:
        return None, "not available yet (uebridge.%s fails to load: %s)" % (name, e)
    missing = [a for a in attrs if not callable(getattr(mod, a, None))]
    if missing:
        return None, "not available yet (uebridge.%s has no %s)" % (name, ", ".join(missing))
    return mod, ""


def face_names_text(names: List[str], cap: int = 6) -> str:
    """'a, b, c' with at most `cap` names, then '+N'."""
    text = ", ".join(names[:cap])
    return text + (" +%d" % (len(names) - cap) if len(names) > cap else "")


def local_time(utc: Optional[str], fmt: str = "%Y-%m-%d %H:%M") -> str:
    """'2026-12-09T21:00:00Z' -> local time text; unparsable input comes back unchanged."""
    if not utc:
        return ""
    try:
        t = datetime.datetime.strptime(utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
        return t.astimezone().strftime(fmt)
    except (ValueError, TypeError):
        return str(utc)


def scene_take_names() -> List[str]:
    return [t.Name for t in FBSystem().Scene.Takes if not t.Name.startswith(sc.TEMP_TAKE_PREFIX)]


def current_take_name() -> str:
    try:
        t = FBSystem().CurrentTake
        return t.Name if t is not None else ""
    except Exception:
        return ""


def take_change_callbacks(add: bool, callback) -> None:
    """Adds / removes a FBSystem().Scene.OnTakeChange callback(control, event). Run-verified headless: it fires at once
    (inside MotionBuilder's take switch) on `CurrentTake = take` and survives FileOpen. Never raises."""
    try:
        ev = FBSystem().Scene.OnTakeChange
        (ev.Add if add else ev.Remove)(callback)
    except Exception:
        pass


def is_take_opened(event) -> bool:
    try:
        return event.Type == FBTakeChangeType.kFBTakeChangeOpened
    except Exception:
        return False


def scene_signature() -> tuple:
    """Cheap fingerprint of what the take list shows: file name, take names and ranges."""
    takes = []
    for t in FBSystem().Scene.Takes:
        if t.Name.startswith(sc.TEMP_TAKE_PREFIX):
            continue
        try:
            span = sc.take_span(t)
        except Exception:
            span = None
        takes.append((t.Name, span))
    return FBApplication().FBXFileName or "", tuple(takes)


def nearest_existing_folder(path: Optional[str]) -> Optional[str]:
    d = os.path.dirname(path) if path else None
    while d and not os.path.isdir(d):
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return d


# MARK: View objects

@dataclass
class TakeRow:
    name: str
    group: str
    kind: str = "3P"
    pair_name: Optional[str] = None
    pair_note: Optional[str] = None  # shown as a tooltip only; a 1P take without a 3P take or with another range is allowed
    has_pair: bool = False
    skip: bool = False
    checked: bool = False
    start: int = 0
    stop: int = 0
    asset: Optional[str] = None
    linked: bool = False          # the asset comes from the take's own override
    problem: Optional[str] = None
    last_ok: Optional[bool] = None  # None = never exported
    last_utc: str = ""
    last_error: str = ""

    @property
    def range_text(self) -> str:
        return "%d-%d" % (self.start, self.stop)

    @property
    def tag_text(self) -> str:
        if self.kind != "1P":
            return "3P"
        return "1P  %s" % self.pair_name if self.has_pair else "1P"


@dataclass
class GroupView:
    key: str                      # header take name, NO_GROUP for takes before the first header
    label: str
    rows: List[TakeRow] = field(default_factory=list)
    is_1p: bool = False
    game_path: str = ""
    placeholder: str = ""
    family: str = "action"
    collapsed: bool = False

    def counts(self) -> Tuple[int, int]:
        rows = [r for r in self.rows if not r.skip]
        return sum(1 for r in rows if r.checked), len(rows)


@dataclass
class ResultLine:
    take: str
    ok: bool
    text: str
    fbx: Optional[str] = None


# MARK: Model

class BridgeModel:
    def __init__(self, scene_path_fn: Optional[Callable[[], str]] = None):
        self.scene_path_fn = scene_path_fn or (lambda: FBApplication().FBXFileName or "")
        self.scene_path = ""
        self.cfg: Optional[dict] = None
        self.data: Optional[dict] = None
        self.error: Optional[str] = None
        self.groups: List[GroupView] = []
        self.rows: Dict[str, TakeRow] = {}
        self.fps = 0.0
        self.results: List[ResultLine] = []
        self.status = ""
        self._pending: List[Callable[[dict], None]] = []
        # Tests replace it; None = unreal_link.send looked up at call time.
        self.unreal_send: Optional[Callable] = None
        self.pending_link = None                       # a background (headless) import still running
        self._link_takes: Dict[str, str] = {}          # take -> asset sent to Unreal by the last export
        self._link_base: List[str] = []                # result texts before the Unreal outcome was added
        self._link_cfg: dict = {}
        self._link_t0 = 0.0

    # MARK: Load

    def reload(self) -> None:
        """Flush pending edits, then re-read the scene's takes and its data file. Never raises."""
        err = self.flush()
        self.scene_path = self.scene_path_fn() or ""
        self.error, self.cfg, self.groups, self.rows = None, None, [], {}
        try:
            self.fps = scene_fps()
        except Exception:
            self.fps = 0.0
        if err:
            self.error = "Could not save the window's changes: %s" % err
            return
        if not self.scene_path:
            self.error = "The scene was never saved; save it inside the project first"
            return
        try:
            self.cfg = pj.config_for_scene(self.scene_path)
            names = scene_take_names()
            exportable = [t.name for t in parse_takes(names) if not t.is_header and not t.skip]
            cfg, data, jobs = batch.plan(self.scene_path, only=exportable)
            self.cfg, self.data = cfg, data
            self._build(names, jobs)
        except BridgeError as e:
            self.error = str(e)
            self.groups, self.rows = [], {}
        except Exception:
            self.error = "Unexpected error while reading the scene:\n" + traceback.format_exc()
            self.groups, self.rows = [], {}

    def _build(self, names, jobs) -> None:
        cfg, data = self.cfg, self.data
        infos = parse_takes(names, cfg["pair_suffix"])
        by_name = {t.name: t for t in infos}
        jobs_by = {j.take.name: j for j in jobs}
        spans = {}
        for n in names:
            t = sc.find_take(n)
            spans[n] = sc.take_span(t) if t is not None else (0, 0)
        groups: Dict[str, GroupView] = {}
        order: List[GroupView] = []

        def group_for(key, label):
            if key not in groups:
                g = GroupView(key=key, label=label)
                groups[key] = g
                order.append(g)
            return groups[key]

        for ti in infos:
            if ti.is_header:
                group_for(ti.name, ti.group_label)
                continue
            g = group_for(ti.group or NO_GROUP, ti.group_label or NO_GROUP_LABEL)
            entry = data["takes"].get(ti.name) or {}
            row = TakeRow(name=ti.name, group=g.key, kind=ti.kind, pair_name=ti.pair_name, skip=ti.skip)
            row.start, row.stop = spans.get(ti.name, (0, 0))
            row.checked = (not ti.skip) and bool(entry.get("checked", True))
            row.linked = bool(entry.get("asset"))
            if ti.kind == "1P":
                pair = by_name.get(ti.pair_name)
                if pair is None or pair.is_header:
                    row.pair_note = "first-person take on its own (no take %r in the scene)" % ti.pair_name
                else:
                    row.has_pair = True
                    if spans.get(pair.name) != (row.start, row.stop):
                        ps = spans.get(pair.name, (0, 0))
                        row.pair_note = "first-person take of %r; range %d-%d, the third-person take is %d-%d" % (
                            pair.name, row.start, row.stop, ps[0], ps[1])
            job = jobs_by.get(ti.name)
            if ti.skip:
                row.problem = None
            elif job is not None:
                row.asset = job.asset
                row.problem = "; ".join(job.problems) or None
            hist = entry.get("history") or []
            if hist:
                last = hist[-1]
                row.last_ok = bool(last.get("ok"))
                row.last_utc = last.get("utc") or ""
                row.last_error = last.get("error") or ""
            g.rows.append(row)
            self.rows[row.name] = row

        for g in order:
            self._fill_group(g)
        self.groups = order

    def _fill_group(self, g: GroupView) -> None:
        data = self.data
        mirror = mirror_group_label(g.label) if g.key else None
        g.is_1p = bool(mirror) or any(r.kind == "1P" for r in g.rows)
        g.collapsed = bool((data["ui"].get("collapsed") or {}).get(g.key, False))
        if g.key == NO_GROUP:
            g.game_path = data.get("default_game_path") or ""
            g.placeholder = "%s/... (the default game folder)" % self.cfg["game_root"]
            return
        own = data["groups"].get(g.key) or {}
        g.game_path = own.get("game_path") or ""
        mirror_settings = self._mirror_settings(mirror)
        g.family = own.get("family") or mirror_settings.get("family") or "action"
        fallback = mirror_settings.get("game_path") or data.get("default_game_path") or ""
        g.placeholder = ("%s (falls back to)" % fallback) if fallback else "%s/... (required)" % self.cfg["game_root"]

    def _mirror_settings(self, mirror_label: Optional[str]) -> dict:
        if not mirror_label:
            return {}
        for g in self.groups_by_label(mirror_label):
            return self.data["groups"].get(g) or {}
        return {}

    def groups_by_label(self, label: str) -> List[str]:
        return [n for n in scene_take_names() if is_header(n) and n.strip().strip("=").strip() == label]

    def group(self, key: str) -> Optional[GroupView]:
        for g in self.groups:
            if g.key == key:
                return g
        return None

    # MARK: Edits

    def _edit(self, op: Callable[[dict], None]) -> None:
        if self.data is None:
            return
        op(self.data)
        self._pending.append(op)

    @property
    def dirty(self) -> bool:
        return bool(self._pending)

    def flush(self) -> Optional[str]:
        """Write queued edits onto a fresh load of the data file. Returns an error text, None when fine."""
        if not self._pending or not self.scene_path:
            self._pending.clear()
            return None
        try:
            disk = sf.load(self.scene_path)
            for op in self._pending:
                op(disk)
            sf.save(self.scene_path, disk)
        except BridgeError as e:
            return str(e)
        except OSError as e:
            return "could not write %s: %s" % (sf.path_for(self.scene_path), e)
        self._pending.clear()
        self.data = disk
        return None

    def check_game_folder(self, text: str) -> Tuple[Optional[str], Optional[str]]:
        """(clean folder, None) or (None, reason). An empty text is a valid 'not set'."""
        t = (text or "").strip().replace("\\", "/").rstrip("/")
        if not t:
            return "", None
        root = self.cfg["game_root"].rstrip("/") if self.cfg else "/Game"
        if t != root and not t.startswith(root + "/"):
            return None, "must start with %s/" % root
        try:
            pj.relative_game_path(self.cfg, t + "/X")
        except BridgeError as e:
            return None, str(e)
        return t, None

    def set_group_folder(self, key: str, text: str) -> Optional[str]:
        """Group's game folder (NO_GROUP: the default game folder). Returns an error text when refused."""
        folder, err = self.check_game_folder(text)
        if err:
            return err
        if key == NO_GROUP:
            self._edit(lambda d: d.__setitem__("default_game_path", folder))
        else:
            self._edit(lambda d: d["groups"].setdefault(key, {}).__setitem__("game_path", folder))
        return None

    def set_default_game_path(self, text: str) -> Optional[str]:
        return self.set_group_folder(NO_GROUP, text)

    def set_group_family(self, key: str, family: str) -> None:
        if key == NO_GROUP or family not in FAMILIES:
            return
        self._edit(lambda d: d["groups"].setdefault(key, {}).__setitem__("family", family))
        g = self.group(key)
        if g:
            g.family = family

    def set_prefix(self, text: str) -> None:
        p = (text or "").strip()
        self._edit(lambda d: d.__setitem__("prefix", p))

    def set_collapsed(self, key: str, collapsed: bool) -> None:
        self._edit(lambda d: d["ui"].setdefault("collapsed", {}).__setitem__(key, bool(collapsed)))
        g = self.group(key)
        if g:
            g.collapsed = bool(collapsed)

    def set_checked(self, names, checked: bool) -> List[str]:
        """Skipped ([X]) takes stay unchecked. Returns the names that changed."""
        changed = []
        for n in names:
            row = self.rows.get(n)
            if row is None or row.skip or row.checked == bool(checked):
                continue
            row.checked = bool(checked)
            changed.append(n)
            self._edit(lambda d, n=n, v=bool(checked): sf.take_entry(d, n).__setitem__("checked", v))
        return changed

    def link_asset(self, take: str, asset: Optional[str]) -> Optional[str]:
        """Set (or with None clear) the take's asset override. Returns an error text when refused."""
        if take not in self.rows:
            return "no take named %r" % take
        if asset:
            try:
                pj.relative_game_path(self.cfg, asset)
            except BridgeError as e:
                return str(e)
            asset = pj.package_path(asset)
        self._edit(lambda d: sf.take_entry(d, take).__setitem__("asset", asset or None))
        return None

    # MARK: Export

    def exportable_checked(self) -> List[str]:
        return [r.name for g in self.groups for r in g.rows if r.checked and not r.skip]

    def export(self, names: Optional[List[str]] = None, verify: bool = False, queue: bool = True, progress=None,
               send: bool = False, allow_headless: bool = True, wait: bool = True) -> List[ResultLine]:
        """Export `names` (default: the checked takes). Results land in self.results; never raises.

        send: after the export, Unreal imports the queued clips (unreal_link.send). wait=False: a background import is only
        started; it is left in self.pending_link for the caller to finish with finish_unreal()."""
        self._link_takes, self._link_base, self.pending_link = {}, [], None
        if (self.scene_path_fn() or "") != self.scene_path:
            self.reload()
            self.results = [ResultLine("", False, "The scene changed; the list was reloaded. Check it and export again.")]
            return self.results
        err = self.flush()
        if err:
            self.results = [ResultLine("", False, "Could not save the window's changes: %s" % err)]
            return self.results
        if self.error:
            self.results = [ResultLine("", False, self.error)]
            return self.results
        if names is None:
            names = self.exportable_checked()
        names = [n for n in names if n in self.rows and not self.rows[n].skip]
        if not names:
            self.results = [ResultLine("", False, "Nothing to export: no take is checked")]
            return self.results
        lines = []
        try:
            cfg, data, jobs = batch.plan(self.scene_path, only=names)
            self.data = data
            res = batch.run(cfg, data, jobs, self.scene_path, progress=progress, verify=verify, queue=queue)
            if queue:
                self._link_takes = {job.take.name: pj.package_path(job.asset) for job, r in res if r.ok and job.asset}
            for job, r in res:
                if r.ok:
                    text = "%s   ok   %.2f s   %d frames" % (job.take.name, r.seconds, r.frame_count)
                    if job.face_curves:
                        text += "   face: %d curves (%s)" % (len(job.face_curves), face_names_text(job.face_curves))
                    if job.verify_message:
                        text += "   " + job.verify_message
                    if r.warnings:
                        text += "   WARNING: " + "; ".join(r.warnings)
                else:
                    text = "%s   FAILED: %s" % (job.take.name, (r.error or "failed").strip())
                lines.append(ResultLine(job.take.name, bool(r.ok), text, job.fbx))
        except BridgeError as e:
            lines.append(ResultLine("", False, str(e)))
        except Exception:
            lines.append(ResultLine("", False, "Unexpected error: " + traceback.format_exc()))
        self.results = lines
        if send and self._link_takes:
            self._link_base = [l.text for l in lines]
            self._link_cfg, self._link_t0 = cfg, time.time()
            link = self._send_unreal(cfg, allow_headless, wait)
            if getattr(link, "proc", None) is not None:
                self.pending_link = link
            self.apply_unreal(link)
        self.reload()
        return self.results

    # MARK: Unreal

    def _send_unreal(self, cfg: dict, allow_headless: bool, wait: bool):
        fn = self.unreal_send or unreal_link.send
        try:
            return fn(cfg, list(self._link_takes.values()), allow_headless=allow_headless, wait=wait)
        except Exception as e:
            return unreal_link.LinkResult("error", message="Sending to Unreal failed: %s" % e)

    def apply_unreal(self, link) -> List[ResultLine]:
        """Add the Unreal outcome to the last export's result lines (each sent take + one summary line)."""
        lines = []
        for line, base in zip(self.results, self._link_base):
            asset = self._link_takes.get(line.take) if line.take else None
            if asset is None:
                lines.append(ResultLine(line.take, line.ok, base, line.fbx))
                continue
            if link.how in ("editor", "headless") and getattr(link, "proc", None) is None:
                ok, err = (link.per_asset or {}).get(asset, (False, unreal_link.NO_REPORT))
                suffix = "; Unreal: imported" if ok else "; Unreal: FAILED: %s" % err
            elif getattr(link, "proc", None) is not None:
                suffix = "; Unreal: importing in the background..."
            elif link.how == "error":
                suffix = "; Unreal: FAILED: see below"
            else:
                suffix = "; Unreal: waiting in the queue"
            lines.append(ResultLine(line.take, line.ok, base + suffix, line.fbx))
        failed = link.how == "error" or any(not ok for ok, _e in (link.per_asset or {}).values())
        lines.append(ResultLine("", not failed, "Unreal: " + (link.message or link.how)))
        self.results = lines
        return lines

    def finish_unreal(self, timeout: bool = False) -> Optional[List[ResultLine]]:
        """Poll the background import: None while it runs (and not `timeout`), else the updated result lines."""
        link = self.pending_link
        if link is None:
            return None
        if link.proc.poll() is None and not timeout:
            return None
        self.pending_link = None
        done = unreal_link.finish_headless(self._link_cfg, link.proc, link.since_utc, list(self._link_takes.values()),
                                           self._link_t0)
        return self.apply_unreal(done)

    # MARK: Game list

    def game_animations(self) -> Tuple[List[dict], str, Optional[str]]:
        """(entries with 'take' and 'fbx_time' added, source line, error text)."""
        if not self.cfg:
            return [], "", self.error or "no project"
        try:
            entries = pj.list_game_animations(self.cfg)
            idx = pj.index_path(self.cfg)
            if os.path.isfile(idx):
                written = (pj.read_json(idx, {}) or {}).get("written_utc")
                source = "from Unreal's index, written %s" % (local_time(written) or "(no time)")
            else:
                source = "file names only: Unreal has not written an index yet"
        except BridgeError as e:
            return [], "", str(e)
        by_asset = {}
        for r in self.rows.values():
            if r.asset:
                by_asset.setdefault(r.asset.lower(), r.name)
        for e in entries:
            e["take"] = by_asset.get(e["asset"].lower())
            e["fbx_time"] = ""
            if e.get("fbx_exists"):
                try:
                    e["fbx_time"] = datetime.datetime.fromtimestamp(os.path.getmtime(e["fbx"])).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    pass
        return entries, source, None

    def import_entries(self, entries: List[dict]) -> List[str]:
        mod, why = optional_module("importer", IMPORTER_ATTRS)
        if mod is None:
            return ["Import " + why]
        lines = []
        made = []
        prefix = (self.data or {}).get("prefix") or ""
        for e in entries:
            if not e.get("fbx_exists"):
                lines.append("%s: no FBX on disk" % e.get("asset"))
                continue
            # The take is named after the asset (a file exported by Unreal calls its take "Unreal Take").
            name = e["asset"].rsplit("/", 1)[-1]
            if prefix and name.startswith(prefix) and len(name) > len(prefix):
                name = name[len(prefix):]
            try:
                r = mod.import_fbx_as_take(e["fbx"], take_name=name)
            except Exception as ex:  # the contract says it never raises; a half-written module might
                lines.append("%s: import failed: %s" % (e["asset"], ex))
                continue
            lines.append(format_import(e["asset"], r))
            if getattr(r, "ok", False) and getattr(r, "take_name", ""):
                made.append((r.take_name, e["asset"]))
        self.reload()
        # An export of the new take must go back to the asset it came from, whatever folder its group has.
        linked = False
        for take, asset in made:
            row = self.rows.get(take)
            if row is not None and (row.asset or "").lower() != asset.lower():
                linked = self.link_asset(take, asset) is None or linked
        if linked:
            self.reload()
        return lines

    # MARK: First person

    def camera_status(self) -> str:
        mod, why = optional_module("camera", CAMERA_ATTRS)
        if mod is None:
            return "Camera control: " + why
        if self.error:
            return "Camera control: (no scene)"
        try:
            rig = mod.find_rig()
        except BridgeError as e:
            return "Camera control: %s" % e
        except Exception as e:
            return "Camera control: could not check: %s" % e
        if rig is None:
            return "Camera control: missing (no camera_CTRL in the scene)"
        missing = [k for k, v in rig.items() if v is None and k not in ("character", "ns", "aim")]  # aim box: optional
        return "Camera control: present" + (" (missing parts: %s)" % ", ".join(missing) if missing else "")

    def camera_needs(self) -> Tuple[str, List[str]]:
        """("missing" | "outdated" | "current" | "unknown", changes): what "Add / update camera control" would do, from
        ensure_camera_rig's dry run (no scene change). changes: the created / updated parts ("unknown": the reason)."""
        mod, why = optional_module("camera", CAMERA_ATTRS)
        if mod is None or self.error or not self.cfg:
            return "unknown", [why or self.error or "no project"]
        try:
            if mod.find_rig() is None:
                return "missing", []
            rep = mod.ensure_camera_rig(self.cfg.get("camera") or {}, dry_run=True)
        except TypeError:
            return "unknown", ["camera module has no dry run"]
        except BridgeError as e:
            return "unknown", [str(e)]
        except Exception as e:
            return "unknown", ["could not check: %s" % e]
        changes = ["create " + x for x in rep.get("created") or []] + ["update " + x for x in rep.get("updated") or []]
        return ("outdated" if changes else "current"), changes

    def ensure_camera(self) -> str:
        mod, why = optional_module("camera", CAMERA_ATTRS)
        if mod is None:
            return "Camera control " + why
        if not self.cfg:
            return "No project: %s" % self.error
        try:
            rep = mod.ensure_camera_rig(self.cfg.get("camera") or {})
        except BridgeError as e:
            return "Camera control not changed: %s" % e
        except Exception:
            return "Camera control failed: " + traceback.format_exc()
        parts = []
        for k in ("created", "updated"):
            if rep.get(k):
                parts.append("%s: %s" % (k, ", ".join(rep[k])))
        parts.append("unchanged: %d" % len(rep.get("unchanged") or []))
        return "Camera control done. " + "; ".join(parts)

    def make_twins(self, takes: List[str], amount: Optional[float] = None, rotation_amount: Optional[float] = None,
                   smooth_frames: Optional[int] = None, blend_back_frames: Optional[int] = None) -> List[str]:
        """One 1P twin per take. With camera.follow.rebase the twin is re-based to the camera (importer.make_rebased_twin,
        the numbers are the tab's; None = the config's), else a plain copy plus the head-follow bake (on_twin)."""
        mod, why = optional_module("importer", IMPORTER_ATTRS)
        if mod is None:
            return ["1P twin " + why]
        if not takes:
            return [NO_TARGET]
        lines = []
        fol = self.follow_config() or {}
        rebase = bool(fol.get("rebase")) and callable(getattr(mod, "make_rebased_twin", None))
        follow = bool(fol.get("on_twin")) and not rebase
        for t in takes:
            try:
                if rebase:
                    twin, msg = mod.make_rebased_twin(t, self.cfg, amount=amount, rotation_amount=rotation_amount,
                                                      smooth_frames=smooth_frames, blend_back_frames=blend_back_frames)
                else:
                    twin, msg = mod.make_twin(t, self.cfg)
                line = "%s -> %s%s" % (t, twin, (": " + msg) if msg else "")
            except BridgeError as e:
                lines.append("%s: %s" % (t, e))
                continue
            except Exception as e:
                lines.append("%s: failed: %s" % (t, e))
                continue
            if follow:
                # The twin stays whatever the bake does; its result is only appended.
                line += "; " + self._follow_one(twin)
            lines.append(line)
        self.reload()
        return lines

    def targets_for(self, kind: str, selected: Optional[List[str]]) -> Tuple[str, List[str]]:
        """Takes the First person tab works on: (source, names), source "selected" | "current" | "".
        kind "twin": the selection without first-person takes; "bake": the selection's first-person takes. When that
        leaves nothing, the current take if it fits. selected: scene take names chosen in Take Handler (ui.takeselect)."""
        if not self.cfg:
            return "", []
        suffix = self.cfg.get("pair_suffix") or "_1P"
        want_1p = kind == "bake"
        fits = lambda n: bool(n) and not is_header(n) and n.endswith(suffix) == want_1p  # noqa: E731
        names = [n for n in (selected or []) if fits(n)]
        if names:
            return "selected", names
        try:
            cur = FBSystem().CurrentTake.Name
        except Exception:
            cur = ""
        return ("current", [cur]) if fits(cur) else ("", [])

    def follow_config(self) -> Optional[dict]:
        """The project's camera.follow block, or None."""
        f = ((self.cfg or {}).get("camera") or {}).get("follow")
        return f if isinstance(f, dict) else None

    def _family_of(self, take: str) -> str:
        """Same decision as the export (batch.plan): the take's group family through cfg camera.families."""
        infos = parse_takes(scene_take_names(), self.cfg.get("pair_suffix", "_1P"))
        ti = next((i for i in infos if i.name == take), None)
        if ti is None:
            raise BridgeError("No take named '%s'" % take)
        return sf.family_for(self.data or {"groups": {}}, ti, self.cfg, infos)

    def _follow_one(self, take: str, **numbers) -> str:
        """One take's head-follow bake as text; never raises."""
        mod, why = optional_module("camera", CAMERA_ATTRS + ("bake_head_follow",))
        if mod is None:
            return "camera follow " + why
        try:
            if mod.find_rig() is None:
                return "no camera control in this scene, camera left at rest"
            return mod.bake_head_follow(take, self._family_of(take), self.cfg.get("camera") or {}, **numbers)
        except BridgeError as e:
            return "camera follow not baked: %s" % e
        except Exception as e:
            return "camera follow failed: %s" % e

    def bake_head_follow(self, takes: List[str], amount: float, rotation_amount: float, smooth_frames: int,
                         blend_back_frames: Optional[int] = None) -> List[str]:
        """Bake "camera follows the head" onto each selected first-person take with these numbers (fractions, frames;
        blend_back_frames None = the config's)."""
        if not self.cfg:
            return ["No project: %s" % self.error]
        if not takes:
            return [NO_TARGET]
        lines = []
        for t in takes:
            row = self.rows.get(t)
            if row is None or row.kind != "1P":
                lines.append("%s: not a first-person take" % t)
                continue
            numbers = dict(amount=amount, rotation_amount=rotation_amount, smooth_frames=smooth_frames)
            if blend_back_frames is not None:
                numbers["blend_back_frames"] = int(blend_back_frames)
            lines.append("%s: %s" % (t, self._follow_one(t, **numbers)))
        self.reload()
        return lines

    # MARK: Face

    def has_face_block(self) -> bool:
        return isinstance((self.cfg or {}).get("face"), dict)

    def _face(self):
        """(face module, None) or (None, [ResultLine]) saying why the face actions cannot run."""
        if not self.cfg:
            return None, [ResultLine("", False, "No project: %s" % self.error)]
        if not self.has_face_block():
            return None, [ResultLine("", False, NO_FACE_BLOCK)]
        mod, why = optional_module("face", FACE_ATTRS)
        if mod is None:
            return None, [ResultLine("", False, "Face " + why)]
        return mod, None

    def face_status(self) -> str:
        if not self.has_face_block():
            return NO_FACE_BLOCK
        mod, why = optional_module("face", FACE_ATTRS)
        if mod is None:
            return "Face " + why
        lines = list(mod.shapes_status(self.cfg))
        try:
            board = "present" if mod.find_face_rig() is not None else "not in this scene"
        except Exception as e:
            board = "could not check: %s" % e
        return "\n".join(lines + ["Board: " + board])

    def face_help(self) -> str:
        ctrl = "face_CTRL"
        mod, _why = optional_module("face_math", ("load_spec",))
        if mod is not None and self.has_face_block():
            try:
                ctrl = mod.load_spec(self.cfg)["board"].get("ctrl") or ctrl
            except Exception:
                pass
        return "Move the controls on the board next to the head. Fine detail: properties of %s." % ctrl

    def ensure_face(self) -> List[ResultLine]:
        mod, err = self._face()
        if mod is None:
            return err
        try:
            rep = mod.ensure_face_rig(self.cfg)
        except BridgeError as e:
            return [ResultLine("", False, "Face not changed: %s" % e)]
        except Exception:
            return [ResultLine("", False, "Face failed: " + traceback.format_exc())]
        warn = [l for k in ("shapes", "notes") for l in rep.get(k) or [] if l.startswith("WARNING")]
        out = [ResultLine("", not warn, "Face done: %d created, %d updated, %d unchanged" % (
            len(rep.get("created") or []), len(rep.get("updated") or []), len(rep.get("unchanged") or [])))]
        out += [ResultLine("", False, l) for l in warn]
        out += [ResultLine("", True, l) for l in rep.get("notes") or [] if not l.startswith("WARNING")]
        return out

    def reset_face_controls(self) -> List[ResultLine]:
        mod, err = self._face()
        if mod is None:
            return err
        try:
            changed = mod.reset_controls()
        except BridgeError as e:
            return [ResultLine("", False, str(e))]
        except Exception:
            return [ResultLine("", False, "Reset failed: " + traceback.format_exc())]
        if not changed:
            return [ResultLine("", True, "Every face control was already at 0 on this frame")]
        keyed = sum(1 for c in changed if c.endswith("(keyed)"))
        return [ResultLine("", True, "Reset %d face controls on this frame (%d of them keyed)" % (len(changed), keyed))]

    def select_face_controls(self) -> List[ResultLine]:
        mod, err = self._face()
        if mod is None:
            return err
        try:
            n = mod.select_controls()
        except BridgeError as e:
            return [ResultLine("", False, str(e))]
        except Exception:
            return [ResultLine("", False, "Select failed: " + traceback.format_exc())]
        return [ResultLine("", True, "Selected %d face controls" % n)]

    def remove_face(self) -> List[ResultLine]:
        mod, err = self._face()
        if mod is None:
            return err
        try:
            removed = mod.remove_face_rig()
        except Exception:
            return [ResultLine("", False, "Remove failed: " + traceback.format_exc())]
        if not removed:
            return [ResultLine("", True, "There is no face board in this scene")]
        return [ResultLine("", True, "Face board removed (%d objects); the shapes on the meshes stay" % len(removed))]


    # MARK: First-person view

    def has_view_block(self) -> bool:
        return isinstance(((self.cfg or {}).get("camera") or {}).get("view"), dict)

    def view_unavailable(self) -> Optional[str]:
        """Why the first-person view switch cannot run, or None."""
        if not self.cfg:
            return "No project: %s" % self.error
        if not self.has_view_block():
            return NO_VIEW_BLOCK
        mod, why = optional_module("view", VIEW_ATTRS)
        return None if mod is not None else "First-person view " + why

    def first_person_view_state(self) -> str:
        why = self.view_unavailable()
        if why:
            return "First-person view: " + why
        mod, _ = optional_module("view", VIEW_ATTRS)
        return "First-person view: " + mod.first_person_view_state(self.cfg)

    def set_first_person_view(self, on: bool) -> List[ResultLine]:
        why = self.view_unavailable()
        if why:
            return [ResultLine("", False, why)]
        mod, _ = optional_module("view", VIEW_ATTRS)
        try:
            lines = mod.set_first_person_view(self.cfg, bool(on))
        except BridgeError as e:
            return [ResultLine("", False, "First-person view not changed: %s" % e)]
        except Exception:
            return [ResultLine("", False, "First-person view failed: " + traceback.format_exc())]
        return [ResultLine("", not l.startswith("WARNING"), l) for l in lines]

    def look_through_unavailable(self) -> Optional[str]:
        """Why "See 1P view" cannot run, or None."""
        if not self.cfg:
            return "No project: %s" % self.error
        mod, why = optional_module("view", ("look_through_camera", "has_camera_rig"))
        if mod is None:
            return "First-person view " + why
        return None if mod.has_camera_rig() else "No camera control in this scene (add it above)"

    def look_through_camera(self) -> ResultLine:
        why = self.look_through_unavailable()
        if why:
            return ResultLine("", False, why)
        mod, _ = optional_module("view", ("look_through_camera",))
        try:
            text = mod.look_through_camera()
        except Exception as e:
            return ResultLine("", False, "Viewer not switched: %s" % e)
        return ResultLine("", text.startswith("Viewer: ") and "could not" not in text, text)


def game_folder_to_dir(cfg: dict, folder: str) -> str:
    """'/Game/A/B' -> '<content_dir_abs>/A/B' (the folder may not exist)."""
    root = cfg["game_root"].rstrip("/")
    rel = folder.strip().rstrip("/")[len(root):].strip("/") if folder and folder.startswith(root) else ""
    return pj.norm(os.path.join(cfg["content_dir_abs"], *[p for p in rel.split("/") if p]))


def dir_to_game_folder(cfg: dict, path: str) -> Optional[str]:
    """'<content_dir_abs>/A/B' -> '/Game/A/B'; None when the folder is not below Content."""
    base = os.path.normcase(os.path.abspath(cfg["content_dir_abs"]))
    full = os.path.normcase(os.path.abspath(path))
    if full == base:
        return cfg["game_root"].rstrip("/")
    if not full.startswith(base + os.sep):
        return None
    rel = os.path.abspath(path)[len(base) + 1:].replace("\\", "/")
    return cfg["game_root"].rstrip("/") + "/" + rel


IMPORT_MISMATCH_CM = 0.1  # above this an imported take is flagged as not matching its file


def format_import(asset: str, r) -> str:
    if not getattr(r, "ok", False):
        return "%s: import failed: %s" % (asset, getattr(r, "error", None) or getattr(r, "message", None) or "unknown error")
    text = "%s -> take %r, %s-%s" % (asset, getattr(r, "take_name", "?"), getattr(r, "start", "?"), getattr(r, "stop", "?"))
    worst = getattr(r, "worst_cm", None)
    if worst is not None:
        text += ", worst deviation %.3f cm" % worst
        if getattr(r, "worst_joint", None):
            text += " (%s)" % r.worst_joint
        if worst > IMPORT_MISMATCH_CM:
            text += "  WARNING: the take does NOT match the file there (a joint the rig drives itself?)"
    secs = getattr(r, "seconds", None)
    if secs:
        text += ", %.1f s" % secs
    msg = getattr(r, "message", None)
    if msg:
        text += "; " + msg
    return text
