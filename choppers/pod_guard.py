#!/usr/bin/env python3
"""Copied from drizzyaftermath/freefield choppers/pod_guard.py (itself from drizzyaftermath/choppers-pod
docker/bin/pod_guard.py), so Imagination Studio Pods stop the same way Choppers Pods do. Keep them in step. The only
changes are marked "FreeField:" / "Imagination:".
It reads the same settings file on the volume (/workspace/choppers/config/server.json), so the Auto-stop settings
you pick in the Choppers app apply to Imagination Studio Pods on that volume too.

Pod guard: stops the Pod when nothing has run for a while, or when it has been up too long, so a forgotten Pod
doesn't bill for hours. Runs as its own service in the image (services.sh "guard"), whether you use the Choppers app
or open ComfyUI directly. Stdlib only.

What counts as "something running" (any one keeps the Pod up):
  - ComfyUI has a job running or waiting in its queue
  - you clicked or typed in ComfyUI's page (the choppers_guard node reports it; an open tab alone doesn't count)
  - the Choppers app did something (a button, a split, a download, a backup...), not just checking status
  - the GPU is busy (any script or tool), or the Pod is downloading/uploading fast (e.g. models)
  - someone typed in a terminal (SSH or Jupyter)
  - "Keep running" was pressed (app, ComfyUI banner, or: pod_guard.py extend 60)

Settings (the app saves them in /workspace/choppers/config/server.json; template env vars are the fallback):
  idle_stop_minutes   CHOPPERS_IDLE_STOP_MINUTES   default 30, 0 = never stop for being idle
  max_runtime_hours   CHOPPERS_MAX_RUNTIME_HOURS   default 8, 0 = no cap
  idle_action         CHOPPERS_IDLE_ACTION         stop (default) or terminate
  CHOPPERS_GUARD=0 turns the guard off completely.
A warning goes to your phone (ntfy, the app's push-notification address) before the Pod is stopped.
Stop keeps the Pod and everything on its disks; the network volume is never touched either way.

  pod_guard.py            run the loop (services.sh starts it)
  pod_guard.py status     print what it sees now
  pod_guard.py extend 60  don't stop the Pod for the next 60 minutes
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CH = Path(os.environ.get("CHOPPERS_HOME", "/workspace/choppers"))
CONFIG = Path(os.environ.get("CHOPPERS_GUARD_CONFIG", str(CH / "config" / "server.json")))
RUN = Path(os.environ.get("CHOPPERS_RUN", "/run/choppers"))
STATE = RUN / "guard.json"            # what the guard sees, read by the app and the ComfyUI banner
KEEP = RUN / "guard_keep.json"        # {"until": ts}: "Keep running" button
APP_ACTIVITY = RUN / "activity.json"  # written by the Choppers server every 15 s: {"ts", "busy", "last_activity"}
COMFY_ACTIVITY = RUN / "comfy_activity"  # touched by the choppers_guard ComfyUI node on clicks/keys
PRESTOP_DONE = RUN / "prestop_done"   # the server writes the deadline id here after its last backup
COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
API = os.environ.get("RUNPOD_REST_URL", "https://api.runpod.io")

TICK = 20
GPU_BUSY_PERCENT = 20
NET_BUSY_BYTES_PER_S = 2_000_000
FINAL_SECONDS = 120          # the server's last backup runs in this window
PRESTOP_WAIT_MAX = 600       # wait at most this long past the deadline for that backup
DEFAULTS = {"idle_stop_minutes": 30, "max_runtime_hours": 8, "idle_action": "stop"}


# ------------------------------------------------------------------ settings

def read_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, p)


def settings() -> dict:
    cfg = read_json(CONFIG, {}) or {}
    env = {"idle_stop_minutes": "CHOPPERS_IDLE_STOP_MINUTES", "max_runtime_hours": "CHOPPERS_MAX_RUNTIME_HOURS",
           "idle_action": "CHOPPERS_IDLE_ACTION"}
    out = {}
    for k, var in env.items():
        v = cfg.get(k)
        if v is None or v == "":
            v = os.environ.get(var, "")
        if v is None or v == "":
            v = DEFAULTS[k]
        out[k] = v
    try:
        out["idle_stop_minutes"] = max(0, min(24 * 60, int(float(out["idle_stop_minutes"]))))
    except (TypeError, ValueError):
        out["idle_stop_minutes"] = DEFAULTS["idle_stop_minutes"]
    try:
        out["max_runtime_hours"] = max(0.0, min(168.0, float(out["max_runtime_hours"])))
    except (TypeError, ValueError):
        out["max_runtime_hours"] = DEFAULTS["max_runtime_hours"]
    if out["idle_action"] not in ("stop", "terminate"):
        out["idle_action"] = "stop"
    out["enabled"] = os.environ.get("CHOPPERS_GUARD", "1").strip().lower() not in ("0", "off", "false", "no")
    out["notify_url"] = cfg.get("notify_url") or os.environ.get("CHOPPERS_NOTIFY_URL", "")
    out["user_key"] = cfg.get("runpod_api_key", "")
    pod = os.environ.get("RUNPOD_POD_ID", "")
    # tapping the ping opens the phone app this Pod serves (same as the app's own pings)
    # FreeField: tapping the ping opens RunPod's Pod list (the Choppers app's address isn't on this Pod)
    # Imagination: the same for an Imagination Studio Pod
    if os.environ.get("CHOPPERS_GUARD_FOR") in ("freefield", "imagination"):
        out["click_url"] = "https://console.runpod.io/pods"
        return out
    out["click_url"] = cfg.get("notify_click_url") or (f"https://{pod}-7777.proxy.runpod.net/app/#pod" if pod
                                                       else "https://console.runpod.io/pods")
    return out


def keep_until() -> float:
    return float((read_json(KEEP, {}) or {}).get("until", 0) or 0)


def extend(minutes: float) -> float:
    """Don't stop the Pod for the next `minutes` (on top of an earlier "keep running")."""
    until = max(keep_until(), time.time() + max(1.0, min(24 * 60.0, float(minutes))) * 60)
    write_json(KEEP, {"until": until})
    return until


# ------------------------------------------------------------------ what the Pod is doing

def container_started() -> float:
    """When this Pod (container) started: PID 1's start time. Survives the guard restarting."""
    try:
        btime = next(int(l.split()[1]) for l in open("/proc/stat") if l.startswith("btime "))
        start_ticks = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
        return btime + start_ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        return time.time()


def comfy_queue() -> tuple[int, int] | None:
    try:
        with urllib.request.urlopen(COMFY_URL + "/queue", timeout=5) as r:
            q = json.loads(r.read())
        return len(q.get("queue_running") or []), len(q.get("queue_pending") or [])
    except Exception:
        return None


def studio_jobs() -> int:
    """Imagination: the studio's own jobs queued or running (its native voice/music engines don't use ComfyUI's
    queue). Asked on localhost with the studio's access key, as its own launcher does. 0 when it can't tell."""
    if os.environ.get("CHOPPERS_GUARD_FOR") != "imagination":
        return 0
    home = Path(os.environ.get("STUDIO_HOME", "/workspace/imagination/studio"))
    try:
        key = (home / "access-key").read_text(encoding="utf-8").strip()
        req = urllib.request.Request(f"http://127.0.0.1:{os.environ.get('PORT', '7870')}/api/jobs",
                                     headers={"X-Studio-Key": key})
        with urllib.request.urlopen(req, timeout=5) as r:
            listing = json.loads(r.read())
    except Exception:
        return 0
    jobs = listing if isinstance(listing, list) else (listing.get("jobs") or [])
    return sum(1 for j in jobs if isinstance(j, dict) and j.get("status") in ("queued", "running"))


def gpu_util() -> int:
    if not shutil.which("nvidia-smi"):
        return 0
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15).stdout
        return max((int(x.strip()) for x in out.split() if x.strip().isdigit()), default=0)
    except Exception:
        return 0


def net_bytes() -> int:
    total = 0
    try:
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            name, data = line.split(":", 1)
            if name.strip() == "lo":
                continue
            f = data.split()
            total += int(f[0]) + int(f[8])
    except Exception:
        pass
    return total


def terminal_input_at() -> float:
    """Last time anyone typed in (or a program printed to) an SSH or Jupyter terminal."""
    latest = 0.0
    try:
        for p in Path("/dev/pts").iterdir():
            if p.name.isdigit():
                st = p.stat()
                latest = max(latest, st.st_atime, st.st_mtime)
    except Exception:
        pass
    return latest


class Watcher:
    """Samples the signals each tick and remembers when the Pod last did something."""

    def __init__(self, now: float, started: float):
        self.started = started
        prev = read_json(STATE, {}) or {}
        # a restarted guard keeps its idle clock (same container only: /run is fresh in a new one)
        self.last_active = max(started, float(prev.get("last_active", 0) or 0)) if prev.get("started") == started \
            else started
        self.last_reason = prev.get("last_reason", "Pod started") if prev.get("started") == started else "Pod started"
        self._net = (now, net_bytes())

    def sample(self, now: float) -> list[str]:
        reasons = []
        q = comfy_queue()
        if q and (q[0] or q[1]):
            reasons.append(f"ComfyUI is working ({q[0]} running, {q[1]} waiting)")
        n = studio_jobs()   # Imagination
        if n:
            reasons.append(f"the studio has {n} job(s) going")
        app = read_json(APP_ACTIVITY, {}) or {}
        if app and now - float(app.get("ts", 0) or 0) < 90:
            if app.get("busy"):
                reasons.append("the Choppers app has work going")
            la = float(app.get("last_activity", 0) or 0)
            if la > self.last_active:
                self.mark(la, "you used the Choppers app")
        try:
            t = COMFY_ACTIVITY.stat().st_mtime
            if t > self.last_active:
                self.mark(t, "you used ComfyUI")
        except OSError:
            pass
        t = terminal_input_at()
        if t > self.last_active and t <= now + 5:
            self.mark(t, "terminal activity")
        util = gpu_util()
        if util >= GPU_BUSY_PERCENT:
            reasons.append(f"the GPU is busy ({util}%)")
        t0, b0 = self._net
        b1 = net_bytes()
        if now > t0 and (b1 - b0) / (now - t0) >= NET_BUSY_BYTES_PER_S:
            reasons.append(f"transferring {((b1 - b0) / (now - t0)) / 1e6:.0f} MB/s")
        self._net = (now, b1)
        ku = keep_until()
        if ku > now:
            reasons.append(f"Keep running until {time.strftime('%H:%M UTC', time.gmtime(ku))}")
        if reasons:
            self.mark(now, reasons[0])
        return reasons

    def mark(self, t: float, why: str):
        if t >= self.last_active:
            self.last_active, self.last_reason = t, why


# ------------------------------------------------------------------ the decision

def plan(now: float, started: float, last_active: float, cfg: dict, keep: float = 0.0) -> dict:
    """When (and why) the Pod will be stopped, given the settings. Pure, for tests."""
    out = {"enabled": cfg["enabled"], "idle_seconds": max(0, int(now - last_active)),
           "uptime_seconds": max(0, int(now - started)), "idle_limit_seconds": cfg["idle_stop_minutes"] * 60,
           "max_runtime_seconds": int(cfg["max_runtime_hours"] * 3600), "action": cfg["idle_action"],
           "deadline": None, "reason": "", "seconds_left": None, "phase": "off", "warn_seconds": 0}
    if not cfg["enabled"]:
        return out
    options = []
    if cfg["idle_stop_minutes"]:
        options.append((last_active + cfg["idle_stop_minutes"] * 60, "idle",
                        min(600, cfg["idle_stop_minutes"] * 60 // 3)))
    if cfg["max_runtime_hours"]:
        options.append((max(started + cfg["max_runtime_hours"] * 3600, keep), "max_runtime", 900))
    if not options:
        return out
    deadline, reason, warn = min(options)
    left = deadline - now
    out.update(deadline=deadline, reason=reason, seconds_left=max(0, int(left)), warn_seconds=warn,
               phase="stop" if left <= 0 else "final" if left <= FINAL_SECONDS else "warning" if left <= warn
               else "watching")
    return out


def hm(seconds: float) -> str:
    m = max(1, int(round(seconds / 60))) if seconds > 0 else 0
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min" if m % 60 else f"{m // 60} h"


def explain(p: dict) -> str:
    if p["reason"] == "idle":
        return f"nothing has run for {hm(p['idle_seconds'])}"
    return f"it has been up for {hm(p['uptime_seconds'])} (the limit is {hm(p['max_runtime_seconds'])})"


# ------------------------------------------------------------------ phone and RunPod

def notify(url: str, title: str, message: str, priority: str = "default", tags: str = "hourglass",
           click: str = "https://console.runpod.io/pods"):
    """Always sent (also with "only when something fails" on): this is about money."""
    if not url:
        return False
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST", headers={
        "Title": title, "Tags": tags, "Priority": priority, "Click": click})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status < 300
    except Exception as e:
        print("notify failed:", e, flush=True)
        return False


def _post(url: str, body: dict, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000).decode("utf-8", "replace")
    except Exception as e:
        return 0, str(e)


def stop_pod(action: str, user_key: str) -> tuple[bool, str]:
    """Asks RunPod to stop (or terminate) this Pod. Tries your saved key, then the key RunPod gives every Pod
    (RUNPOD_API_KEY), with RunPod's REST API, runpodctl and the GraphQL API. Returns (ok, what happened)."""
    pod = os.environ.get("RUNPOD_POD_ID", "")
    if not pod:
        return False, "RUNPOD_POD_ID isn't set (not on RunPod?)"
    keys = [k for k in dict.fromkeys([user_key, os.environ.get("RUNPOD_API_KEY", "")]) if k]
    tried = []
    for k in keys:
        code, text = _post(f"{API}/v2/pods/{pod}/action", {"action": action}, {"Authorization": f"Bearer {k}"})
        if code in (200, 204):
            return True, f"RunPod API: HTTP {code}"
        tried.append(f"REST HTTP {code} {text[:160]}")
    ctl = shutil.which("runpodctl")
    if ctl:
        variants = [["pod", "stop", pod], ["stop", "pod", pod]] if action == "stop" else \
            [["pod", "delete", pod], ["remove", "pod", pod]]
        for args in variants:
            try:
                r = subprocess.run([ctl, *args], capture_output=True, text=True, timeout=60)
                if r.returncode == 0:
                    return True, f"runpodctl {' '.join(args[:2])}"
                tried.append(f"runpodctl {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()[:160]}")
            except Exception as e:
                tried.append(f"runpodctl: {e}")
    mutation = "podStop" if action == "stop" else "podTerminate"
    for k in keys:
        q = {"query": f'mutation {{ {mutation}(input: {{podId: "{pod}"}}) {{ id }} }}'} if action == "stop" else \
            {"query": f'mutation {{ {mutation}(input: {{podId: "{pod}"}}) }}'}
        code, text = _post(f"{API}/graphql", q, {"Authorization": f"Bearer {k}"})
        if code == 200 and '"errors"' not in text:
            return True, "RunPod GraphQL API"
        tried.append(f"GraphQL HTTP {code} {text[:160]}")
    if not keys:
        tried.insert(0, "no RunPod API key (none saved in the app and RUNPOD_API_KEY is empty)")
    return False, "; ".join(tried)


# ------------------------------------------------------------------ the loop

def run():
    RUN.mkdir(parents=True, exist_ok=True)
    now = time.time()
    started = container_started()
    w = Watcher(now, started)
    warned_for = None
    last_attempt = last_fail_note = 0.0
    print(f"pod guard: watching (Pod started {time.strftime('%FT%TZ', time.gmtime(started))})", flush=True)
    while True:
        now = time.time()
        cfg = settings()
        reasons = w.sample(now) if cfg["enabled"] else []
        p = plan(now, started, w.last_active, cfg, keep_until())
        did = (read_json(STATE, {}) or {})
        state = {**p, "started": started, "last_active": w.last_active, "last_reason": w.last_reason,
                 "active_now": reasons, "updated": now, "stopping": did.get("stopping", False),
                 "last_error": did.get("last_error", ""), "deadline_id": None}
        if p["deadline"] is not None:
            state["deadline_id"] = f"{p['reason']}:{int(p['deadline'] // 60)}"
        if p["phase"] in ("watching", "off"):
            warned_for = None
            state.update(stopping=False, last_error="")

        if p["phase"] in ("warning", "final") and warned_for != p["reason"]:
            warned_for = p["reason"]
            verb = "stop" if p["action"] == "stop" else "terminate"
            notify(cfg["notify_url"], f"Pod will {verb} in {hm(p['seconds_left'])}",
                   f"The Pod will {verb} in {hm(p['seconds_left'])} because {explain(p)}. " +
                   ("Start something in the studio, or run `python3 /opt/choppers/pod_guard.py extend 60` in the Pod's "
                    "terminal, to keep it." if os.environ.get("CHOPPERS_GUARD_FOR") in ("freefield", "imagination") else
                    "Start something, or press Keep running in the Choppers app or on ComfyUI's page, to keep it."),
                   priority="high", tags="warning", click=cfg["click_url"])
            print(f"warned: {explain(p)}, {p['seconds_left']}s left", flush=True)

        if p["phase"] == "stop":
            # give the Choppers server time for its last backup if it's running one
            app = read_json(APP_ACTIVITY, {}) or {}
            server_alive = now - float(app.get("ts", 0) or 0) < 90
            done = PRESTOP_DONE.read_text().strip() if PRESTOP_DONE.exists() else ""
            if server_alive and done != state["deadline_id"] and now - p["deadline"] < PRESTOP_WAIT_MAX:
                state["phase"] = "final"
            elif now - last_attempt >= (300 if state["stopping"] else 120):
                # (an accepted stop ends this container within a minute or two; still here after 5 min = try again)
                last_attempt = now
                verb = "Stopping" if p["action"] == "stop" else "Terminating"
                print(f"{verb} the Pod: {explain(p)}", flush=True)
                if not state["stopping"]:
                    notify(cfg["notify_url"], f"{verb} the Pod",
                           f"{verb} the Pod because {explain(p)}. Your files and network volume are safe; "
                           "start it again on runpod.io or in the app.", tags="stop_sign")
                ok, how = stop_pod(p["action"], cfg["user_key"])
                print(("asked RunPod via " if ok else "could not stop: ") + how, flush=True)
                if ok:
                    state.update(stopping=True, last_error="")
                else:
                    state["last_error"] = how
                    if now - last_fail_note > 1800:
                        last_fail_note = now
                        notify(cfg["notify_url"], "Couldn't stop the Pod",
                               f"The Pod should {p['action']} ({explain(p)}) but RunPod refused: {how[:300]}. "
                               "It is still running and billing. Stop it on runpod.io.", priority="urgent",
                               tags="rotating_light")
        write_json(STATE, state)
        time.sleep(TICK)


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "run":
        run()
    elif cmd == "extend":
        until = extend(float(argv[2]) if len(argv) > 2 else 60)
        print("The Pod won't be stopped before", time.strftime("%H:%M UTC", time.gmtime(until)))
    elif cmd == "status":
        print(json.dumps(read_json(STATE, {}) or {"note": "the guard hasn't written anything yet"}, indent=1))
        print("settings:", json.dumps({k: v for k, v in settings().items() if k != "user_key"}))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
