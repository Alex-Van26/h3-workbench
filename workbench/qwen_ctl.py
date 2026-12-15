"""Qwen VL 进程控制：按需启动/停止，避免与 H3 抢内存。"""

import subprocess
import threading
import time
import urllib.request

from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "qwen3vl-server.sh"
BASE = "http://127.0.0.1:8080"

STATE = {"state": "stopped", "error": None, "since": None, "output": ""}
LOCK = threading.Lock()


def probe(timeout=2):
    try:
        with urllib.request.urlopen(BASE + "/v1/models", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def model_id():
    try:
        import json
        with urllib.request.urlopen(BASE + "/v1/models", timeout=3) as r:
            data = json.load(r)
        items = data.get("data") or []
        return items[0].get("id") if items else None
    except Exception:
        return None


def status():
    running = probe()
    with LOCK:
        st = STATE["state"]
        if running and st in ("started", "starting", "stopped"):
            st = "running"
        if not running and st in ("running", "stopping"):
            st = "stopped"
        return {"running": running, "state": st, "error": STATE["error"],
                "since": STATE["since"], "model": model_id() if running else None}


def _run(args, next_state, fail_state):
    global STATE
    try:
        p = subprocess.run(["bash", str(SCRIPT)] + args, capture_output=True,
                           text=True, timeout=180)
        out = (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        out = str(e)
        p = None
    with LOCK:
        STATE["output"] = out[-800:]
    if args[0] == "start":
        ok = probe(timeout=3)
        with LOCK:
            STATE["state"] = "running" if ok else fail_state
            STATE["error"] = None if ok else (out.strip()[-300:] or "启动失败")
            STATE["since"] = time.strftime("%H:%M:%S") if ok else STATE["since"]
    else:
        with LOCK:
            STATE["state"] = "stopped" if not probe(timeout=1) else fail_state
            STATE["error"] = None if STATE["state"] == "stopped" else "停止失败"


def start():
    if probe():
        with LOCK:
            STATE["state"] = "running"
            STATE["error"] = None
            STATE["since"] = STATE["since"] or time.strftime("%H:%M:%S")
        return status()
    with LOCK:
        if STATE["state"] == "starting":
            return status()
        STATE["state"] = "starting"
        STATE["error"] = None
    threading.Thread(target=_run, args=(["start"], "running", "error"), daemon=True).start()
    return status()


def stop():
    with LOCK:
        if STATE["state"] == "stopping":
            return status()
        STATE["state"] = "stopping"
    threading.Thread(target=_run, args=(["stop"], "stopped", "error"), daemon=True).start()
    return status()
