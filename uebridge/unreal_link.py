"""Unreal link (plain Python + stdlib, no pyfbsdk): after an export, tell Unreal to import the queued clips.

Policy (`send`): an editor of this project that answers Python Remote Execution imports them; with no Unreal editor running at
all, a headless UnrealEditor-Cmd may import them; an editor that runs but does not answer is never bypassed (a second process
importing into an open project would leave the editor blind to the new files). The outcome per clip is read from the Unreal
side's `<exchange_dir>/import_log.json` after the run. Nothing here raises: every failure becomes a LinkResult with how="error".

Module-level functions are looked up at call time on purpose: tests replace them (find_editor, editor_processes, ...).
"""
import datetime
import importlib.util
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

ENV_ENGINE_DIR = "UEBRIDGE_ENGINE_DIR"
REMOTE_EXECUTION_REL = "Engine/Plugins/Experimental/PythonScriptPlugin/Content/Python/remote_execution.py"
EDITOR_EXE_REL = "Engine/Binaries/Win64/UnrealEditor-Cmd.exe"
EDITOR_PROCESS_NAMES = ("unrealeditor.exe", "unrealeditor-cmd.exe")
EDITOR_PROCESS_PREFIX = "unrealeditor-win64-"
HEADLESS_LOG = "headless_import.log"
LOG_FILE = "import_log.json"
POLL_S = 0.1
EDITOR_COMMAND_TIMEOUT_S = 600.0   # s a running editor may spend importing before MotionBuilder stops waiting
NO_REPORT = "Unreal reported nothing for this clip"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_rex_cache: Dict[str, object] = {}


@dataclass
class LinkResult:
    how: str                                    # "editor" / "headless" / "queued" / "off" / "error"
    ok: bool = False                            # every asset of the request imported
    message: str = ""
    per_asset: Dict[str, Tuple[bool, str]] = field(default_factory=dict)
    seconds: float = 0.0
    proc: Optional[object] = None               # a headless run started with wait=False and not finished yet
    since_utc: str = ""


# MARK: Small helpers

def utc_now() -> str:
    """Same format as project.utc_now and the Unreal side's uebridge_common.utc_now (seconds)."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text) -> Optional[datetime.datetime]:
    if not text:
        return None
    s = str(text).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def same_root(a: Optional[str], b: Optional[str]) -> bool:
    """Project roots compared case-, slash- and trailing-slash-insensitively."""
    def n(p):
        return str(p or "").strip().replace("\\", "/").rstrip("/").lower()
    return bool(n(a)) and n(a) == n(b)


def _package(asset: str) -> str:
    """'/Game/A/B.B' -> '/Game/A/B' (the log writes package paths)."""
    s = str(asset or "").strip()
    slash = s.rfind("/")
    dot = s.find(".", slash + 1)
    return s[:dot] if dot >= 0 else s


def unreal_cfg(cfg: dict) -> Optional[dict]:
    u = cfg.get("unreal")
    return u if isinstance(u, dict) else None


def import_script(cfg: dict) -> Optional[str]:
    u = unreal_cfg(cfg) or {}
    rel = u.get("import_script")
    if not rel:
        return None
    return os.path.abspath(os.path.join(cfg["root"], rel)).replace("\\", "/")


def exchange_dir(cfg: dict) -> str:
    return cfg.get("exchange_dir_abs") or os.path.join(cfg["root"], cfg.get("exchange_dir", ""))


def log_path(cfg: dict) -> str:
    return os.path.join(exchange_dir(cfg), LOG_FILE).replace("\\", "/")


def uproject(cfg: dict) -> Optional[str]:
    try:
        found = [f for f in os.listdir(cfg["root"]) if f.lower().endswith(".uproject")]
    except OSError:
        return None
    return os.path.join(cfg["root"], found[0]).replace("\\", "/") if len(found) == 1 else None


def _tail(text: str, lines: int = 6) -> str:
    rows = [r for r in (text or "").splitlines() if r.strip()]
    return " | ".join(rows[-lines:])


# MARK: Engine folder

def _reg_value(hive, key: str, name: str) -> Optional[str]:
    try:
        import winreg
        with winreg.OpenKey(hive, key) as k:
            value, _t = winreg.QueryValueEx(k, name)
            return str(value) if value else None
    except Exception:
        return None


def engine_dir(cfg: dict) -> Optional[str]:
    """The engine folder of the project: env UEBRIDGE_ENGINE_DIR, else the .uproject's EngineAssociation in the registry."""
    env = os.environ.get(ENV_ENGINE_DIR)
    if env:
        return env.replace("\\", "/").rstrip("/") if os.path.isdir(env) else None
    up = uproject(cfg)
    if not up:
        return None
    try:
        with open(up, "r", encoding="utf-8-sig") as f:
            assoc = (json.load(f) or {}).get("EngineAssociation") or ""
    except Exception:
        return None
    if not assoc:
        return None
    try:
        import winreg
    except ImportError:
        return None
    # A source / custom build: HKCU\Software\Epic Games\Unreal Engine\Builds, value name = the association.
    path = _reg_value(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds", assoc)
    if not path:
        # UNVERIFIED (read from documentation only, never run here): a launcher engine, association like "5.4".
        path = _reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine\%s" % assoc, "InstalledDirectory")
    if path and os.path.isdir(path):
        return path.replace("\\", "/").rstrip("/")
    return None


# MARK: Processes

def editor_processes() -> List[str]:
    """Names of running Unreal editor processes. Never raises (empty list on error)."""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=10, startupinfo=si,
                             creationflags=CREATE_NO_WINDOW).stdout
        text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
    except Exception:
        return []
    names = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('"'):
            continue
        name = line[1:].split('"', 1)[0]
        low = name.lower()
        if low in EDITOR_PROCESS_NAMES or (low.startswith(EDITOR_PROCESS_PREFIX) and low.endswith(".exe")):
            names.append(name)
    return names


# MARK: Remote execution (editor)

def _rex(cfg: dict):
    """The engine's remote_execution module loaded by path (cached per file), or None."""
    eng = engine_dir(cfg)
    if not eng:
        return None
    path = os.path.join(eng, REMOTE_EXECUTION_REL)
    if not os.path.isfile(path):
        return None
    key = os.path.normcase(os.path.abspath(path))
    mod = _rex_cache.get(key)
    if mod is None:
        spec = importlib.util.spec_from_file_location("uebridge_remote_execution", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _rex_cache[key] = mod
    return mod


def _discover(cfg: dict, timeout_s: float):
    """(session, node) with the session still running when a node was found; (None, None) otherwise."""
    rex = _rex(cfg)
    if rex is None:
        return None, None
    session = rex.RemoteExecution()
    try:
        session.start()
        deadline = time.time() + max(0.0, timeout_s)
        while True:
            for node in list(session.remote_nodes):
                if same_root(node.get("project_root"), cfg["root"]):
                    return session, node
            if time.time() >= deadline:
                break
            time.sleep(POLL_S)
    except Exception:
        pass
    try:
        session.stop()
    except Exception:
        pass
    return None, None


def find_editor(cfg: dict, timeout_s: float = 3.0) -> Optional[dict]:
    """The remote node dict of an editor whose project_root is this project's root, or None. Never raises."""
    try:
        session, node = _discover(cfg, timeout_s)
    except Exception:
        return None
    if session is not None:
        try:
            session.stop()
        except Exception:
            pass
    return node


def import_in_editor(cfg: dict, timeout_s: float = 3.0, assets: Optional[List[str]] = None,
                     since_utc: Optional[str] = None) -> LinkResult:
    """Run the project's import script inside the open editor of this project."""
    t0 = time.time()
    since = since_utc or utc_now()
    script = import_script(cfg)
    if not script or not os.path.isfile(script):
        return LinkResult("error", message="Import script not found: %s" % script, seconds=time.time() - t0)
    try:
        rex = _rex(cfg)
        if rex is None:
            return LinkResult("error", message="Unreal's engine folder (or its remote_execution.py) was not found",
                              seconds=time.time() - t0)
        session, node = _discover(cfg, timeout_s)
        if session is None:
            return LinkResult("error", message="The editor stopped answering", seconds=time.time() - t0)
        note = ""
        try:
            session.open_command_connection(node["node_id"])
            conn = getattr(session, "_command_connection", None)
            sock = getattr(conn, "_command_channel_socket", None)
            if sock is not None:
                # CRITICAL: the engine client blocks forever on recv; a timeout keeps MotionBuilder from hanging.
                sock.settimeout(EDITOR_COMMAND_TIMEOUT_S)
            command = "import runpy; runpy.run_path(%r, run_name='__main__')" % script
            res = session.run_command(command, unattended=True, exec_mode=rex.MODE_EXEC_FILE)
            if not res.get("success", False):
                out = "\n".join(str(e.get("output", "")) for e in (res.get("output") or []) if isinstance(e, dict))
                return LinkResult("error", message="The editor's import failed: %s %s" % (res.get("result"), _tail(out)),
                                  seconds=time.time() - t0, since_utc=since)
        except Exception as e:
            # The command may have run even when its reply was lost (the client's reader is fragile on large output):
            # the import log below decides per clip.
            note = " (no reply from the editor: %s)" % e
        finally:
            try:
                session.stop()
            except Exception:
                pass
        r = LinkResult("editor", seconds=time.time() - t0, since_utc=since)
        _fill(cfg, r, assets or [], since, "Imported in the open Unreal editor" + note)
        return r
    except Exception as e:
        return LinkResult("error", message="Editor import failed: %s" % e, seconds=time.time() - t0, since_utc=since)


# MARK: Headless

def headless_command(cfg: dict) -> List[str]:
    eng = engine_dir(cfg)
    if not eng:
        raise RuntimeError("Unreal's engine folder was not found (set %s or check the .uproject's EngineAssociation)"
                           % ENV_ENGINE_DIR)
    exe = os.path.join(eng, EDITOR_EXE_REL)
    if not os.path.isfile(exe):
        raise RuntimeError("No %s in %s" % (EDITOR_EXE_REL, eng))
    up = uproject(cfg)
    if not up:
        raise RuntimeError("No single .uproject file in %s" % cfg["root"])
    script = import_script(cfg)
    if not script or not os.path.isfile(script):
        raise RuntimeError("Import script not found: %s" % script)
    log = os.path.join(exchange_dir(cfg), HEADLESS_LOG).replace("\\", "/")
    return [exe.replace("\\", "/"), up, "-run=pythonscript", "-script=%s" % script, "-unattended", "-nullrhi", "-nosplash",
            "-NoLogTimes", "-abslog=%s" % log]


def start_headless(cfg: dict) -> subprocess.Popen:
    """Start UnrealEditor-Cmd for the import, no window. Raises RuntimeError / OSError on a bad setup."""
    cmd = headless_command(cfg)
    os.makedirs(exchange_dir(cfg), exist_ok=True)
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=CREATE_NO_WINDOW, cwd=cfg["root"])


def finish_headless(cfg: dict, proc, since_utc: str, assets: List[str], t0: Optional[float] = None) -> LinkResult:
    """Outcome of a headless run started by start_headless. A process still running is killed (timeout)."""
    t0 = t0 if t0 is not None else time.time()
    log = os.path.join(exchange_dir(cfg), HEADLESS_LOG).replace("\\", "/")
    try:
        code = proc.poll()
        if code is None:
            try:
                proc.kill()
                proc.wait(10)
            except Exception:
                pass
            return LinkResult("error", message="The background import took too long and was stopped; log %s" % log,
                              seconds=time.time() - t0, since_utc=since_utc)
        if code != 0:
            try:
                with open(log, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                text = ""
            return LinkResult("error", message="The background import failed (exit code %s): %s; log %s"
                              % (code, _tail(text), log), seconds=time.time() - t0, since_utc=since_utc)
        r = LinkResult("headless", seconds=time.time() - t0, since_utc=since_utc)
        _fill(cfg, r, assets, since_utc, "Imported by Unreal in the background")
        return r
    except Exception as e:
        return LinkResult("error", message="Background import failed: %s" % e, seconds=time.time() - t0, since_utc=since_utc)


def import_headless(cfg: dict, timeout_s: float = 300.0, assets: Optional[List[str]] = None,
                    since_utc: Optional[str] = None) -> LinkResult:
    t0 = time.time()
    since = since_utc or utc_now()
    try:
        proc = start_headless(cfg)
    except Exception as e:
        return LinkResult("error", message="Could not start Unreal in the background: %s" % e, seconds=time.time() - t0)
    try:
        proc.wait(timeout_s)
    except subprocess.TimeoutExpired:
        pass
    except Exception:
        pass
    return finish_headless(cfg, proc, since, assets or [], t0)


# MARK: Outcome per clip

def read_outcomes(cfg: dict, assets: List[str], since_utc: str) -> Dict[str, Tuple[bool, str]]:
    """{asset: (ok, error)} from import_log.json: the newest entry per asset not older than since_utc (seconds)."""
    since = parse_utc(since_utc)
    if since is not None:
        since = since.replace(microsecond=0)   # the log writes whole seconds
    entries = []
    try:
        with open(log_path(cfg), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            entries = [e for e in data["entries"] if isinstance(e, dict)]
    except Exception:
        entries = []
    out = {}
    for asset in assets:
        key = _package(asset).lower()
        best, best_t = None, None
        for e in entries:
            if _package(e.get("asset")).lower() != key:
                continue
            t = parse_utc(e.get("imported_utc"))
            if t is None or (since is not None and t < since):
                continue
            if best_t is None or t >= best_t:   # equal times: the later entry in the file is the newer one
                best, best_t = e, t
        if best is None:
            out[asset] = (False, NO_REPORT)
        elif best.get("ok"):
            out[asset] = (True, "")
        else:
            out[asset] = (False, str(best.get("error") or "failed"))
    return out


def _fill(cfg: dict, r: LinkResult, assets: List[str], since_utc: str, done_text: str) -> None:
    r.per_asset = read_outcomes(cfg, assets, since_utc)
    bad = [a for a, (ok, _e) in r.per_asset.items() if not ok]
    r.ok = not bad
    if not bad:
        r.message = "%s: %d clip(s), %.1f s" % (done_text, len(assets), r.seconds)
    else:
        r.message = "%s: %d of %d clip(s) failed; Unreal's log: %s" % (done_text, len(bad), len(assets), log_path(cfg))


# MARK: Policy

def send(cfg: dict, assets: List[str], allow_headless: bool, editor_timeout_s: float = 3.0, wait: bool = True) -> LinkResult:
    """Tell Unreal to import the queued `assets` (see the module doc for the order). Never raises.

    wait=False: a headless run is only started; the result carries `proc` and `since_utc` for finish_headless (the window
    polls instead of blocking)."""
    t0 = time.time()
    since = utc_now()
    try:
        u = unreal_cfg(cfg)
        if u is None:
            return LinkResult("off", message="This project has no unreal block in its config; the clips wait in the import queue")
        script = import_script(cfg)
        if not script or not os.path.isfile(script):
            return LinkResult("error", message="The config's unreal.import_script was not found: %s" % script)
        if find_editor(cfg, editor_timeout_s) is not None:
            r = import_in_editor(cfg, editor_timeout_s, assets, since)
        elif not editor_processes():
            if not allow_headless:
                return LinkResult("queued", message="Unreal is closed; the clips wait in the import queue",
                                  seconds=time.time() - t0)
            if not wait:
                try:
                    proc = start_headless(cfg)
                except Exception as e:
                    return LinkResult("error", message="Could not start Unreal in the background: %s" % e,
                                      seconds=time.time() - t0)
                return LinkResult("headless", message="Importing in the background...", proc=proc, since_utc=since)
            r = import_headless(cfg, assets=assets, since_utc=since)
        else:
            rel = (u.get("import_script") or "").replace("\\", "/")
            msg = ("An Unreal editor is running but did not answer. The clips wait in the import queue: run %s in the editor "
                   "(Tools > Execute Python Script)." % rel)
            hint = u.get("listen_hint")
            if hint:
                msg += " " + str(hint)
            return LinkResult("queued", message=msg, seconds=time.time() - t0)
        r.seconds = time.time() - t0
        return r
    except Exception as e:
        return LinkResult("error", message="Sending to Unreal failed: %s" % e, seconds=time.time() - t0)
