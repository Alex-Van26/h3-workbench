#!/usr/bin/env python3
"""H3 片场 · P0 只读工作台.

本地只读看板：读取 projects/<id>/ 下的 MindFrame 目录与 h3_runner 产物，
不修改任何项目文件，不提交生成任务。

用法:
    /usr/bin/python3 workbench/server.py [--port 8199] [--host 127.0.0.1]

依赖: Python 3.9 标准库（与 h3_runner.py 相同的约束）。
"""

import argparse
import csv
import json
import mimetypes
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse, parse_qs, quote

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(os.environ.get("H3_WORKSPACE", HERE.parent)).resolve()
PROJECTS_DIR = WORKSPACE / "projects"
STATIC_DIR = HERE / "ui"

import p1  # P1 写入层：分镜编辑 / 出片 / 首帧绑定
import p2  # P2：审片回写 / 装配导出
import assets  # 资产库：项目文件 + 轻索引
import importer  # 分镜导入
import project_creator
import qwen_ctl
import recognize
import image_gen
import psnr_check
import clips  # 素材箱：片段索引 / 头尾帧 / 评分标签

FPS_DEFAULT = 24
SEGMENT_RE = re.compile(r"^(?P<shot>[A-Za-z0-9]+)-(?P<seg>[A-Za-z0-9]+)_seed(?P<seed>\d+)\.mp4$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MEDIA_EXT = {".mp4", ".webm", ".mov", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


# ---------------------------------------------------------------- helpers

def jdump(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load_project_dirs():
    out = []
    if not PROJECTS_DIR.is_dir():
        return out
    for p in sorted(PROJECTS_DIR.iterdir()):
        if not p.is_dir():
            continue
        meta = read_json(p / "00_Project" / "project.json", {}) or {}
        out.append({
            "id": p.name,
            "name": meta.get("project_name") or p.name,
            "status": meta.get("status") or "",
            "format": meta.get("format") or "",
            "has_meta": bool(meta),
            "mtime": p.stat().st_mtime,
        })
    return out


def project_dir(pid):
    if not PROJECT_ID_RE.match(pid or ""):
        return None
    p = (PROJECTS_DIR / pid).resolve()
    try:
        p.relative_to(PROJECTS_DIR.resolve())
    except ValueError:
        return None
    return p if p.is_dir() else None


def project_active(pdir):
    name = pdir.name
    out = []
    for rid in list(p1.RUNS.keys()):
        r = p1.get_run(rid)
        if r and r.get("project") == name and r.get("status") == "running":
            out.append("出片 %s" % (r.get("id") or ""))
    for a in p2.ASSEMBLIES.values():
        if a.get("project") == name and a.get("status") == "running":
            out.append("装配 %s" % (a.get("id") or ""))
    return out


def read_storyboard(pdir):
    path = pdir / "03_Storyboard" / "storyboard.csv"
    if not path.is_file():
        return []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return [{k: (v or "").strip() for k, v in r.items() if k} for r in rows]


def read_job_index(pdir):
    """job_index.csv -> {shot_id: [segment rows]}"""
    path = pdir / "07_H3_Jobs" / "job_index.csv"
    if not path.is_file():
        return {}
    out = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            sid = (r.get("shot_id") or "").strip()
            if sid:
                out.setdefault(sid, []).append({k: (v or "").strip() for k, v in r.items() if k})
    return out


def read_state_batches(pdir):
    """state_<batch>.json + manifest_<batch>.jsonl -> [{batch, jobs}]"""
    jobs_dir = pdir / "07_H3_Jobs"
    batches = []
    if not jobs_dir.is_dir():
        return batches
    for state in sorted(jobs_dir.glob("state_*.json")):
        batch = state.stem[len("state_"):]
        data = read_json(state, {}) or {}
        jobs = data.get("jobs") or {}
        manifest = {}
        mpath = jobs_dir / ("manifest_%s.jsonl" % batch)
        if mpath.is_file():
            for line in mpath.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                if m.get("job_id"):
                    manifest[m["job_id"]] = m
        rows = []
        for jid, j in jobs.items():
            m = manifest.get(jid, {})
            rows.append({
                "id": jid,
                "shot": jid.split("-")[0],
                "status": j.get("status") or "unknown",
                "prompt_id": j.get("prompt_id") or "",
                "seq": j.get("seq") or 0,
                "width": j.get("width"),
                "height": j.get("height"),
                "length": j.get("length"),
                "steps": j.get("steps"),
                "seed": j.get("seed"),
                "submitted_at": j.get("submitted_at") or "",
                "finished_at": j.get("finished_at") or "",
                "error": j.get("error") or "",
                "outputs": j.get("outputs") or [],
                "tokens": m.get("tokens"),
                "elapsed_s": m.get("elapsed_s"),
                "attempt": m.get("attempt"),
                "prompt": (j.get("prompt") or "")[:400],
            })
        rows.sort(key=lambda r: (r["seq"] or 0, r["id"]))
        batches.append({
            "batch": batch,
            "mtime": state.stat().st_mtime,
            "counts": count_by(rows, "status"),
            "jobs": rows,
        })
    batches.sort(key=lambda b: b["mtime"])
    return batches


def count_by(rows, key):
    out = {}
    for r in rows:
        k = r.get(key) or "unknown"
        out[k] = out.get(k, 0) + 1
    return out


# ------------------------------------------------------------ mp4 probing

def _read_probe(path, limit=4 * 1024 * 1024):
    size = os.path.getsize(path)
    chunks = []
    with open(path, "rb") as f:
        chunks.append(f.read(min(size, limit)))
        if size > limit * 2:
            f.seek(-limit, os.SEEK_END)
            chunks.append(f.read(limit))
    return b"".join(chunks)


def probe_mp4(path):
    """Return {duration, fps, width, height, audio} without external deps."""
    info = {"duration": None, "width": None, "height": None, "audio": None}
    try:
        buf = _read_probe(path)
    except Exception:
        return info

    i = buf.find(b"mvhd")
    if i > 0 and i + 24 <= len(buf):
        try:
            version = buf[i + 4]
            if version == 0:
                timescale = struct.unpack(">I", buf[i + 16:i + 20])[0]
                duration = struct.unpack(">I", buf[i + 20:i + 24])[0]
            else:
                timescale = struct.unpack(">I", buf[i + 24:i + 28])[0]
                duration = struct.unpack(">Q", buf[i + 28:i + 36])[0]
            if timescale:
                info["duration"] = round(duration / float(timescale), 3)
        except Exception:
            pass

    # tkhd width/height are 16.16 fixed point at the end of the box
    j = buf.find(b"tkhd")
    if j > 0:
        try:
            version = buf[j + 4]
            base = j + (80 if version == 0 else 92)
            if base + 8 <= len(buf):
                w = struct.unpack(">I", buf[base:base + 4])[0] >> 16
                h = struct.unpack(">I", buf[base + 4:base + 8])[0] >> 16
                if 0 < w < 10000 and 0 < h < 10000:
                    info["width"], info["height"] = w, h
        except Exception:
            pass

    info["audio"] = b"soun" in buf
    return info


def human_size(n):
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % n)
        n /= 1024.0
    return ""


def list_takes(pdir, batch=None):
    root = pdir / "08_H3_Raw_Output"
    out = []
    if not root.is_dir():
        return out
    dirs = [root / batch] if batch else [d for d in root.iterdir() if d.is_dir()]
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.mp4")):
            m = SEGMENT_RE.match(f.name)
            if not m:
                continue
            st = f.stat()
            info = probe_mp4(f)
            rel = f.relative_to(pdir).as_posix()
            out.append({
                "file": rel,
                "name": f.name,
                "batch": d.name,
                "shot": m.group("shot"),
                "segment": "%s-%s" % (m.group("shot"), m.group("seg")),
                "seed": int(m.group("seed")),
                "size": st.st_size,
                "mtime": st.st_mtime,
                "duration": info["duration"],
                "width": info["width"],
                "height": info["height"],
                "audio": info["audio"],
            })
    out.sort(key=lambda t: (t["shot"], t["segment"], t["mtime"]))
    return out


def find_logs(pdir):
    d = pdir / "07_H3_Jobs"
    if not d.is_dir():
        return []
    return [{"name": f.name, "size": f.stat().st_size, "mtime": f.stat().st_mtime}
            for f in sorted(d.glob("*.log"))]


def tail_text(path, lines=160, max_bytes=400000):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(-max_bytes, os.SEEK_END)
            data = f.read().decode("utf-8", "replace")
    except Exception as e:
        return "读取失败: %s" % e
    parts = data.splitlines()
    return "\n".join(parts[-lines:])


# ------------------------------------------------------------ environment

def http_json(url, timeout=1.5):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "h3-workbench/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace")), None
    except Exception as e:
        return None, str(e)


def env_status():
    out = {}

    def probe_comfy():
        data, err = http_json("http://127.0.0.1:8188/system_stats", 1.6)
        if data:
            sysd = data.get("system") or {}
            out["comfy"] = {"online": True, "version": sysd.get("comfyui_version") or "", "err": None}
        else:
            out["comfy"] = {"online": False, "version": "", "err": err}

    def probe_qwen():
        data, err = http_json("http://127.0.0.1:8080/health", 1.2)
        out["qwen"] = {"online": bool(data), "err": None if data else err}

    ts = [threading.Thread(target=probe_comfy), threading.Thread(target=probe_qwen)]
    for t in ts:
        t.daemon = True
        t.start()
    for t in ts:
        t.join(2.2)

    ps_dir = Path(os.path.expanduser("~/ComfyUI-Installs/ComfyUI/ComfyUI/custom_nodes/"
                                       "ComfyUI-MiniMaxH3-PrefixStream"))
    out["prefixstream"] = {"installed": ps_dir.is_dir()}

    try:
        du = shutil.disk_usage(str(WORKSPACE))
        out["disk"] = {"total": du.total, "used": du.used, "free": du.free}
    except Exception:
        out["disk"] = None

    out["mem"] = memory_status()
    out["workspace"] = str(WORKSPACE)
    out["time"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return out


def memory_status():
    try:
        total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"]).strip())
        vm = subprocess.check_output(["vm_stat"], text=True)
        page = 4096
        m = re.search(r"page size of (\d+) bytes", vm)
        if m:
            page = int(m.group(1))
        vals = {}
        for line in vm.splitlines():
            mm = re.match(r'"?([A-Za-z ]+)"?:\s+(\d+)\.?', line.strip())
            if mm:
                vals[mm.group(1).strip()] = int(mm.group(2))
        free = (vals.get("Pages free", 0) + vals.get("Pages inactive", 0)
                + vals.get("Pages speculative", 0))
        used = total - free * page
        return {"total": total, "used": max(0, used)}
    except Exception:
        return None


# ------------------------------------------------------------ HTTP handler

class Handler(BaseHTTPRequestHandler):
    server_version = "H3Workbench/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("H3_WB_QUIET"):
            return
        print("[wb] %s - %s" % (self.address_string(), fmt % args))

    # -- responses ---------------------------------------------------
    def send_json(self, obj, status=200):
        body = jdump(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status, msg):
        self.send_json({"error": msg}, status)

    def send_file(self, path, ctype=None):
        path = Path(path)
        if not path.is_file():
            self.send_error_json(404, "not found")
            return
        size = path.stat().st_size
        ctype = ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.end_headers()
                    return
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if ctype.startswith("text/html"):
            self.send_header("Cache-Control", "no-store")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -- routing -----------------------------------------------------
    def read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 40 * 1024 * 1024:
            return None
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        body = self.read_body()
        if body is None:
            return self.send_error_json(400, "invalid JSON body")

        if path == "/api/qwen/status":
            return self.send_json(qwen_ctl.status())

        if path == "/api/images/generate":
            pdir = project_dir((body or {}).get("project_id") or "")
            if not pdir:
                return self.send_error_json(404, "project not found")
            try:
                status, obj = image_gen.generate(pdir, body or {})
                return self.send_json(obj, status)
            except Exception as e:
                return self.send_error_json(500, "图片生成失败: %s" % e)

        if path == "/api/qwen/start":
            return self.send_json(qwen_ctl.start())
        if path == "/api/qwen/stop":
            return self.send_json(qwen_ctl.stop())

        if path == "/api/projects":
            try:
                status, obj = project_creator.create(body or {})
                return self.send_json(obj, status)
            except Exception as e:
                return self.send_error_json(400, "创建项目失败: %s" % e)

        m = re.match(r"^/api/projects/([^/]+)/(storyboard/save|storyboard/delete|storyboard/autobind|first-frame|last-frame|ref-slots|takes/verify|runs|review|assemble|enhance|clips/meta|clips/bind|rework/dismiss|rework/rerun|assets/upload|assets/bind|assets/comfy|assets/inbox|assets/commit|assets/recognize|assets/delete|import/preview|import/storyboard|delete)$", path)
        if m:
            pdir = project_dir(m.group(1))
            if not pdir:
                return self.send_error_json(404, "project not found")
            action = m.group(2)
            if action == "storyboard/save":
                status, obj = p1.save_storyboard(pdir, body)
            elif action == "first-frame":
                status, obj = p1.bind_first_frame(pdir, body)
            elif action == "last-frame":
                status, obj = p1.bind_last_frame(pdir, body)
            elif action == "ref-slots":
                status, obj = p1.set_ref_slots(pdir, body)
            elif action == "takes/verify":
                rel = (body.get("file") or "").strip()
                try:
                    target = (pdir / rel).resolve()
                    target.relative_to((pdir / "08_H3_Raw_Output").resolve())
                except Exception:
                    return self.send_error_json(400, "take 路径不合法")
                if not target.is_file():
                    return self.send_error_json(404, "take 不存在")
                return self.send_json(psnr_check.verify(str(target)))
            elif action == "review":
                status, obj = p2.review(pdir, body)
            elif action == "enhance":
                status, obj = p2.enhance_prompt(pdir, body)
            elif action == "clips/meta":
                obj = clips.set_meta(body.get("clip") or "", body.get("score"),
                                     body.get("tags"))
                status = 200
            elif action == "rework/dismiss":
                obj = clips.dismiss(body.get("clip") or "", body.get("reason") or "")
                status = 200
            elif action == "rework/rerun":
                clip = (body.get("clip") or "").strip()
                shot = (body.get("shot") or "").strip()
                if not shot:
                    return self.send_error_json(400, "shot 必填")
                batch = "rework_" + re.sub(r"[^A-Za-z0-9._-]", "_", shot)[:40]
                status, obj = p1.start_run(pdir, {
                    "scope": "shots", "shots": [shot], "reseed": True,
                    "batch": batch, "enhance": bool(body.get("enhance"))})
                if isinstance(obj, dict):
                    obj["clip"] = clip
            elif action == "clips/bind":
                clip = (body.get("clip") or "").strip()
                sid = (body.get("shot_id") or "").strip()
                if not clip or not sid:
                    return self.send_error_json(400, "clip / shot_id 必填")
                try:
                    rel = clips.bind_tail_as_first(pdir, clip, sid)
                except Exception as e:
                    return self.send_error_json(500, "尾帧提取失败: %s" % e)
                status, obj = p1.bind_first_frame(pdir, {"shot_id": sid, "path": rel})
                if isinstance(obj, dict):
                    obj["frame"] = rel
            elif action == "storyboard/autobind":
                busy = project_active(pdir)
                if busy:
                    return self.send_error_json(409, "项目正在运行，不能修改绑定：" + "；".join(busy))
                status, obj = importer.autobind(pdir, body.get("expected_mtime_ns"))
                return self.send_json(obj, status)
            elif action == "storyboard/delete":
                busy = project_active(pdir)
                if busy:
                    return self.send_error_json(409, "项目正在运行，不能删除镜头：" + "；".join(busy))
                status, obj = p1.delete_storyboard(pdir, body)
                return self.send_json(obj, status)
            elif action == "delete":
                busy = project_active(pdir)
                if busy:
                    return self.send_error_json(409, "项目正在运行，不能删除：" + "；".join(busy))
                name = pdir.name
                try:
                    shutil.rmtree(str(pdir))
                except Exception as e:
                    return self.send_error_json(500, "删除失败: %s" % e)
                return self.send_json({"ok": True, "deleted": name})
            elif action == "assets/delete":
                busy = project_active(pdir)
                if busy:
                    return self.send_error_json(409, "项目正在运行，不能删除资产：" + "；".join(busy))
                status, obj = assets.delete(pdir, body)
            elif action == "assets/recognize":
                status, obj = recognize.suggest(pdir, body)
            elif action == "assets/inbox":
                status, obj = assets.inbox_upload(pdir, body)
            elif action == "assets/commit":
                status, obj = assets.commit(pdir, body)
            elif action == "assets/upload":
                status, obj = assets.upload(pdir, body)
            elif action == "assets/bind":
                status, obj = assets.bind(pdir, body)
            elif action == "import/preview":
                try:
                    return self.send_json(importer.preview(pdir, body.get("data"), body.get("mode") or "merge"))
                except Exception as e:
                    return self.send_error_json(400, "解析失败: %s" % e)
            elif action == "import/storyboard":
                try:
                    status, obj = importer.apply(pdir, body.get("data"), body.get("mode") or "merge",
                                                 body.get("expected_mtime_ns"))
                    return self.send_json(obj, status)
                except Exception as e:
                    return self.send_error_json(400, "导入失败: %s" % e)
            elif action == "assets/comfy":
                name, err = assets.comfy_name(pdir, (body.get("asset_id") or "").strip())
                status, obj = (200, {"ok": True, "name": name}) if not err else (400, {"error": err})
            elif action == "assemble":
                status, obj = p2.start_assembly(pdir, body)
            else:
                status, obj = p1.start_run(pdir, body)
            return self.send_json(obj, status)

        m = re.match(r"^/api/runs/([A-Za-z0-9]+)/cancel$", path)
        if m:
            status, obj = p1.cancel_run(m.group(1))
            return self.send_json(obj, status)

        m = re.match(r"^/api/assemblies/([A-Za-z0-9]+)/cancel$", path)
        if m:
            status, obj = p2.cancel_assembly(m.group(1))
            return self.send_json(obj, status)

        m = re.match(r"^/api/assemblies/([A-Za-z0-9]+)/rerun$", path)
        if m:
            status, obj = p2.rerun_assembly(m.group(1))
            return self.send_json(obj, status)

        return self.send_error_json(404, "not found")

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self.send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        if path.startswith("/ui/"):
            rel = path[len("/ui/"):]
            target = (STATIC_DIR / rel).resolve()
            try:
                target.relative_to(STATIC_DIR.resolve())
            except ValueError:
                return self.send_error_json(403, "forbidden")
            return self.send_file(target)

        if path == "/api/qwen/status":
            return self.send_json(qwen_ctl.status())

        if path == "/api/projects":
            return self.send_json({"projects": load_project_dirs(), "workspace": str(WORKSPACE)})

        m = re.match(r"^/api/projects/([^/]+)(?:/(storyboard|queue|takes|logs))?$", path)
        if m:
            pid = m.group(1)
            section = m.group(2)
            pdir = project_dir(pid)
            if not pdir:
                return self.send_error_json(404, "project not found")
            if section is None:
                return self.send_json(project_detail(pdir))
            if section == "storyboard":
                return self.send_json(project_storyboard(pdir))
            if section == "queue":
                return self.send_json({"batches": read_state_batches(pdir)})
            if section == "takes":
                batch = (qs.get("batch") or [None])[0]
                return self.send_json({"takes": list_takes(pdir, batch)})
            if section == "logs":
                name = (qs.get("file") or [""])[0]
                lines = int((qs.get("lines") or ["160"])[0])
                logs = find_logs(pdir)
                if not name:
                    if not logs:
                        return self.send_error_json(404, "no logs")
                    name = logs[-1]["name"]
                if not re.match(r"^[A-Za-z0-9._-]+\.log$", name):
                    return self.send_error_json(400, "bad log name")
                lpath = pdir / "07_H3_Jobs" / name
                return self.send_json({"file": name, "logs": logs,
                                       "text": tail_text(lpath, max(20, min(lines, 2000)))})

        m = re.match(r"^/api/projects/([^/]+)/(plan|first-frames|assembly|batches|assets)$", path)
        if m:
            pdir = project_dir(m.group(1))
            if not pdir:
                return self.send_error_json(404, "project not found")
            if m.group(2) == "plan":
                try:
                    return self.send_json(p1.plan_payload(pdir))
                except Exception as e:
                    return self.send_error_json(500, "计划生成失败: %s" % e)
            if m.group(2) == "assembly":
                try:
                    return self.send_json(p2.assembly_plan(pdir))
                except Exception as e:
                    return self.send_error_json(500, "装配计划失败: %s" % e)
            if m.group(2) == "batches":
                try:
                    return self.send_json(p2.batch_matrix(pdir))
                except Exception as e:
                    return self.send_error_json(500, "批次读取失败: %s" % e)
            if m.group(2) == "assets":
                refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                try:
                    return self.send_json(assets.payload(pdir, refresh=refresh))
                except Exception as e:
                    return self.send_error_json(500, "资产库读取失败: %s" % e)
            return self.send_json({"frames": p1.list_first_frames(pdir)})

        m = re.match(r"^/api/projects/([^/]+)/rework$", path)
        if m:
            pdir = project_dir(m.group(1))
            if not pdir:
                return self.send_error_json(404, "project not found")
            try:
                th = int((qs.get("threshold") or ["2"])[0])
            except ValueError:
                th = 2
            data = clips.rework_queue(pdir, threshold=max(1, min(5, th)))
            clips.rework_csv(pdir, data["clips"])
            return self.send_json(data)

        m = re.match(r"^/api/projects/([^/]+)/clips$", path)
        if m:
            pdir = project_dir(m.group(1))
            if not pdir:
                return self.send_error_json(404, "project not found")
            try:
                return self.send_json(clips.scan(pdir))
            except Exception as e:
                return self.send_error_json(500, "素材箱读取失败: %s" % e)

        if path == "/api/runs":
            pid = (qs.get("project") or [None])[0]
            return self.send_json({"runs": p1.list_runs(pid)})

        m = re.match(r"^/api/projects/([^/]+)/subtitle-check$", path)
        if m:
            pdir = project_dir(m.group(1))
            if not pdir:
                return self.send_error_json(404, "project not found")
            f = (qs.get("file") or [None])[0]
            try:
                return self.send_json(p2.subtitle_check(pdir, f))
            except Exception as e:
                return self.send_error_json(500, "字幕检查失败: %s" % e)

        if path == "/api/assemblies":
            pid = (qs.get("project") or [None])[0]
            pdir = project_dir(pid) if pid else None
            return self.send_json({"jobs": p2.list_assemblies(pdir)})

        m = re.match(r"^/api/assemblies/([A-Za-z0-9]+)$", path)
        if m:
            job = p2.get_assembly(m.group(1))
            if not job:
                return self.send_error_json(404, "assembly not found")
            return self.send_json(job)

        m = re.match(r"^/api/runs/([A-Za-z0-9]+)$", path)
        if m:
            run = p1.get_run(m.group(1))
            if not run:
                return self.send_error_json(404, "run not found")
            return self.send_json(run)

        if path == "/api/env":
            return self.send_json(env_status())

        if path == "/media":
            pid = (qs.get("project") or [""])[0]
            rel = (qs.get("path") or [""])[0]
            pdir = project_dir(pid)
            if not pdir or not rel:
                return self.send_error_json(404, "not found")
            try:
                target = (pdir / rel).resolve()
                target.relative_to(pdir.resolve())
            except ValueError:
                return self.send_error_json(403, "forbidden")
            if target.suffix.lower() not in MEDIA_EXT:
                return self.send_error_json(403, "unsupported media type")
            return self.send_file(target)

        return self.send_error_json(404, "not found")


def dedupe_takes(takes):
    """同一 segment 多批次时保留最新一条（按 mtime）。"""
    best = {}
    for t in takes:
        cur = best.get(t["segment"])
        if cur is None or t["mtime"] > cur["mtime"]:
            best[t["segment"]] = t
    return list(best.values())


def project_detail(pdir):
    meta = read_json(pdir / "00_Project" / "project.json", {}) or {}
    rows = read_storyboard(pdir)
    takes = list_takes(pdir)
    jobs = read_job_index(pdir)
    shot_ids = {r.get("shot_id") for r in rows}
    takes_project = [t for t in takes if t["shot"] in shot_ids]
    uniq = dedupe_takes(takes_project)
    duration_actual = sum(t["duration"] or 0 for t in uniq)
    return {
        "id": pdir.name,
        "meta": meta,
        "counts": {
            "shots": len(rows),
            "takes": len(takes),
            "shots_with_takes": len({t["shot"] for t in takes_project}),
            "approved": sum(1 for r in rows if r.get("review_status") == "approved"),
        },
        "duration_actual": round(duration_actual, 3),
        "segments_done": len(uniq),
        "batches": [b["batch"] for b in read_state_batches(pdir)],
        "logs": find_logs(pdir),
        "segments": {k: len(v) for k, v in jobs.items()},
    }


def project_storyboard(pdir):
    meta = read_json(pdir / "00_Project" / "project.json", {}) or {}
    fps = int((meta.get("video") or {}).get("fps") or FPS_DEFAULT)
    rows = read_storyboard(pdir)
    jobs = read_job_index(pdir)
    takes = list_takes(pdir)
    by_shot = {}
    for t in takes:
        by_shot.setdefault(t["shot"], []).append(t)

    out = []
    for r in rows:
        sid = r.get("shot_id") or ""
        try:
            dur = float(r.get("duration_sec") or 0)
        except ValueError:
            dur = 0.0
        planned = int(round(dur * fps)) if dur else 0
        # 17k+5 grid (H3 requires length = 17k + 5)
        grid = 5
        if planned > 5:
            k = max(0, -(-(planned - 5) // 17))
            grid = 17 * k + 5
        segs = jobs.get(sid, [])
        seg_lengths = []
        for sg in segs:
            try:
                seg_lengths.append(int(sg.get("length") or 0))
            except ValueError:
                seg_lengths.append(0)
        frames_actual = sum(x for x in seg_lengths if x > 0)
        out.append({
            "shot_id": sid,
            "chapter": r.get("sequence_or_chapter") or "",
            "start": r.get("start_timecode") or "",
            "duration_sec": dur,
            "location": r.get("location") or "",
            "characters": r.get("characters") or "",
            "shot_size": r.get("shot_size") or "",
            "camera_angle": r.get("camera_angle") or "",
            "camera_move": r.get("camera_move") or "",
            "visual_action": r.get("visual_action") or "",
            "dialogue": r.get("dialogue_or_vo") or "",
            "sound": r.get("sound_cue") or "",
            "style": r.get("visual_style_notes") or "",
            "refs": r.get("reference_asset_ids") or "",
            "first_frame_required": r.get("first_frame_required") or "",
            "generation_method": r.get("generation_method") or "",
            "continuity_in": r.get("continuity_in") or "",
            "continuity_out": r.get("continuity_out") or "",
            "prompt_status": r.get("h3_prompt_status") or "",
            "review_status": r.get("review_status") or "",
            "h3_steps": r.get("h3_steps") or "",
            "h3_seed": r.get("h3_seed") or "",
            "h3_first_frame": r.get("h3_first_frame") or "",
            "h3_last_frame": r.get("h3_last_frame") or "",
            "h3_mode": r.get("h3_mode") or "",
            "reference_roles": r.get("reference_roles") or "",
            "h3_ref_audios": r.get("h3_ref_audios") or "",
            "h3_ref_videos": r.get("h3_ref_videos") or "",
            "h3_width": r.get("h3_width") or "",
            "h3_height": r.get("h3_height") or "",
            "notes": r.get("notes") or "",
            "planned_frames": planned,
            "grid_frames": grid,
            "frames_actual": frames_actual or None,
            "frames_breakdown": "+".join(str(x) for x in seg_lengths if x > 0),
            "segments": [{
                "id": s.get("segment_id") or "",
                "length": s.get("length") or "",
                "tokens": s.get("tokens") or "",
                "seed": s.get("seed") or "",
                "mode": s.get("mode") or "",
                "chain_from": s.get("chain_from") or "",
            } for s in segs],
            "takes": [{
                "segment": t["segment"],
                "batch": t["batch"],
                "file": t["file"],
                "duration": t["duration"],
                "seed": t["seed"],
                "audio": t["audio"],
                "size": t["size"],
            } for t in by_shot.get(sid, [])],
        })
    return {"fps": fps, "rows": out, "mtime_ns": str((pdir / "03_Storyboard" / "storyboard.csv").stat().st_mtime_ns),
            "batches": [b["batch"] for b in read_state_batches(pdir)]}


# ------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(description="H3 片场 · P0 只读工作台")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8199)
    args = ap.parse_args()

    if not PROJECTS_DIR.is_dir():
        raise SystemExit("找不到 projects 目录: %s" % PROJECTS_DIR)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print("H3 片场 P0 · http://%s:%d" % (args.host, args.port))
    print("workspace: %s" % WORKSPACE)
    print("只读模式：不会修改项目文件，也不会提交生成任务")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
