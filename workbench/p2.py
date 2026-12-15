"""H3 片场 · P2：审片回写 + 装配导出。

审片：把 approved/ng 写回 storyboard.review_status（复用 p1 的原子写与冲突检查）。
装配：按分镜顺序收集每段最新 take，用随包的 ffmpeg 做 concat（默认 -c copy），
      产物落 14_Final/，过程日志与状态可轮询。
"""

import csv
import json
import os
import random
import re
import shutil
import signal
import struct
import subprocess
import threading
import time
import uuid
from pathlib import Path

import p1
import h3_core

HERE = p1.HERE
WORKSPACE = p1.WORKSPACE
PROJECTS = p1.PROJECTS
FFMPEG = HERE / "bin" / "ffmpeg"
SUB_DEFAULT = "11_Subtitles/subtitles.srt"
SUB_STYLE = ("FontName=PingFang SC,FontSize=22,PrimaryColour=&H00FFFFFF,"
             "OutlineColour=&H80000000,BorderStyle=3,Outline=1,Shadow=0,MarginV=28")
STORE = HERE / "assemblies.json"

SEG_RE = re.compile(r"^(?P<shot>[A-Za-z0-9]+)-(?P<seg>[A-Za-z0-9]+)_seed(?P<seed>\d+)\.mp4$")
ASSEMBLIES = {}
ALOCK = threading.Lock()
APROC = {"popen": None, "id": None}


# ------------------------------------------------------------ mp4 probe

def _probe(path):
    info = {"duration": None, "width": None, "height": None}
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(min(size, 8 * 1024 * 1024))
    except Exception:
        return info
    i = head.find(b"mvhd")
    if i > 0 and i + 24 <= len(head):
        try:
            ver = head[i + 4]
            if ver == 0:
                ts = struct.unpack(">I", head[i + 16:i + 20])[0]
                du = struct.unpack(">I", head[i + 20:i + 24])[0]
            else:
                ts = struct.unpack(">I", head[i + 24:i + 28])[0]
                du = struct.unpack(">Q", head[i + 28:i + 36])[0]
            if ts:
                info["duration"] = round(du / float(ts), 3)
        except Exception:
            pass
    j = head.find(b"tkhd")
    if j > 0:
        try:
            ver = head[j + 4]
            base = j + (80 if ver == 0 else 92)
            if base + 8 <= len(head):
                w = struct.unpack(">I", head[base:base + 4])[0] >> 16
                h = struct.unpack(">I", head[base + 4:base + 8])[0] >> 16
                if 0 < w < 10000 and 0 < h < 10000:
                    info["width"], info["height"] = w, h
        except Exception:
            pass
    return info


def _takes(pdir):
    """最新批次优先，同一个 segment 只保留 mtime 最新的一条。"""
    root = Path(pdir) / "08_H3_Raw_Output"
    best = {}
    if not root.is_dir():
        return best
    for d in root.iterdir():
        if not d.is_dir():
            continue
        for f in d.glob("*.mp4"):
            m = SEG_RE.match(f.name)
            if not m:
                continue
            seg = "%s-%s" % (m.group("shot"), m.group("seg"))
            st = f.stat()
            cur = best.get(seg)
            if cur is None or st.st_mtime > cur["mtime"]:
                best[seg] = {"segment": seg, "shot": m.group("shot"),
                             "file": f.relative_to(pdir).as_posix(),
                             "abs": str(f.resolve()), "batch": d.name,
                             "mtime": st.st_mtime, "size": st.st_size,
                             "probe": _probe(f)}
    return best


# ------------------------------------------------------------ review

def review(pdir, body):
    sid = (body.get("shot_id") or "").strip()
    decision = (body.get("decision") or "").strip().lower()
    if not sid:
        return 400, {"error": "shot_id is required"}
    if decision not in ("approved", "ng"):
        return 400, {"error": "decision 只能是 approved / ng"}
    reason = (body.get("reason") or "").strip()[:120]
    take = (body.get("take") or "").strip()
    reseed = bool(body.get("reseed"))

    path = Path(pdir) / "03_Storyboard" / "storyboard.csv"
    header, rows = p1.read_table(path)
    idx = p1._find_shot(header, rows, sid)
    if idx is None:
        return 404, {"error": "镜头不存在: %s" % sid}
    row = p1._row_obj(header, rows[idx])

    fields = {"review_status": decision}
    old = (row.get("notes") or "").strip()
    tag = "[%s %s]" % (time.strftime("%m-%d"), "NG" if decision == "ng" else "OK")
    if take:
        tag += " " + take
    if reason:
        tag += " " + reason
    note = ((old + "；") if old else "") + tag
    fields["notes"] = note[-480:]
    if reseed:
        fields["h3_seed"] = str(random.randint(1, 2 ** 31 - 1))

    body2 = {"shot_id": sid, "fields": fields,
             "expected_mtime_ns": body.get("expected_mtime_ns")}
    return p1.save_storyboard(pdir, body2)


# ------------------------------------------------------------ assembly

def assembly_plan(pdir):
    import h3_project
    try:
        plan = h3_project.build_plan(str(pdir))
        index = plan.get("index") or []
        problems = plan.get("problems") or []
    except Exception as e:
        index, problems = [], ["计划生成失败: %s" % e]

    takes = _takes(pdir)
    header, rows = p1.read_table(Path(pdir) / "03_Storyboard" / "storyboard.csv")
    shots = []
    total = 0.0
    res = set()
    gaps = []
    for raw in rows:
        row = p1._row_obj(header, raw)
        sid = (row.get("shot_id") or "").strip()
        if not sid:
            continue
        segs = [x for x in index if x.get("shot_id") == sid]
        if not segs:
            segs = [{"segment_id": t["segment"], "length": None}
                    for t in sorted(takes.values(), key=lambda x: x["segment"])
                    if t["shot"] == sid]
        items = []
        for s in segs:
            seg_id = s.get("segment_id")
            t = takes.get(seg_id)
            if t:
                dur = t["probe"]["duration"] or 0
                total += dur
                if t["probe"]["width"] and t["probe"]["height"]:
                    res.add((t["probe"]["width"], t["probe"]["height"]))
                items.append({"segment": seg_id, "take": t["file"], "batch": t["batch"],
                              "duration": dur, "size": t["size"],
                              "width": t["probe"]["width"], "height": t["probe"]["height"]})
            else:
                items.append({"segment": seg_id, "take": None, "batch": None,
                              "duration": None, "size": None})
                gaps.append(seg_id)
        if not any(i["take"] for i in items):
            gaps.append(sid)
        shots.append({"shot_id": sid, "review_status": row.get("review_status") or "",
                      "segments": items, "lengths": [s.get("length") for s in segs]})
    return {
        "shots": shots,
        "gaps": gaps,
        "problems": problems,
        "duration": round(total, 3),
        "resolutions": sorted([list(x) for x in res]),
        "ready": not gaps and len(res) <= 1,
        "files": sum(1 for s in shots for i in s["segments"] if i["take"]),
    }


def _safe_name(s):
    s = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fa5]+", "_", (s or "").strip())
    return s[:80] or ("assemble_" + time.strftime("%Y%m%d_%H%M%S"))


def start_assembly(pdir, body):
    with ALOCK:
        cur = APROC.get("popen")
        if cur is not None and cur.poll() is None:
            return 409, {"error": "已有装配任务在跑"}
        plan = assembly_plan(pdir)
        if plan["gaps"] and not body.get("allow_gaps"):
            return 400, {"error": "存在缺口，先补齐再导出：%s" % "、".join(plan["gaps"][:6]),
                         "gaps": plan["gaps"]}
        files = []
        for s in plan["shots"]:
            for i in s["segments"]:
                if i["take"]:
                    files.append(str((Path(pdir) / i["take"]).resolve()))
        if not files:
            return 400, {"error": "没有可装配的 take"}

        want_subs = bool(body.get("subtitles"))
        sub_rel = (body.get("subtitle_file") or SUB_DEFAULT).strip()
        if want_subs:
            try:
                sp = (Path(pdir) / sub_rel).resolve()
                sp.relative_to(Path(pdir).resolve())
            except ValueError:
                return 400, {"error": "字幕必须位于项目目录内"}
            if not sp.is_file():
                return 404, {"error": "字幕文件不存在: %s" % sub_rel}
            text = sp.read_text(encoding="utf-8", errors="replace")
            if "-->" not in text:
                return 400, {"error": "字幕文件为空或不是 SRT: %s" % sub_rel}
            sub_rel = sp.relative_to(Path(pdir).resolve()).as_posix()

        name = _safe_name(body.get("name") or ("cut_" + time.strftime("%Y%m%d_%H%M%S")))
        if not name.lower().endswith(".mp4"):
            name += ".mp4"
        outdir = Path(pdir) / "14_Final"
        outdir.mkdir(parents=True, exist_ok=True)
        out = outdir / name
        jobs_dir = Path(pdir) / "07_H3_Jobs"
        aid = uuid.uuid4().hex[:10]
        listfile = jobs_dir / ("assemble_%s.txt" % aid)
        with open(listfile, "w", encoding="utf-8") as f:
            for p in files:
                f.write("file '%s'\n" % p.replace("'", "'\\''"))

        mode = body.get("mode") or "copy"
        cmd = [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "warning",
               "-f", "concat", "-safe", "0", "-i", str(listfile)]
        if want_subs:
            cmd += ["-vf", "subtitles=%s:force_style='%s'" % (sub_rel, SUB_STYLE),
                    "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
        elif mode == "reencode":
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        else:
            cmd += ["-c", "copy"]
        if not want_subs:
            pass
        cmd += ["-movflags", "+faststart", str(out)]

        log = jobs_dir / ("assemble_%s.log" % aid)
        logf = open(log, "w", encoding="utf-8")
        logf.write("$ " + " ".join(cmd) + "\n")
        logf.flush()
        popen = subprocess.Popen(cmd, cwd=str(pdir), stdout=logf, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        job = {"id": aid, "project": Path(pdir).name, "name": name, "out": str(out),
               "status": "running", "pid": popen.pid, "files": len(files),
               "duration": plan["duration"], "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "finished": None, "exit_code": None, "log": str(log), "mode": mode,
               "subtitles": want_subs, "subtitle_file": sub_rel if want_subs else None,
               "cancel_requested": False,
               "plan_shots": [{"shot_id": sh["shot_id"],
                               "review_status": sh["review_status"],
                               "segments": [{"segment": i["segment"], "take": i["take"]}
                                            for i in sh["segments"] if i["take"]]}
                              for sh in plan["shots"]]}
        ASSEMBLIES[aid] = job
        APROC["popen"] = popen
        APROC["id"] = aid
        _persist()
        t = threading.Thread(target=_watch, args=(aid, popen, logf, Path(pdir)))
        t.daemon = True
        t.start()
        return 200, {"ok": True, "job": _public(job)}


def _public(job):
    d = dict(job)
    d["log_tail"] = _tail(job["log"], 80)
    return d


def _tail(path, n=80):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-n:])
    except Exception:
        return ""


def _update_assembly_log(pdir, job):
    """把本次装配回填到 09_Shot_Assembly/assembly_log.csv（按镜头更新/追加）。"""
    path = Path(pdir) / "09_Shot_Assembly" / "assembly_log.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ["director_shot_id", "segment_ids", "assembly_method", "source_files",
              "assembled_file", "audio_handled_separately", "review_status", "notes"]
    rows = []
    if path.is_file():
        with open(path, "r", encoding="utf-8", newline="") as f:
            rr = list(csv.reader(f))
        if rr:
            if rr[0] and rr[0][0].strip():
                header = rr[0]
            rows = rr[1:]
    sid_col = header.index("director_shot_id") if "director_shot_id" in header else 0
    by_shot = {}
    for i, r in enumerate(rows):
        if len(r) > sid_col:
            by_shot[r[sid_col].strip()] = i

    method = "concat-copy" if job.get("mode") == "copy" and not job.get("subtitles") else "concat-reencode"
    if job.get("subtitles"):
        method += "+subs"
    rel_out = "14_Final/%s" % job["name"]
    updated = 0
    for sh in job.get("plan_shots") or []:
        segs = [x["segment"] for x in sh["segments"]]
        srcs = [x["take"] for x in sh["segments"]]
        if not srcs:
            continue
        notes = "P2.1 装配 %s · %s" % (job["id"], time.strftime("%Y-%m-%d %H:%M"))
        vals = {
            "director_shot_id": sh["shot_id"],
            "segment_ids": ";".join(segs),
            "assembly_method": method,
            "source_files": ";".join(srcs),
            "assembled_file": rel_out,
            "audio_handled_separately": "false",
            "review_status": sh.get("review_status") or "",
            "notes": notes,
        }
        row = [vals.get(h, "") for h in header]
        idx = by_shot.get(sh["shot_id"])
        if idx is None:
            rows.append(row)
            by_shot[sh["shot_id"]] = len(rows) - 1
        else:
            rows[idx] = row
        updated += 1

    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    try:
        shutil.copy2(path, str(path) + ".bak")
    except Exception:
        pass
    os.replace(tmp, path)
    return updated


def _persist():
    try:
        items = []
        for j in ASSEMBLIES.values():
            d = dict(j)
            d.pop("log_tail", None)
            items.append(d)
        tmp = str(STORE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, str(STORE))
    except Exception:
        pass


def _load():
    try:
        items = json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(items, list):
        return
    for j in items:
        if not isinstance(j, dict) or "id" not in j:
            continue
        if j.get("status") == "running":
            out = j.get("out")
            if out and os.path.isfile(out):
                j["status"] = "done"
                j["exit_code"] = 0
            else:
                j["status"] = "interrupted"
        j.pop("log_tail", None)
        ASSEMBLIES[j["id"]] = j


def _watch(aid, popen, logf, pdir):
    rc = popen.wait()
    try:
        if rc == 0:
            with ALOCK:
                job = ASSEMBLIES.get(aid)
            if job:
                try:
                    n = _update_assembly_log(pdir, job)
                    logf.write("assembly_log 回填 %d 个镜头\n" % n)
                except Exception as e:
                    logf.write("assembly_log 回填失败: %s\n" % e)
        logf.write("\n==== rc=%s %s\n" % (rc, time.strftime("%H:%M:%S")))
        logf.close()
    except Exception:
        pass
    with ALOCK:
        job = ASSEMBLIES.get(aid)
        if job:
            job["exit_code"] = rc
            job["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            job["status"] = "canceled" if job.get("cancel_requested") else ("done" if rc == 0 else "failed")
            if rc == 0:
                poster = str(Path(job["out"]).with_suffix(".jpg"))
                try:
                    subprocess.run([str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
                                    "-ss", "0.1", "-i", job["out"], "-frames:v", "1",
                                    "-q:v", "3", poster], timeout=40)
                    if os.path.isfile(poster):
                        job["poster"] = Path(poster).name
                except Exception:
                    pass
        if APROC.get("id") == aid:
            APROC["popen"] = None
            APROC["id"] = None
    _persist()


def cancel_assembly(aid):
    with ALOCK:
        job = ASSEMBLIES.get(aid)
        if not job:
            return 404, {"error": "assembly not found"}
        if job["status"] != "running":
            return 409, {"error": "任务已结束", "job": _public(job)}
        job["cancel_requested"] = True
        pid = job["pid"]
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception as e:
        return 500, {"error": "取消失败: %s" % e}
    return 200, {"ok": True, "job": _public(job)}


def get_assembly(aid, pdir=None):
    with ALOCK:
        job = ASSEMBLIES.get(aid)
        if not job:
            return None
        return _public(job)



def rerun_assembly(aid):
    with ALOCK:
        job = ASSEMBLIES.get(aid)
        if not job:
            return 404, {"error": "assembly not found"}
        if job.get("status") == "running":
            return 409, {"error": "任务还在跑，先取消或等待结束"}
        pdir = PROJECTS / job["project"]
        body = {"name": job["name"], "mode": job.get("mode") or "copy",
                "subtitles": bool(job.get("subtitles")),
                "subtitle_file": job.get("subtitle_file")}
    return start_assembly(pdir, body)


# ------------------------------------------------------------ subtitle checks

SRT_TIME = re.compile(
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _parse_srt(text):
    cues = []
    blocks = re.split(r"\n\s*\n", (text or "").replace("\r\n", "\n").replace("\r", "\n"))
    for b in blocks:
        lines = [x for x in b.split("\n") if x.strip()]
        if not lines:
            continue
        ti = None
        for i, ln in enumerate(lines):
            if SRT_TIME.search(ln):
                ti = i
                break
        if ti is None:
            continue
        m = SRT_TIME.search(lines[ti])
        def sec(g):
            return int(m.group(g)) * 3600 + int(m.group(g + 1)) * 60 + \
                   int(m.group(g + 2)) + int(m.group(g + 3).ljust(3, "0")) / 1000.0
        start, end = sec(1), sec(5)
        body = " ".join(lines[ti + 1:]).strip()
        cues.append({"start": round(start, 3), "end": round(end, 3), "text": body})
    return cues


def subtitle_check(pdir, filename=None):
    rel = (filename or SUB_DEFAULT).strip() or SUB_DEFAULT
    path = (Path(pdir) / rel)
    out = {"file": rel, "exists": path.is_file(), "cues": 0, "duration": 0.0,
           "issues": [], "span": None, "cps_max": None}

    plan = assembly_plan(pdir)
    total = plan["duration"] or 0.0
    out["duration"] = total
    if not path.is_file():
        out["issues"].append({"level": "warn", "code": "missing", "message": "字幕文件不存在: %s" % rel})
        return out

    cues = _parse_srt(path.read_text(encoding="utf-8", errors="replace"))
    out["cues"] = len(cues)
    if not cues:
        out["issues"].append({"level": "warn", "code": "empty", "message": "字幕文件为空或没有有效 cue"})
        return out

    # 镜头边界（按 take 实际时长累加）
    bounds = []
    acc = 0.0
    for sh in plan["shots"]:
        for seg in sh["segments"]:
            acc += seg.get("duration") or 0.0
        bounds.append((acc, sh["shot_id"]))

    max_cps = 0.0
    for i, c in enumerate(cues, 1):
        dur = c["end"] - c["start"]
        if dur <= 0:
            out["issues"].append({"level": "error", "code": "bad-time",
                                  "message": "#%d 结束时间不晚于开始时间" % i})
            continue
        if c["end"] > total + 0.05:
            out["issues"].append({"level": "error", "code": "overflow",
                                  "message": "#%d 超出成片时长（%.2fs > %.2fs）" % (i, c["end"], total)})
        if dur < 0.5:
            out["issues"].append({"level": "warn", "code": "too-short",
                                  "message": "#%d 时长仅 %.2fs" % (i, dur)})
        chars = len(re.sub(r"\s+", "", c["text"]))
        cps = chars / dur if dur > 0 else 0
        max_cps = max(max_cps, cps)
        if cps > 9:
            out["issues"].append({"level": "warn", "code": "fast",
                                  "message": "#%d 阅读速度 %.1f 字/秒（建议 ≤9）" % (i, cps)})
        for b, sid in bounds:
            if c["start"] < b < c["end"]:
                out["issues"].append({"level": "info", "code": "cross-shot",
                                      "message": "#%d 跨越 %s 边界（%.2fs）" % (i, sid, b)})
                break
    for i in range(1, len(cues)):
        if cues[i]["start"] < cues[i - 1]["end"] - 0.01:
            out["issues"].append({"level": "warn", "code": "overlap",
                                  "message": "#%d 与 #%d 时间重叠" % (i + 1, i)})
    out["span"] = [min(c["start"] for c in cues), max(c["end"] for c in cues)]
    out["cps_max"] = round(max_cps, 2)
    return out



# ------------------------------------------------------------ P3: prompt enhance / batch matrix

def enhance_prompt(pdir, body):
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return 400, {"error": "prompt is required"}
    if not h3_core.qwen_ready():
        return 503, {"error": "Qwen 提示词引擎未启动（127.0.0.1:8080）；先运行 qwen3vl-server.sh start"}
    model = h3_core.qwen_model_id()
    text, ok = h3_core.qwen_enhance(prompt, model=model, timeout=120,
                                    log=lambda m: None)
    if not ok:
        return 502, {"error": "扩写失败：引擎返回为空或超时"}
    return 200, {"ok": True, "prompt": text, "model": model}


def batch_matrix(pdir):
    """所有批次的 take 矩阵：镜头 → 段 → 各批次 take。"""
    root = Path(pdir) / "08_H3_Raw_Output"
    shots = {}
    batches = set()
    try:
        header, rows = p1.read_table(Path(pdir) / "03_Storyboard" / "storyboard.csv")
        project_shots = {p1._row_obj(header, r).get("shot_id") for r in rows}
    except Exception:
        project_shots = None
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.mp4")):
                m = SEG_RE.match(f.name)
                if not m:
                    continue
                st = f.stat()
                seg = "%s-%s" % (m.group("shot"), m.group("seg"))
                probe = _probe(f)
                if project_shots is not None and m.group("shot") not in project_shots:
                    continue
                shots.setdefault(m.group("shot"), {}).setdefault(seg, []).append({
                    "batch": d.name, "file": f.relative_to(pdir).as_posix(),
                    "seed": int(m.group("seed")), "size": st.st_size, "mtime": st.st_mtime,
                    "duration": probe["duration"], "width": probe["width"],
                    "height": probe["height"],
                })
                batches.add(d.name)
    out = []
    for sid in sorted(shots):
        segs = []
        for seg in sorted(shots[sid]):
            takes = sorted(shots[sid][seg], key=lambda x: x["mtime"], reverse=True)
            segs.append({"segment": seg, "takes": takes})
        out.append({"shot_id": sid, "segments": segs,
                    "batches": len({t["batch"] for s in segs for t in s["takes"]})})
    return {"shots": out, "batches": sorted(batches)}


_load()


def list_assemblies(pdir):
    with ALOCK:
        items = [j for j in ASSEMBLIES.values()
                 if pdir is None or j["project"] == Path(pdir).name]
        items.sort(key=lambda j: j["started"], reverse=True)
        return [_public(j) for j in items[:20]]
