#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""素材箱：跨批次浏览 H3 片段，提取头/尾帧，评分与标签。

数据真源仍是 projects/<id>/08_H3_Raw_Output；这里只加一层索引缓存：
- 缩略图与时长缓存在 07_H3_Jobs/_thumbs/clips.json
- 评分/标签存在 workbench/clips.json
"""
import base64
import json
import os
import re
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FFMPEG = os.path.join(HERE, "bin", "ffmpeg")
META_PATH = os.path.join(HERE, "clips.json")
THUMB_DIRNAME = "_thumbs"


def _load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _probe(path):
    """用随包 ffmpeg 读时长与分辨率。"""
    try:
        p = subprocess.run([FFMPEG, "-i", path], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=20)
        text = p.stderr.decode("utf-8", "replace")
    except Exception:
        return {}
    dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", text)
    res = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", text)
    out = {}
    if dur:
        h, m, s = dur.groups()
        out["duration"] = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
    if res:
        out["width"], out["height"] = int(res.group(1)), int(res.group(2))
    return out


def _thumb(path, dst, which, width=320):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(path):
        return dst
    args = [FFMPEG, "-y", "-loglevel", "error"]
    if which == "tail":
        args += ["-sseof", "-0.12"]
    else:
        args += ["-ss", "0"]
    args += ["-i", path, "-frames:v", "1", "-vf",
             "scale=%d:-2" % width, "-q:v", "5", dst]
    try:
        subprocess.run(args, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
    except Exception:
        return None
    return dst if os.path.isfile(dst) else None


def _b64(path):
    try:
        with open(path, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()
    except Exception:
        return None


def _manifests(pdir):
    """收集 job_id → prompt / steps 的映射。"""
    out = {}
    jobs_dir = os.path.join(pdir, "07_H3_Jobs")
    cands = []
    for root in (jobs_dir, os.path.join(pdir, "08_H3_Raw_Output")):
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, names in os.walk(root):
            for n in names:
                if n.startswith("manifest") and n.endswith(".jsonl"):
                    cands.append(os.path.join(dirpath, n))
    for path in cands:
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    jid = r.get("job_id")
                    if jid and jid not in out:
                        out[jid] = {"prompt": r.get("prompt") or "",
                                    "steps": r.get("steps"),
                                    "seed": r.get("seed")}
        except OSError:
            continue
    return out


def _parse_name(name):
    """SH001-A_seed123.mp4 → (SH001, SH001-A, 123)。"""
    stem = os.path.splitext(name)[0]
    m = re.match(r"^(.*?)_seed(\d+)$", stem)
    if not m:
        return stem, stem, None
    seg = m.group(1)
    shot = re.sub(r"-[A-Z]+\d*$", "", seg)
    return shot, seg, int(m.group(2))


def scan(pdir, with_thumbs=True):
    pdir = str(pdir)
    raw = os.path.join(pdir, "08_H3_Raw_Output")
    thumb_dir = os.path.join(pdir, "07_H3_Jobs", THUMB_DIRNAME)
    cache_path = os.path.join(thumb_dir, "clips.json")
    cache = _load_json(cache_path, {})
    meta = _load_json(META_PATH, {})
    man = _manifests(pdir)

    clips = []
    if not os.path.isdir(raw):
        return {"clips": []}
    for batch in sorted(os.listdir(raw)):
        bdir = os.path.join(raw, batch)
        if not os.path.isdir(bdir) or batch == "_frames":
            continue
        for name in sorted(os.listdir(bdir)):
            if not name.lower().endswith(".mp4"):
                continue
            path = os.path.join(bdir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            key = os.path.relpath(path, pdir)
            info = cache.get(key)
            if not info or info.get("mtime") != st.st_mtime or info.get("size") != st.st_size:
                info = {"mtime": st.st_mtime, "size": st.st_size}
                info.update(_probe(path))
                cache[key] = info
            shot, seg, seed = _parse_name(name)
            m = man.get(seg) or {}
            item = {
                "clip": key, "batch": batch, "file": name,
                "shot": shot, "segment": seg,
                "seed": seed if seed is not None else m.get("seed"),
                "duration": info.get("duration"),
                "width": info.get("width"), "height": info.get("height"),
                "prompt": (m.get("prompt") or "")[:240],
                "score": (meta.get(key) or {}).get("score", 0),
                "tags": (meta.get(key) or {}).get("tags", []),
                "mtime": st.st_mtime,
            }
            if with_thumbs:
                head = _thumb(path, os.path.join(thumb_dir, os.path.basename(key) + "_head.jpg"), "head")
                tail = _thumb(path, os.path.join(thumb_dir, os.path.basename(key) + "_tail.jpg"), "tail")
                item["head"] = _b64(head) if head else None
                item["tail"] = _b64(tail) if tail else None
            clips.append(item)

    _save_json(cache_path, cache)
    clips.sort(key=lambda c: (c["shot"], c["batch"], c["mtime"]))
    return {"clips": clips, "count": len(clips)}


def set_meta(clip, score=None, tags=None):
    meta = _load_json(META_PATH, {})
    cur = meta.get(clip) or {}
    if score is not None:
        cur["score"] = max(0, min(5, int(score)))
    if tags is not None:
        if isinstance(tags, str):
            tags = [t.strip() for t in re.split(r"[,，;]", tags) if t.strip()]
        cur["tags"] = list(tags)[:12]
    meta[clip] = cur
    _save_json(META_PATH, meta)
    return cur


def rework_queue(pdir, threshold=2, with_thumbs=False):
    """评分 1..threshold 且未被忽略的片段 → 返工候选。"""
    data = scan(pdir, with_thumbs=with_thumbs)
    meta = _load_json(META_PATH, {})
    out = []
    for c in data.get("clips", []):
        m = meta.get(c["clip"]) or {}
        score = m.get("score", 0)
        if not score or score > threshold or m.get("dismissed"):
            continue
        c["score"] = score
        c["dismissed"] = bool(m.get("dismissed"))
        out.append(c)
    out.sort(key=lambda c: (c["score"], c["shot"]))
    return {"threshold": threshold, "clips": out, "count": len(out)}


def dismiss(clip, reason=""):
    meta = _load_json(META_PATH, {})
    cur = meta.get(clip) or {}
    cur["dismissed"] = True
    cur["dismissed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if reason:
        cur["dismiss_reason"] = reason
    meta[clip] = cur
    _save_json(META_PATH, meta)
    return cur


def rework_csv(pdir, rows):
    """把返工队列快照写到 13_QA/rework_queue.csv，便于人工追踪。"""
    import csv as _csv
    d = os.path.join(str(pdir), "13_QA")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "rework_queue.csv")
    cols = ["segment", "shot", "batch", "score", "tags", "seed", "duration", "clip"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for c in rows:
            w.writerow({"segment": c.get("segment"), "shot": c.get("shot"),
                        "batch": c.get("batch"), "score": c.get("score"),
                        "tags": ",".join(c.get("tags") or []),
                        "seed": c.get("seed"), "duration": c.get("duration"),
                        "clip": c.get("clip")})
    return path


def bind_tail_as_first(pdir, clip, shot_id):
    """把片段尾帧写进 06_First_Frames，返回相对路径（供 p1.bind_frame 使用）。"""
    pdir = str(pdir)
    src = os.path.join(pdir, clip)
    if not os.path.isfile(src):
        raise FileNotFoundError(src)
    dst_dir = os.path.join(pdir, "06_First_Frames")
    os.makedirs(dst_dir, exist_ok=True)
    seg = _parse_name(os.path.basename(clip))[1]
    dst = os.path.join(dst_dir, "%s_tail_%s.png" % (seg, time.strftime("%H%M%S")))
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-sseof", "-0.12",
                    "-i", src, "-frames:v", "1", dst],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40)
    if not os.path.isfile(dst):
        raise RuntimeError("尾帧提取失败")
    return os.path.relpath(dst, pdir)
