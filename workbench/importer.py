"""H3 片场 · 分镜导入（云端 JSON → storyboard.csv）。

支持三种输入：
  - 裸数组：[{...}, {...}]
  - {"shots": [...]}
  - {"storyboard": [...]}

模式：
  merge   按 shot_id 合并（默认）：已有行只更新非空字段，新行追加
  append  只追加新 shot_id，已存在的跳过
  replace 用导入内容整体替换（危险，但适合重新生成整集）

字段名做了别名兼容，方便直接吃云端模型的输出。
"""

import csv
import json
import os
import re
import shutil
import time
from pathlib import Path

import p1
import assets as asset_lib

HERE = p1.HERE
PROJECTS = p1.PROJECTS

SHOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

ALIASES = {
    "shot_id": ("shot_id", "id", "shot", "shotId"),
    "sequence_or_chapter": ("sequence_or_chapter", "chapter", "sequence"),
    "start_timecode": ("start_timecode", "start", "timecode"),
    "duration_sec": ("duration_sec", "duration", "duration_s", "seconds"),
    "location": ("location", "scene", "place"),
    "characters": ("characters", "cast", "roles"),
    "shot_size": ("shot_size", "size", "framing"),
    "camera_angle": ("camera_angle", "angle"),
    "camera_move": ("camera_move", "camera_movement", "move", "movement"),
    "visual_action": ("visual_action", "action", "prompt", "description"),
    "dialogue_or_vo": ("dialogue_or_vo", "dialogue", "vo", "lines"),
    "sound_cue": ("sound_cue", "sound", "audio", "sfx"),
    "expression_emotion": ("expression_emotion", "emotion", "expression"),
    "visual_style_notes": ("visual_style_notes", "style", "style_notes"),
    "reference_asset_ids": ("reference_asset_ids", "refs", "references", "reference_images"),
    "reference_roles": ("reference_roles", "ref_roles"),
    "h3_ref_audios": ("h3_ref_audios", "ref_audios", "reference_audios"),
    "h3_ref_videos": ("h3_ref_videos", "ref_videos", "reference_videos"),
    "h3_steps": ("h3_steps", "steps"),
    "h3_seed": ("h3_seed", "seed"),
    "h3_width": ("h3_width", "width"),
    "h3_height": ("h3_height", "height"),
    "first_frame_required": ("first_frame_required", "need_first_frame"),
    "generation_method": ("generation_method", "method", "mode"),
    "notes": ("notes", "note", "comment"),
    "h3_prompt_status": ("h3_prompt_status", "prompt_status"),
    "review_status": ("review_status", "review"),
}

DEFAULTS = {
    "h3_prompt_status": "approved",
    "review_status": "pending",
    "first_frame_required": "false",
    "generation_method": "h3_t2v",
}


def _get(obj, key):
    for k in ALIASES.get(key, (key,)):
        if k in obj and obj[k] not in (None, "", []):
            return obj[k]
    return None


def _as_text(v):
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return ";".join(str(x).strip() for x in v if str(x).strip())
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v).strip()


def _as_num_text(v):
    if v is None or v == "":
        return ""
    try:
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    except (TypeError, ValueError):
        return str(v).strip()


def _exists_asset(pdir, owner, variant):
    for sub in ("characters", "scenes"):
        d = Path(pdir) / "05_References" / sub / owner
        if d.is_dir():
            for f in d.glob(variant + ".*"):
                if f.is_file():
                    return True
    return False


PLACEHOLDER_RE = re.compile(
    r"(YOUR_|_URL$|^URL$|PLACEHOLDER|REPLACE_ME|^<.*>$)", re.I)


def _keyword(token):
    t = re.sub(r"(?i)YOUR_|_REFERENCE_URL|_URL|REFERENCE|_IMAGE|_SCENE", " ", token)
    return re.sub(r"[^A-Za-z0-9]+", " ", t).strip().lower()


def _match_asset(pdir, token):
    kw = _keyword(token)
    if not kw:
        return None
    best = None
    for a in asset_lib.list_assets(pdir):
        owner = a["owner_id"].lower()
        variant = a["variant"].lower()
        score = 0
        if kw == owner or kw == variant:
            score = 3
        elif kw in owner or owner in kw:
            score = 2
        elif kw in variant or variant in kw:
            score = 1
        if score and (best is None or score > best[0]):
            best = (score, a["asset_id"])
    return best[1] if best else None


GENERIC_WORDS = {"main", "scene", "room", "home", "shot", "girl", "guy",
                 "man", "woman", "character", "char", "loc", "the", "and"}


def assets_for_text(pdir, text):
    """按文本里出现的角色/场景名做一次保守匹配。"""
    low = (text or "").lower()
    if not low.strip():
        return []
    hits = []
    for a in asset_lib.list_assets(pdir):
        owner = a["owner_id"]
        keys = {owner.lower()}
        keys.update(w.lower() for w in re.findall(r"[A-Z][a-z0-9]+", owner))
        keys = {k for k in keys if len(k) >= 4 and k not in GENERIC_WORDS}
        if any(k in low for k in keys):
            hits.append(a["asset_id"])
    return hits[:9]


def auto_refs(pdir, tokens, location=None):
    """把角色/场景 ID 补成资产 ID；云端占位符按关键词尝试匹配。"""
    out = []
    skipped = []
    for t in tokens:
        t = t.strip()
        if not t:
            continue
        if "." in t:
            out.append(t)
            continue
        if PLACEHOLDER_RE.search(t):
            hit = _match_asset(pdir, t)
            if hit:
                out.append(hit)
            else:
                skipped.append(t)
            continue
        variants = ("front", "side", "back", "wide", "medium", "close", "detail")
        hit = next((v for v in variants if _exists_asset(pdir, t, v)), None)
        if hit:
            out.append(t + "." + hit)
        else:
            out.append(t)
    if location and not out and _exists_asset(pdir, location, "wide"):
        out.append(location + ".wide")
    return out, skipped


def parse(data):
    if isinstance(data, dict):
        for key in ("shots", "storyboard", "scenes", "items"):
            if isinstance(data.get(key), list):
                return data[key]
        raise ValueError("找不到 shots / storyboard 数组")
    if isinstance(data, list):
        return data
    raise ValueError("需要 JSON 对象或数组")


def normalize(pdir, raw):
    shot = {}
    for key in ALIASES:
        v = _get(raw, key)
        if key == "reference_roles":
            shot[key] = json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else _as_text(v)
        elif key in ("characters", "reference_asset_ids", "h3_ref_audios", "h3_ref_videos"):
            shot[key] = _as_text(v)
        elif key in ("duration_sec", "h3_steps", "h3_seed", "h3_width", "h3_height"):
            shot[key] = _as_num_text(v)
        else:
            shot[key] = _as_text(v)

    shot["shot_id"] = shot["shot_id"].upper() if shot["shot_id"] else ""
    if shot["duration_sec"]:
        try:
            shot["duration_sec"] = str(float(shot["duration_sec"]))
        except ValueError:
            pass

    if not shot["reference_asset_ids"]:
        tokens = [x for x in re.split(r"[;,，；]", shot["characters"]) if x.strip()]
        refs, skipped = auto_refs(pdir, tokens, shot["location"])
        if not refs:
            text = " ".join([shot.get("visual_action") or "",
                             shot.get("location") or "",
                             shot.get("characters") or ""])
            refs = assets_for_text(pdir, text)
        shot["reference_asset_ids"] = ";".join(refs)
        shot["_placeholder_skipped"] = skipped

    for k, v in DEFAULTS.items():
        if not shot.get(k):
            shot[k] = v
    return shot


def _issues(pdir, shots):
    out = []
    seen = set()
    for i, s in enumerate(shots, 1):
        sid = s.get("shot_id")
        if not sid:
            out.append({"level": "error", "row": i, "message": "缺少 shot_id"})
            continue
        if not SHOT_RE.match(sid):
            out.append({"level": "error", "row": i, "message": "%s 的 shot_id 不合法" % sid})
        if sid in seen:
            out.append({"level": "error", "row": i, "message": "%s 在导入内容里重复" % sid})
        seen.add(sid)
        try:
            d = float(s.get("duration_sec") or 0)
            if not (0.1 <= d <= 600):
                out.append({"level": "error", "row": i, "message": "%s 时长需在 0.1–600 秒" % sid})
        except ValueError:
            out.append({"level": "error", "row": i, "message": "%s 时长不是数字" % sid})
        if len(s.get("visual_action") or "") > 7000:
            out.append({"level": "error", "row": i, "message": "%s 提示词超过 7000 字符" % sid})
        if s.get("h3_steps"):
            try:
                st = int(float(s["h3_steps"]))
                if not (1 <= st <= 8):
                    out.append({"level": "error", "row": i, "message": "%s 步数需在 1–8" % sid})
            except ValueError:
                out.append({"level": "error", "row": i, "message": "%s 步数不是整数" % sid})
        for key, limit, label in (("reference_asset_ids", 9, "参考图"),
                                  ("h3_ref_audios", 3, "参考音频"),
                                  ("h3_ref_videos", 3, "参考视频")):
            n = len([x for x in (s.get(key) or "").split(";") if x.strip()])
            if n > limit:
                out.append({"level": "error", "row": i,
                            "message": "%s 的%s超过 %d 个" % (sid, label, limit)})
        if not (s.get("reference_asset_ids") or "").strip():
            out.append({"level": "info", "row": i,
                        "message": "%s 没有绑定参考资产，出片会走 t2v（可在分镜里补绑）" % sid})
        for p in (s.get("_placeholder_skipped") or []):
            out.append({"level": "info", "row": i,
                        "message": "%s 的占位符 %s 未匹配到资产，已忽略（可手动绑定）" % (sid, p)})
        for token in [x for x in (s.get("reference_asset_ids") or "").split(";") if x.strip()]:
            if "." in token:
                owner, variant = token.rsplit(".", 1)
                if not _exists_asset(pdir, owner, variant):
                    out.append({"level": "warn", "row": i,
                                "message": "%s 的参考资产 %s 不存在（可稍后上传）" % (sid, token)})
            elif not (_exists_asset(pdir, token, "front") or _exists_asset(pdir, token, "wide")):
                out.append({"level": "warn", "row": i,
                            "message": "%s 的资产组 %s 还不存在（可稍后上传）" % (sid, token)})
    return out


def preview(pdir, data, mode="merge"):
    shots = [normalize(pdir, x) for x in parse(data)]
    issues = _issues(pdir, shots)
    path = p1.storyboard_path(pdir)
    header, rows = p1.read_table(path)
    existing = {p1._row_obj(header, r).get("shot_id"): i for i, r in enumerate(rows)}
    added = [s for s in shots if s["shot_id"] not in existing]
    updated = [s for s in shots if s["shot_id"] in existing]
    if mode == "append":
        added = added
        updated = []
    return {"shots": shots, "issues": issues, "mode": mode,
            "available": [a["asset_id"] for a in asset_lib.list_assets(pdir)],
            "stats": {"total": len(shots), "new": len(added),
                      "existing": len(updated),
                      "errors": sum(1 for x in issues if x["level"] == "error"),
                      "warnings": sum(1 for x in issues if x["level"] == "warn")}}


def apply(pdir, data, mode="merge", expected_mtime_ns=None):
    prev = preview(pdir, data, mode)
    if prev["stats"]["errors"]:
        return 400, {"error": "导入内容有错误，先修正", "preview": prev}
    path = p1.storyboard_path(pdir)
    header, rows = p1.read_table(path)
    cur = str(path.stat().st_mtime_ns)
    if expected_mtime_ns is not None and str(expected_mtime_ns) != cur:
        return 409, {"error": "storyboard.csv 已被其它操作修改，请刷新后重试",
                     "mtime_ns": cur}

    idx = {p1._row_obj(header, r).get("shot_id"): i for i, r in enumerate(rows)}
    added = updated = skipped = 0
    for s in prev["shots"]:
        sid = s["shot_id"]
        if mode == "replace":
            continue
        if sid in idx:
            if mode == "append":
                skipped += 1
                continue
            i = idx[sid]
            for j, col in enumerate(header):
                val = s.get(col)
                if val not in (None, ""):
                    while len(rows[i]) <= j:
                        rows[i].append("")
                    rows[i][j] = val
            updated += 1
    if mode == "replace":
        rows = []
        for s in prev["shots"]:
            rows.append([s.get(col, "") for col in header])
        added = len(rows)
    else:
        for s in prev["shots"]:
            if s["shot_id"] in idx:
                continue
            rows.append([s.get(col, "") for col in header])
            added += 1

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
    new_mtime = str(path.stat().st_mtime_ns)
    return 200, {"ok": True, "added": added, "updated": updated, "skipped": skipped,
                 "total": len(rows), "mtime_ns": new_mtime, "preview": prev}


def autobind(pdir, expected_mtime_ns=None):
    """给没有 reference_asset_ids 的镜头按提示词文本自动补绑资产。"""
    path = p1.storyboard_path(pdir)
    header, rows = p1.read_table(path)
    if expected_mtime_ns is not None and str(path.stat().st_mtime_ns) != str(expected_mtime_ns):
        return 409, {"error": "storyboard.csv 已被其它操作修改，请刷新后重试",
                     "mtime_ns": str(path.stat().st_mtime_ns)}
    col = header.index("reference_asset_ids") if "reference_asset_ids" in header else None
    if col is None:
        return 400, {"error": "storyboard.csv 缺少 reference_asset_ids 列"}
    updated = []
    for r in rows:
        obj = p1._row_obj(header, r)
        if (obj.get("reference_asset_ids") or "").strip():
            continue
        text = " ".join([obj.get("visual_action") or "", obj.get("location") or "",
                         obj.get("characters") or ""])
        hits = assets_for_text(pdir, text)
        if not hits:
            continue
        while len(r) <= col:
            r.append("")
        r[col] = ";".join(hits)
        updated.append({"shot_id": obj.get("shot_id"), "refs": r[col]})
    if updated:
        p1.write_table_atomic(path, header, rows)
    return 200, {"ok": True, "updated": updated, "count": len(updated),
                 "mtime_ns": str(path.stat().st_mtime_ns)}
