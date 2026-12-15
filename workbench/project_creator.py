"""新建项目：从 templates/<template> 复制骨架，写入 project.json 与规范分镜表。"""

import json
import os
import re
import shutil
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parent
PROJECTS = WORKSPACE / "projects"
TEMPLATES = WORKSPACE / "templates"

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")

STORYBOARD_HEADER = [
    "shot_id", "sequence_or_chapter", "start_timecode", "end_timecode",
    "duration_sec", "story_purpose", "location", "characters", "shot_size",
    "camera_angle", "camera_move", "visual_action", "expression_emotion",
    "dialogue_or_vo", "sound_cue", "visual_style_notes", "reference_asset_ids",
    "first_frame_required", "generation_method", "continuity_in", "continuity_out",
    "h3_prompt_status", "review_status", "notes", "h3_steps", "h3_seed",
    "h3_ref_audios", "h3_ref_videos", "h3_last_frame", "reference_roles",
    "h3_mode",
]


def _slug(name):
    s = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()
    return s[:24] or "PROJECT"


def create(body):
    name = (body.get("name") or "").strip()
    if not name:
        return 400, {"error": "项目名称不能为空"}
    pid = (body.get("project_id") or "").strip()
    if not pid:
        pid = "PRJ-%s_%s" % (time.strftime("%Y%m%d"), _slug(name))
    if not ID_RE.match(pid):
        return 400, {"error": "项目 ID 需为 2–64 位字母数字/._-"}
    target = PROJECTS / pid
    if target.exists():
        return 409, {"error": "项目已存在: %s" % pid}

    template = (body.get("template") or "long_video").strip()
    src = TEMPLATES / ("%s_template" % template)
    if not src.is_dir():
        return 400, {"error": "模板不存在: %s" % template}

    try:
        width = int(body.get("width") or 1280)
        height = int(body.get("height") or 720)
        fps = int(body.get("fps") or 24)
    except (TypeError, ValueError):
        return 400, {"error": "分辨率/帧率需为整数"}
    if not (64 <= width <= 4096 and 64 <= height <= 4096):
        return 400, {"error": "分辨率超出范围"}
    if fps != 24:
        return 400, {"error": "H3 固定 24fps，项目 fps 只能是 24"}
    material_mode = (body.get("material_mode") or "M2").strip().upper()
    if material_mode not in ("M0", "M1", "M2"):
        return 400, {"error": "素材形态只能是 M0 / M1 / M2"}

    PROJECTS.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(src, target)
    except Exception as e:
        shutil.rmtree(target, ignore_errors=True)
        return 500, {"error": "复制模板失败: %s" % e}
    for sub in ("05_References/characters", "05_References/scenes", "05_References/_inbox"):
        (target / sub).mkdir(parents=True, exist_ok=True)

    meta_path = target / "00_Project" / "project.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    video = meta.setdefault("video", {})
    video["width"] = width
    video["height"] = height
    video["fps"] = fps
    video["material_mode"] = material_mode
    meta["project_id"] = pid
    meta["project_name"] = name
    meta["format"] = body.get("format") or meta.get("format") or "long_video"
    meta["created_date"] = time.strftime("%Y-%m-%d")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")

    sb = target / "03_Storyboard" / "storyboard.csv"
    sb.parent.mkdir(parents=True, exist_ok=True)
    with open(sb, "w", encoding="utf-8-sig", newline="") as f:
        import csv
        w = csv.writer(f, lineterminator="\n")
        w.writerow(STORYBOARD_HEADER)

    return 200, {"ok": True, "project": {"id": pid, "name": name,
                                          "width": video["width"],
                                          "height": video["height"],
                                          "fps": video["fps"],
                                          "material_mode": video["material_mode"],
                                          "template": template}}
