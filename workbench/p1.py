"""H3 片场 · P1 写入层（分镜编辑 / 守卫 / 出片 / 首帧绑定）。

被 server.py 以只读之外的路由调用；所有写入都限定在 projects/<id>/ 内，
采用「临时文件 + os.replace」原子替换，并在写前做 mtime 冲突检查。
"""

import csv
import glob
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = Path(os.environ.get("H3_WORKSPACE", HERE.parent)).resolve()
PROJECTS = WORKSPACE / "projects"

if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

import h3_core          # noqa: E402
import h3_project       # noqa: E402

PY = "/usr/bin/python3"
RUNNER = str(WORKSPACE / "h3_runner.py")
PROJECT_RUNNER = str(WORKSPACE / "h3_project.py")

EDITABLE = [
    "visual_action", "dialogue_or_vo", "sound_cue", "duration_sec",
    "shot_size", "camera_angle", "camera_move", "location", "characters",
    "expression_emotion", "visual_style_notes", "reference_asset_ids",
    "notes", "h3_prompt_status", "review_status", "h3_steps", "h3_seed", "h3_width",
    "h3_height", "first_frame_required", "generation_method", "h3_first_frame",
    "h3_ref_audios", "h3_ref_videos", "h3_last_frame", "reference_roles", "h3_mode",
]
STATUS_OK = {"", "approved", "pending", "draft", "ng", "ready"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}

WRITE_LOCK = threading.Lock()
RUN_LOCK = threading.Lock()
RUNS = {}
RUN_QUEUE = []
MAX_QUEUE = 20
RUN_STORE = HERE / "runs.json"
PROC = {"popen": None, "run_id": None}


def _persist():
    """把运行记录落盘，重启后还能看到最近一批。"""
    try:
        items = list(RUNS.values())
        tmp = str(RUN_STORE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, str(RUN_STORE))
    except Exception:
        pass


def _infer_status(project, batch):
    st = PROJECTS / project / "07_H3_Jobs" / ("state_%s.json" % batch)
    try:
        data = json.loads(st.read_text(encoding="utf-8"))
        statuses = [j.get("status") for j in (data.get("jobs") or {}).values()]
    except Exception:
        return "interrupted"
    if not statuses:
        return "interrupted"
    if all(x == "done" for x in statuses):
        return "done"
    if any(x == "failed" for x in statuses):
        return "failed"
    return "interrupted"


def _load():
    try:
        items = json.loads(RUN_STORE.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(items, list):
        return
    for r in items:
        if not isinstance(r, dict) or "id" not in r:
            continue
        if r.get("status") == "running":
            r["status"] = _infer_status(r.get("project", ""), r.get("batch", ""))
            r["finished"] = r.get("finished") or time.strftime("%Y-%m-%dT%H:%M:%S")
            r["exit_code"] = r.get("exit_code")
        r.pop("log_tail", None)
        RUNS[r["id"]] = r


_load()


# ---------------------------------------------------------------- helpers

def _json(obj, status=200):
    return status, obj


def storyboard_path(pdir):
    return Path(pdir) / "03_Storyboard" / "storyboard.csv"


def read_table(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        raise ValueError("storyboard.csv 为空")
    return rows[0], rows[1:]


def write_table_atomic(path, header, body):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(body)
    try:
        shutil.copy2(path, str(path) + ".bak")
    except Exception:
        pass
    os.replace(tmp, path)


def shot_summary(plan, sid):
    segs = [r for r in plan.get("index", []) if r.get("shot_id") == sid]
    return {
        "shot_id": sid,
        "segments": segs,
        "count": len(segs),
        "tokens": sum(int(r.get("tokens") or 0) for r in segs),
        "frames": sum(int(r.get("length") or 0) for r in segs),
        "seconds": round(sum(float(r.get("clip_seconds") or 0) for r in segs), 2),
        "problems": [p for p in plan.get("problems", []) if p.startswith(sid)],
        "warnings": [w for w in plan.get("warnings", []) if w.startswith(sid)],
    }


def build_plan(pid_dir):
    return h3_project.build_plan(str(pid_dir))


def plan_payload(pdir):
    plan = build_plan(pdir)
    shots = {}
    for row in plan.get("index", []):
        shots.setdefault(row["shot_id"], row["shot_id"])
    return {
        "fps": plan.get("fps"),
        "material_mode": plan.get("material_mode"),
        "jobs": plan.get("jobs", []),
        "index": plan.get("index", []),
        "problems": plan.get("problems", []),
        "warnings": plan.get("warnings", []),
        "shots": {sid: shot_summary(plan, sid) for sid in shots},
    }


# ---------------------------------------------------------------- storyboard write

def save_storyboard(pdir, body):
    sid = (body.get("shot_id") or "").strip()
    fields = body.get("fields") or {}
    expected = body.get("expected_mtime_ns")
    if not sid:
        return _json({"error": "shot_id is required"}, 400)
    if not isinstance(fields, dict) or not fields:
        return _json({"error": "fields is required"}, 400)
    bad = [k for k in fields if k not in EDITABLE]
    if bad:
        return _json({"error": "不可编辑字段: %s" % ", ".join(bad)}, 400)

    path = storyboard_path(pdir)
    if not path.is_file():
        return _json({"error": "storyboard.csv not found"}, 404)

    with WRITE_LOCK:
        st = path.stat()
        if expected is not None and int(expected) != int(st.st_mtime_ns):
            _h, body_rows = read_table(path)
            idx = _find_shot(_h, body_rows, sid)
            return _json({"error": "文件已被其他程序修改，请刷新后重试",
                          "conflict": True,
                          "mtime_ns": str(st.st_mtime_ns),
                          "row": _row_obj(_h, body_rows[idx]) if idx is not None else None}, 409)

        header, rows = read_table(path)
        idx = _find_shot(header, rows, sid)
        if idx is None:
            return _json({"error": "镜头不存在: %s" % sid}, 404)

        # validate before touching anything
        err = _validate(fields)
        if err:
            return _json({"error": err}, 400)

        for k, v in fields.items():
            if k not in header:
                header.append(k)
                for r in rows:
                    r.append("")
            col = header.index(k)
            rows[idx][col] = "" if v is None else str(v).strip()

        write_table_atomic(path, header, rows)
        new_st = path.stat()
        row = _row_obj(header, rows[idx])
        plan = plan_payload(pdir)
        return _json({"ok": True, "mtime_ns": str(new_st.st_mtime_ns), "row": row,
                      "shot": shot_summary(plan, sid)}, 200)

def delete_storyboard(pdir, body):
    ids = body.get("shot_ids")
    if not isinstance(ids, list):
        ids = [body.get("shot_id") or ""]
    ids = [str(x).strip() for x in ids if str(x).strip()]
    if not ids:
        return _json({"error": "shot_id / shot_ids is required"}, 400)
    expected = body.get("expected_mtime_ns")
    path = storyboard_path(pdir)
    if not path.is_file():
        return _json({"error": "storyboard.csv not found"}, 404)
    with WRITE_LOCK:
        st = path.stat()
        if expected is not None and int(expected) != int(st.st_mtime_ns):
            return _json({"error": "文件已被其他程序修改，请刷新后重试",
                          "conflict": True, "mtime_ns": str(st.st_mtime_ns)}, 409)
        header, rows = read_table(path)
        found = []
        missing = []
        for sid in ids:
            idx = _find_shot(header, rows, sid)
            if idx is None:
                missing.append(sid)
            else:
                found.append(idx)
        if not found:
            return _json({"error": "镜头不存在: %s" % ", ".join(ids)}, 404)
        for idx in sorted(set(found), reverse=True):
            rows.pop(idx)
        write_table_atomic(path, header, rows)
        new_st = path.stat()
        return _json({"ok": True, "deleted": ids, "missing": missing,
                      "remaining": len(rows), "mtime_ns": str(new_st.st_mtime_ns)}, 200)


def _find_shot(header, rows, sid):
    try:
        col = header.index("shot_id")
    except ValueError:
        return None
    for i, r in enumerate(rows):
        if len(r) > col and r[col].strip() == sid:
            return i
    return None


def _row_obj(header, row):
    return {h: (row[i] if i < len(row) else "") for i, h in enumerate(header)}


def _validate(fields):
    if "visual_action" in fields and len(str(fields.get("visual_action") or "")) > 7000:
        return "visual_action 超过 7000 字符（H3 提示词上限）"
    if "duration_sec" in fields:
        try:
            d = float(fields["duration_sec"])
        except (TypeError, ValueError):
            return "duration_sec 必须是数字"
        if not (0.1 <= d <= 600):
            return "duration_sec 需在 0.1–600 秒之间"
    if "h3_steps" in fields and str(fields["h3_steps"]).strip():
        try:
            s = int(fields["h3_steps"])
        except ValueError:
            return "h3_steps 必须是整数"
        if not (1 <= s <= 8):
            return "h3_steps 需在 1–8 之间"
    for k in ("h3_width", "h3_height"):
        if k in fields and str(fields[k]).strip():
            try:
                v = int(fields[k])
            except ValueError:
                return "%s 必须是整数" % k
            if v % 32 or not (64 <= v <= 4096):
                return "%s 需为 32 的倍数且在 64–4096 之间" % k
    if "h3_prompt_status" in fields:
        s = str(fields["h3_prompt_status"]).strip().lower()
        if s not in STATUS_OK:
            return "h3_prompt_status 只能是 approved/pending/draft/ng/ready"
    if "h3_seed" in fields and str(fields["h3_seed"]).strip():
        try:
            int(fields["h3_seed"])
        except ValueError:
            return "h3_seed 必须是整数"
    return None


# ---------------------------------------------------------------- first frames

def list_first_frames(pdir):
    d = Path(pdir) / "06_First_Frames"
    out = []
    if d.is_dir():
        for f in sorted(d.iterdir()):
            if f.is_file() and f.suffix.lower() in IMG_EXT:
                st = f.stat()
                out.append({"name": f.name,
                            "rel": f.relative_to(pdir).as_posix(),
                            "size": st.st_size, "mtime": st.st_mtime})
    return out


def bind_first_frame(pdir, body):
    return bind_frame(pdir, body, "first")


def bind_last_frame(pdir, body):
    return bind_frame(pdir, body, "last")


def bind_frame(pdir, body, kind="first"):
    sid = (body.get("shot_id") or "").strip()
    rel = body.get("path")
    expected = body.get("expected_mtime_ns")
    if not sid:
        return _json({"error": "shot_id is required"}, 400)

    fields = {}
    key = "h3_first_frame" if kind == "first" else "h3_last_frame"
    if rel:
        target = (Path(pdir) / rel).resolve()
        try:
            target.relative_to((Path(pdir) / "06_First_Frames").resolve())
        except ValueError:
            return _json({"error": "帧图必须是 06_First_Frames 下的图片"}, 400)
        if not target.is_file():
            return _json({"error": "图片不存在: %s" % rel}, 404)
        fields = {key: target.relative_to(Path(pdir)).as_posix()}
        if kind == "first":
            fields["first_frame_required"] = "yes"
            fields["generation_method"] = "h3_i2v"
    else:
        fields = {key: ""}
        if kind == "first":
            fields.update({"first_frame_required": "no"})

    body2 = {"shot_id": sid, "fields": fields,
             "expected_mtime_ns": expected}
    return save_storyboard(pdir, body2)


def set_ref_slots(pdir, body):
    meta_path = Path(pdir) / "00_Project" / "project.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return _json({"error": "project.json 不可读"}, 500)
    video = meta.setdefault("video", {})
    if body.get("clear"):
        video.pop("ref_slots", None)
    else:
        sid = (body.get("shot_id") or "").strip()
        if not sid:
            return _json({"error": "shot_id is required"}, 400)
        _, rows = h3_project.load_storyboard(str(pdir))
        row = next((r for r in rows if (r.get("shot_id") or "").strip() == sid), None)
        if not row:
            return _json({"error": "镜头不存在: %s" % sid}, 404)
        raw = (row.get("reference_asset_ids") or row.get("h3_refs") or "").strip()
        slots = [x.strip() for x in raw.replace("；", ";").split(";") if x.strip()]
        if not slots:
            return _json({"error": "这个镜头没有参考图，无法锁定图槽"}, 400)
        video["ref_slots"] = slots
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, meta_path)
    return _json({"ok": True, "ref_slots": video.get("ref_slots") or []})


# ---------------------------------------------------------------- runs

def _active_run():
    with RUN_LOCK:
        for rid, r in RUNS.items():
            if r.get("status") == "running":
                p = PROC.get("popen")
                if p is not None and p.poll() is None:
                    return r
                # process gone but watcher not finished: give it a moment
                if r.get("pid") and _pid_alive(r["pid"]):
                    return r
    return None


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _log_tail(path, lines=120):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.readlines()
        return "".join(data[-lines:])
    except Exception:
        return ""


def start_run(pdir, body):
    scope = (body.get("scope") or "shots").strip()
    if scope not in ("shots", "selected", "all", "smoke"):
        return _json({"error": "scope 只能是 shots / selected / all / smoke"}, 400)
    batch = re.sub(r"[^A-Za-z0-9._-]", "_", (body.get("batch") or "").strip())
    if not batch:
        batch = "ui_" + time.strftime("%Y%m%d_%H%M%S")
    if len(batch) > 48:
        return _json({"error": "batch 名字过长（≤48）"}, 400)

    active = _active_run()
    if active:
        with RUN_LOCK:
            if len(RUN_QUEUE) >= MAX_QUEUE:
                return _json({"error": "排队已满（%d）" % MAX_QUEUE, "run": active}, 429)
            RUN_QUEUE.append({"pdir": str(pdir), "body": body})
            pos = len(RUN_QUEUE)
        return _json({"ok": True, "queued": True, "position": pos, "run": active}, 202)

    shots = [str(s).strip() for s in (body.get("shots") or []) if str(s).strip()]
    enhance = bool(body.get("enhance"))
    no_start = bool(body.get("no_start"))
    jobs_dir = Path(pdir) / "07_H3_Jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)

    if scope == "all":
        cmd = [PY, PROJECT_RUNNER, "run", str(pdir), "--batch", batch, "--cooldown", "5"]
        if enhance:
            cmd.append("--enhance")
        if no_start:
            cmd.append("--no-start")
        count = None
    else:
        if scope in ("shots", "selected"):
            if not shots:
                return _json({"error": "请先选择镜头"}, 400)
            plan = build_plan(pdir)
            sel = set(shots)
            # 镜头 ID 可能自带连字符（如 EP15-S01），按“段 ID = 镜头 ID + -字母”匹配
            jobs = [j for j in plan["jobs"]
                    if j["id"] in sel or any(j["id"].startswith(s + "-") for s in sel)]
            problems = [p for p in plan["problems"] if p.split(" ")[0] in sel]
            if not jobs:
                return _json({"error": "没有可提交的任务：%s" % ("；".join(problems) or "所选镜头未生成任务")}, 400)
        else:
            smoke = body.get("smoke") or {}
            prompt = (smoke.get("prompt") or "").strip()
            if not prompt:
                return _json({"error": "冒烟任务需要 prompt"}, 400)
            try:
                w = int(smoke.get("width") or 480)
                h = int(smoke.get("height") or 288)
                length = int(smoke.get("length") or 22)
                steps = int(smoke.get("steps") or 6)
            except ValueError:
                return _json({"error": "冒烟参数必须是整数"}, 400)
            if w % 32 or h % 32:
                return _json({"error": "冒烟宽高需为 32 的倍数"}, 400)
            length = int(h3_core.snap_length(length))
            if length > int(h3_core.max_frames(w, h)):
                return _json({"error": "冒烟帧数超过该分辨率的单段上限"}, 400)
            jobs = [{
                "id": "SMOKE-A", "prompt": prompt, "width": w, "height": h,
                "length": length, "steps": max(1, min(8, steps)),
                "seed": int(smoke.get("seed") or 20261128),
                "prefix": "h3_smoke",
            }]
        if body.get("reseed"):
            # 返工：整条镜头的分段统一换新 seed
            for j in jobs:
                j["seed"] = random.randint(1, 2 ** 31 - 1)
        count = len(jobs)
        job_file = jobs_dir / ("jobs_%s.jsonl" % batch)
        with open(job_file, "w", encoding="utf-8") as f:
            for j in jobs:
                f.write(json.dumps(j, ensure_ascii=False) + "\n")
        cmd = [PY, RUNNER, "--jobs", str(job_file),
               "--out", str(Path(pdir) / "08_H3_Raw_Output"),
               "--batch", batch, "--naming", "id_seed", "--cooldown", "5"]
        if enhance:
            cmd.append("--enhance")
        if no_start:
            cmd.append("--no-start")

    try:
        timeout_s = int(body.get("timeout_s") or 0)
    except (TypeError, ValueError):
        timeout_s = 0
    if timeout_s > 0:
        cmd += ["--timeout", str(timeout_s)]

    log_path = jobs_dir / ("ui_%s.log" % batch)
    logf = open(log_path, "a", encoding="utf-8")
    logf.write("\n==== %s  %s  scope=%s  shots=%s\n"
               % (time.strftime("%Y-%m-%d %H:%M:%S"), batch, scope,
                  ",".join(shots) if shots else "-"))
    logf.write("$ " + " ".join(cmd) + "\n")
    logf.flush()

    env = dict(os.environ, PYTHONUNBUFFERED="1")
    popen = subprocess.Popen(cmd, cwd=str(WORKSPACE), stdout=logf,
                             stderr=subprocess.STDOUT, env=env,
                             start_new_session=True)
    rid = uuid.uuid4().hex[:10]
    run = {
        "id": rid, "project": Path(pdir).name, "batch": batch, "scope": scope,
        "shots": shots, "count": count, "pid": popen.pid,
        "status": "running", "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished": None, "exit_code": None, "log": str(log_path),
        "cmd": " ".join(cmd), "cancel_requested": False,
    }
    with RUN_LOCK:
        RUNS[rid] = run
        PROC["popen"] = popen
        PROC["run_id"] = rid
    _persist()

    t = threading.Thread(target=_watch, args=(rid, popen, Path(pdir), batch, logf, scope))
    t.daemon = True
    t.start()
    return _json({"ok": True, "run": _public(run)}, 200)



def _start_next_queued():
    with RUN_LOCK:
        item = RUN_QUEUE.pop(0) if RUN_QUEUE else None
    if not item:
        return
    try:
        start_run(Path(item["pdir"]), item["body"])
    except Exception:
        pass

def _public(run):
    d = dict(run)
    d["log_tail"] = _log_tail(run["log"], 120)
    d["elapsed_s"] = round(time.time() - _started_ts(run), 1) if run.get("status") == "running" else None
    d.pop("pid", None)
    return d


_START_CACHE = {}


def _started_ts(run):
    if run["id"] not in _START_CACHE:
        try:
            _START_CACHE[run["id"]] = time.mktime(time.strptime(run["started"], "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            _START_CACHE[run["id"]] = time.time()
    return _START_CACHE[run["id"]]


def _watch(rid, popen, pdir, batch, logf, scope):
    rc = popen.wait()
    try:
        logf.write("\n==== 结束 rc=%s  %s\n" % (rc, time.strftime("%H:%M:%S")))
        logf.close()
    except Exception:
        pass

    # 归档批次索引（shots/smoke；all 已由 h3_project 归档，重复复制也无害）
    batch_dir = pdir / "08_H3_Raw_Output" / batch
    jobs_dir = pdir / "07_H3_Jobs"
    mapping = (("manifest.jsonl", "manifest_%s.jsonl" % batch),
               ("state.json", "state_%s.json" % batch),
               ("runner.log", "runner_%s.log" % batch))
    for src, dst in mapping:
        s = batch_dir / src
        if s.is_file():
            try:
                shutil.copy2(s, jobs_dir / dst)
            except Exception:
                pass

    with RUN_LOCK:
        run = RUNS.get(rid)
        if run:
            run["exit_code"] = rc
            run["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            run["status"] = "canceled" if run.get("cancel_requested") else (
                "done" if rc == 0 else "failed")
        if PROC.get("run_id") == rid:
            PROC["popen"] = None
            PROC["run_id"] = None
    _persist()
    _start_next_queued()


def cancel_run(rid):
    with RUN_LOCK:
        run = RUNS.get(rid)
        if not run:
            return _json({"error": "run not found"}, 404)
        if run["status"] != "running":
            return _json({"error": "任务已结束", "run": _public(run)}, 409)
        run["cancel_requested"] = True
        pid = run["pid"]
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception as e:
        return _json({"error": "取消失败: %s" % e}, 500)
    return _json({"ok": True, "run": _public(run)}, 200)


def list_runs(pid=None):
    with RUN_LOCK:
        items = [r for r in RUNS.values() if pid is None or r["project"] == pid]
        items.sort(key=lambda r: r["started"], reverse=True)
        return [_public(r) for r in items[:20]]


def get_run(rid):
    with RUN_LOCK:
        run = RUNS.get(rid)
        if not run:
            return None
        # 进程已退出但 watcher 未更新时兜底
        if run["status"] == "running" and run.get("pid") and not _pid_alive(run["pid"]):
            run["status"] = "failed"
            run["finished"] = run.get("finished") or time.strftime("%Y-%m-%dT%H:%M:%S")
        return _public(run)


def prune_runs():
    with RUN_LOCK:
        done = sorted([r for r in RUNS.values() if r["status"] != "running"],
                      key=lambda r: r["started"])
        for r in done[:-20]:
            RUNS.pop(r["id"], None)
