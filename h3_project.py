#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MindFrame 项目模板 → MiniMax-H3 出片适配器

把 03_Storyboard/storyboard.csv 里的镜头，按 H3 的硬约束换算成可执行任务，
交给 h3_runner 出片，并把原始片段落到 08_H3_Raw_Output。

子命令：
  new    从模板新建项目
  plan   分镜 → 07_H3_Jobs/jobs.jsonl（含分段、seed、首帧、串联关系）
  check  校验项目与分镜，出片前先跑这个
  run    plan + 调 h3_runner + 归档到 08_H3_Raw_Output
  status 查看任务与产物状态

约束来源：token 预算 60000、帧数 17k+5、720p 单段上限 56 帧（2.33 s）。
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import h3_core as core  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_ROOT = os.path.join(HERE, "templates")
PROJECT_ROOT = os.path.join(HERE, "projects")
RUNNER = os.path.join(HERE, "h3_runner.py")

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def log(msg=""):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg) if msg else "")


# ---------------------------------------------------------------- 工具
def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def truthy(v):
    return str(v or "").strip().lower() in ("1", "true", "yes", "y", "是", "on")


def parse_tc(text):
    s = (text or "").strip()
    if not s:
        return None
    parts = s.split(":")
    try:
        nums = [float(x) for x in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 4:
        return nums[0] * 3600 + nums[1] * 60 + nums[2] + nums[3] / 24.0
    if len(nums) == 1:
        return nums[0]
    return None


def shot_duration(row):
    v = (row.get("duration_sec") or "").strip()
    if v:
        try:
            return float(v)
        except ValueError:
            pass
    start = parse_tc(row.get("start_timecode"))
    end = parse_tc(row.get("end_timecode"))
    if start is not None and end is not None and end > start:
        return end - start
    return None


def stable_seed(project_id, job_id):
    h = hashlib.sha1(("%s|%s" % (project_id, job_id)).encode("utf-8")).hexdigest()
    return int(h[:8], 16) % (2 ** 31 - 1)


def picture_tags(prompt):
    return sorted(set(int(x) for x in re.findall(r"<Picture\s+(\d+)>", prompt or "")))


def shot_word_count(prompt):
    m = re.search(r"(?ims)^(?:TIMELINE|detailed_description):\s*(.*?)(?=^[A-Za-z_]+:\s*$|\Z)", prompt or "")
    body = m.group(1) if m else (prompt or "")
    return len(re.findall(r"[A-Za-z]+", body))


def dialogue_seconds(text):
    text = (text or "").strip()
    if not text:
        return 0.0
    zh = len(re.findall(r"[\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z]+", text))
    return zh / 4.1 + words / 2.5


def frame_instruction(length, has_last):
    end = length / 24.0
    if has_last:
        return ("How the reference pictures align with the target video — "
                "Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; "
                "Picture 2 aligns with the %.2f-second mark of the target video." % end)
    return ("For the target video, at 0.00 seconds into the target video, "
            "<Picture 1> (from Shot 1) is fully referenced.")


def compose_prompt(row, project):
    explicit = (row.get("h3_prompt") or "").strip()
    if explicit:
        return explicit
    parts = []
    action = (row.get("visual_action") or "").strip()
    if action:
        parts.append(action)
    cam = ", ".join(x for x in [(row.get("camera_angle") or "").strip(),
                                (row.get("camera_move") or "").strip()] if x)
    if cam:
        parts.append("Camera: " + cam)
    loc = (row.get("location") or "").strip()
    if loc:
        parts.append("Location: " + loc)
    chars = (row.get("characters") or "").strip()
    if chars:
        parts.append("Characters: " + chars)
    mood = (row.get("expression_emotion") or "").strip()
    if mood:
        parts.append("Mood: " + mood)
    style = (row.get("visual_style_notes") or "").strip() or \
        ((project.get("visual_style") or {}).get("style_description") or "").strip()
    if style:
        parts.append("Style: " + style)

    # 台词：按官方语法 (S1) + 音色 + <d>[语言] 原话</d>
    # 旧实现完全不把 dialogue_or_vo 写进提示词，等于 CLI 出片没有台词。
    dlg = (row.get("dialogue_or_vo") or "").strip()
    if dlg:
        if "<d>" in dlg:
            parts.append(dlg)
        else:
            speaker = (row.get("h3_speaker") or "S1").strip() or "S1"
            voice = (row.get("h3_voice") or "").strip()
            lang = "Chinese" if re.search(r"[\u4e00-\u9fff]", dlg) else "English"
            who = "(%s)" % speaker
            if voice:
                who += " with %s" % voice
            parts.append("%s says: <d>[%s] %s</d>" % (who, lang, dlg))

    cleaned = [p.rstrip("。！？.") for p in parts if p]
    text = ""
    for _i, _seg in enumerate(cleaned):
        if _i == 0:
            text = _seg
        elif re.search(r"[\u4e00-\u9fff]$", cleaned[_i - 1]):
            text += " " + _seg          # 中文句尾不再补英文句点
        else:
            text += ". " + _seg
    if not text:
        text = (row.get("notes") or "").strip()
    if len(text) > 7000:
        text = text[:7000].rsplit(" ", 1)[0]
    return text


def find_first_frame(project_dir, shot_id):
    d = os.path.join(project_dir, "06_First_Frames")
    if not os.path.isdir(d):
        return None
    exact = os.path.join(d, "%s_firstframe_v001.png" % shot_id)
    if os.path.isfile(exact):
        return exact
    for name in sorted(os.listdir(d)):
        if name.startswith(shot_id) and name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            return os.path.join(d, name)
    return None


def resolve_image(row, project_dir, shot_id):
    explicit = (row.get("h3_first_frame") or "").strip()
    if explicit:
        p = explicit if os.path.isabs(explicit) else os.path.join(project_dir, explicit)
        return os.path.abspath(p) if os.path.isfile(p) else None
    need = truthy(row.get("first_frame_required")) or \
        "i2v" in (row.get("generation_method") or "").lower() or \
        "image" in (row.get("generation_method") or "").lower()
    if not need:
        return None
    found = find_first_frame(project_dir, shot_id)
    return os.path.abspath(found) if found else None


def resolve_last_frame(row, project_dir, shot_id):
    explicit = (row.get("h3_last_frame") or "").strip()
    if explicit:
        p = explicit if os.path.isabs(explicit) else os.path.join(project_dir, explicit)
        return os.path.abspath(p) if os.path.isfile(p) else None
    d = os.path.join(project_dir, "06_First_Frames")
    if not os.path.isdir(d):
        return None
    for name in sorted(os.listdir(d)):
        if shot_id in name and "last" in name.lower() and name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            return os.path.abspath(os.path.join(d, name))
    return None


def load_storyboard(project_dir):
    path = os.path.join(project_dir, "03_Storyboard", "storyboard.csv")
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    return path, rows


# ---------------------------------------------------------------- new
def cmd_new(args):
    src = os.path.join(TEMPLATE_ROOT, "%s_template" %
                       ("long_video" if args.format == "long" else "shorts"))
    if not os.path.isdir(src):
        raise SystemExit("找不到模板: %s（先把 MindFrame 模板放到 templates/）" % src)
    dst = os.path.join(PROJECT_ROOT, args.project_id)
    if os.path.exists(dst):
        if not args.force:
            raise SystemExit("项目已存在: %s（加 --force 覆盖）" % dst)
        shutil.rmtree(dst)
    os.makedirs(PROJECT_ROOT, exist_ok=True)
    shutil.copytree(src, dst)
    pj = os.path.join(dst, "00_Project", "project.json")
    data = read_json(pj, {}) or {}
    data["project_id"] = args.project_id
    data["project_name"] = args.name or args.project_id
    data["created_date"] = time.strftime("%Y-%m-%d")
    data["status"] = "planning"
    write_json(pj, data)
    log("已创建项目: %s" % dst)
    log("下一步：")
    log("  1) 填 03_Storyboard/storyboard.csv（每行一个镜头）")
    log("  2) 首帧图放 06_First_Frames/%s_firstframe_v001.png" % "SH001")
    log("  3) python3 h3_project.py check %s" % os.path.relpath(dst, HERE))
    log("  4) python3 h3_project.py run  %s" % os.path.relpath(dst, HERE))
    return 0


# ---------------------------------------------------------------- plan
def resolve_refs(row, project_dir):
    """把 h3_refs / reference_asset_ids 解析成参考图绝对路径。

    支持绝对/相对项目路径，或资产 ID（CHAR_001.front / LOC_002.wide）。
    """
    raw = (row.get("h3_refs") or row.get("reference_asset_ids") or "").strip()
    if not raw:
        return [], []
    paths, missing = [], []
    for token in [x.strip() for x in raw.replace("；", ";").split(";") if x.strip()]:
        cand = token if os.path.isabs(token) else os.path.join(project_dir, token)
        if os.path.isfile(cand):
            paths.append(os.path.abspath(cand))
            continue
        if "." in token:
            owner, variant = token.rsplit(".", 1)
            hits = []
            for sub in ("characters", "scenes"):
                hits += glob.glob(os.path.join(project_dir, "05_References", sub,
                                               owner, variant + ".*"))
            hits = [h for h in hits if os.path.isfile(h)]
            if hits:
                paths.append(os.path.abspath(hits[0]))
                continue
        missing.append(token)
    return paths, missing




def resolve_media_list(raw, project_dir):
    paths, missing = [], []
    for token in [x.strip() for x in (raw or "").replace("；", ";").split(";") if x.strip()]:
        cand = token if os.path.isabs(token) else os.path.join(project_dir, token)
        if os.path.isfile(cand):
            paths.append(os.path.abspath(cand))
        else:
            missing.append(token)
    return paths, missing


def build_plan(project_dir, enhance=False, default_steps=6, chain=True,
               max_segments=24, align=32, continuation="frame", overlap="22"):
    project = read_json(os.path.join(project_dir, "00_Project", "project.json"))
    if not project:
        raise SystemExit("缺少 00_Project/project.json")
    video = project.get("video") or {}
    base_w = int(video.get("width") or 1280)
    base_h = int(video.get("height") or 720)
    fps = float(video.get("fps") or 24)
    pid = project.get("project_id") or os.path.basename(project_dir)
    material_mode = (video.get("material_mode") or "M2").strip().upper()
    locked_slots = [str(x).strip() for x in (video.get("ref_slots") or []) if str(x).strip()]
    slot_warned = False
    if material_mode not in ("M0", "M1", "M2"):
        warns.append("项目素材形态 %s 非法，按 M2 处理" % material_mode)
        material_mode = "M2"

    _, rows = load_storyboard(project_dir)
    jobs, index, problems, warns = [], [], [], []
    ref_orders = []
    seen = set()

    for i, row in enumerate(rows, 1):
        shot = (row.get("shot_id") or "").strip()
        if not shot:
            problems.append("第 %d 行缺少 shot_id" % i)
            continue
        if shot in seen:
            problems.append("shot_id 重复: %s" % shot)
            continue
        seen.add(shot)

        dur = shot_duration(row)
        if dur is None or dur <= 0:
            problems.append("%s 缺少有效时长（duration_sec 或 起止时间码）" % shot)
            continue

        try:
            w = int((row.get("h3_width") or base_w))
            h = int((row.get("h3_height") or base_h))
        except ValueError:
            problems.append("%s 的 h3_width/h3_height 不是整数" % shot)
            continue
        need_img = truthy(row.get("first_frame_required")) or \
            "i2v" in (row.get("generation_method") or "").lower() or \
            "image" in (row.get("generation_method") or "").lower()
        if w % align or h % align:
            warns.append("%s 分辨率 %dx%d 不是 %d 的倍数，自动对齐为 %dx%d"
                         % (shot, w, h, align, core.align_to(w, align),
                            core.align_to(h, align)))
        wa, ha = core.align_to(w, align), core.align_to(h, align)
        # 图生视频的 first_frame 走 2x2 patch，空间网格必须为偶数 → 宽高需 32 对齐
        if need_img and ((wa // 16) % 2 or (ha // 16) % 2):
            problems.append("%s 是图生视频，但 %dx%d 的空间网格为奇数（需 32 对齐）；"
                            "改用 1280x736 或 1280x704" % (shot, wa, ha))

        prompt = compose_prompt(row, project)
        if not prompt:
            problems.append("%s 没有可用提示词（visual_action / h3_prompt 都为空）" % shot)
            continue
        status = (row.get("h3_prompt_status") or "").strip().lower()
        if status and status not in ("approved", "ready", "ok", "done"):
            warns.append("%s 的 h3_prompt_status=%s，尚未审核" % (shot, status))

        image = resolve_image(row, project_dir, shot)
        last = resolve_last_frame(row, project_dir, shot)
        refs, missing_refs = resolve_refs(row, project_dir)
        if missing_refs:
            warns.append("%s 有未解析的参考资产: %s" % (shot, ",".join(missing_refs)))
        if refs and "subject_definitions:" not in prompt:
            warns.append("%s 有参考图但提示词不是官方六段式；建议用 "
                         "h3_prompt.build_ref2va 生成（否则模型可能把参考图当素材板）" % shot)
        if refs and not (row.get("reference_roles") or "").strip():
            warns.append("%s 参考图未声明用途（reference_roles），建议补 role/locks/not_control" % shot)
        raw_refs = [x.strip() for x in (row.get("reference_asset_ids") or row.get("h3_refs") or "").replace("；", ";").split(";") if x.strip()]
        if locked_slots:
            if raw_refs and raw_refs != locked_slots:
                problems.append("%s 图槽顺序与全片锁定不一致（锁定 %s / 本镜 %s）" % (shot, " → ".join(locked_slots), " → ".join(raw_refs)))
            elif not raw_refs:
                warns.append("%s 全片图槽已锁定，但本镜没有参考图，未使用图槽" % shot)
        elif raw_refs and not slot_warned:
            warns.append("全片图槽未锁定；建议在分镜检查器点「锁定全片图槽」，避免跨段换脸")
            slot_warned = True
        if last and not image:
            warns.append("%s 有尾帧但缺少首帧，已忽略尾帧" % shot)
            last = None
        if refs and last:
            warns.append("%s 首尾帧与参考资产互斥，已忽略参考资产（保留 first/last frame）" % shot)
            refs = []
        if refs:
            image = None
            need_img = False
            if len(refs) > 9:
                problems.append("%s 参考图超过 9 张" % shot)
        if material_mode == "M0":
            if refs:
                warns.append("%s 项目声明 M0（纯提示词），已忽略 %d 张参考图" % (shot, len(refs)))
                refs = []
            if image or last:
                warns.append("%s 项目声明 M0（纯提示词），已忽略首/尾帧" % shot)
                image = None
                last = None
                need_img = False
        elif material_mode == "M1" and refs:
            warns.append("%s 项目声明 M1（编号占位），参考图已解析为实图；可改 M2" % shot)

        ref_audios, miss_a = resolve_media_list(row.get("h3_ref_audios"), project_dir)
        ref_videos, miss_v = resolve_media_list(row.get("h3_ref_videos"), project_dir)
        if miss_a:
            warns.append("%s 未找到参考音频: %s" % (shot, ",".join(miss_a)))
        if miss_v:
            warns.append("%s 未找到参考视频: %s" % (shot, ",".join(miss_v)))
        if (ref_audios or ref_videos) and not refs:
            warns.append("%s 有参考音视频但没有参考图，Ref2VA 需要至少 1 张参考图" % shot)
        # ---- P6.3 六条出片闸门 ----
        tags = picture_tags(prompt)
        roles_raw = (row.get("reference_roles") or "").strip()
        if roles_raw:
            try:
                json.loads(roles_raw)
            except Exception:
                warns.append("%s 的 reference_roles 不是合法 JSON" % shot)
        if refs:
            if tags and max(tags) > len(refs):
                problems.append("%s 提示词引用 <Picture %d>，但只绑了 %d 张参考图" % (shot, max(tags), len(refs)))
            if not tags:
                warns.append("%s 有 %d 张参考图，但提示词没有 <Picture n> 指代" % (shot, len(refs)))
            if tags and len(tags) < len(refs):
                warns.append("%s 绑了 %d 张参考图，提示词只引用 %d 张，可能有未使用图" % (shot, len(refs), len(tags)))
        elif tags:
            problems.append("%s 提示词引用 <Picture n>，但没有绑定参考图" % shot)

        dlg = (row.get("dialogue_or_vo") or "").strip()
        if dlg:
            need = dialogue_seconds(dlg) + (1.3 if image else 0.2)
            if need > dur * 1.4:
                problems.append("%s 台词约需 %.1fs（含起音），镜头只有 %.2fs，必然装不下" % (shot, need, dur))
            elif need > dur * 1.05:
                warns.append("%s 台词约需 %.1fs（含起音），镜头 %.2fs，建议精简或延长" % (shot, need, dur))

        cast = [x for x in re.split(r"[;,，；]", row.get("characters") or "") if x.strip()]
        beats_n = len(re.findall(r"\b\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?s\s*:", prompt))
        if beats_n > 3:
            warns.append("%s 单镜 %d 拍，H3 容易丢表情/动作，建议压到 3 拍以内或拆镜" % (shot, beats_n))
        if len(cast) > 2:
            warns.append("%s 单镜有 %d 个角色，H3 建议同框不超过 2 个；群戏请拆镜或写成背景" % (shot, len(cast)))
        if re.search(r"slow\s*motion|slow-mo|hit-stop|dolly\s*zoom|crane\s*shot|升格|滑动变焦", prompt, re.I):
            warns.append("%s 含 H3 不擅长的运镜（升格/滑动变焦/摇臂），建议换普通推拉" % shot)
        if re.search(r"steps? through|walks? through|穿过|穿门", prompt, re.I):
            warns.append("%s 含穿门/穿窗动作，H3 容易把人渲染成半透明融化" % shot)
        body_no_d = re.sub(r"<d>.*?</d>", "", prompt, flags=re.S)
        zh_body = len(re.findall(r"[\u4e00-\u9fff]", body_no_d))
        if zh_body > 8:
            warns.append("%s 正文有 %d 个中文字符（<d> 外），H3 正文建议全英文" % (shot, zh_body))
        if ha > wa and len(cast) >= 3:
            low = prompt.lower()
            if not any(k in prompt for k in ("前", "后", "左", "右", "纵深", "两排", "错开")) and                not any(k in low for k in ("foreground", "background", "depth", "row", "left", "right")):
                warns.append("%s 是 9:16 三人以上群戏，但没有站位/前后纵深描述" % shot)

        # 词数：官方 Ref2VA 的 detailed_description 建议 350–500 词；
        # 旧规则"超过 100 词硬拦截"会误杀正确写法，改为提示。
        wc = shot_word_count(prompt)
        if refs:
            if wc > 500:
                warns.append("%s 单镜 %d 词，超过官方 Ref2VA 建议的 350–500，可能稀释重点" % (shot, wc))
            elif wc > 100:
                warns.append("%s 单镜 %d 词（>100）：官方 Ref2VA 建议 350–500，已不再拦截；"
                             "若丢机位再按拍拆镜" % (shot, wc))
            elif 0 < wc < 35:
                warns.append("%s 单镜只有 %d 词，可能交代过薄（<35）" % (shot, wc))
        else:
            if wc > 100:
                warns.append("%s 单镜 %d 词（>100）：无参考图模式建议 45–70 词，过长易丢机位" % (shot, wc))
            elif wc > 75:
                warns.append("%s 单镜 %d 词，超过健康区 45–70，建议压缩" % (shot, wc))
            elif 0 < wc < 35:
                warns.append("%s 单镜只有 %d 词，可能交代过薄（<35）" % (shot, wc))

        if need_img and not image:
            problems.append("%s 标记需要首帧，但 06_First_Frames 里找不到图" % shot)

        mode = (row.get("h3_mode") or "").strip().lower()
        use_lora = True
        if mode == "fast":
            steps = 4
        elif mode == "balanced":
            steps = 8
        elif mode == "quality":
            steps = 20
            use_lora = False
        else:
            if mode:
                warns.append("%s 的 h3_mode=%s 非法，按 custom 处理" % (shot, mode))
                mode = "custom"
            try:
                steps = int(row.get("h3_steps") or default_steps)
            except ValueError:
                steps = default_steps

        frames = int(round(dur * fps))
        try:
            if continuation == "prefix":
                lengths = core.split_prefix(frames, wa, ha, overlap=int(overlap),
                                            max_segments=max_segments)
            else:
                lengths = core.split_lengths(frames, wa, ha, max_segments=max_segments)
        except Exception as e:
            problems.append("%s 无法分段: %s" % (shot, e))
            continue
        if len(lengths) > 1:
            warns.append("%s 目标 %.2fs 超过单段上限，拆成 %d 段"
                         % (shot, dur, len(lengths)))
        if (wa, ha) != (w, h):
            warns.append("%s 生成尺寸 %dx%d 与项目目标 %dx%d 不同，交付时需裁剪或缩放"
                         % (shot, wa, ha, w, h))

        if refs:
            ref_orders.append(tuple(os.path.basename(x) for x in refs))

        prev_id = None
        freeze_warned = False
        for k, length in enumerate(lengths):
            seg_id = "%s-%s" % (shot, LETTERS[k]) if k < len(LETTERS) else \
                "%s-%s%d" % (shot, LETTERS[k % 26], k // 26)
            seed = int(row.get("h3_seed") or 0) if (row.get("h3_seed") or "").strip() else \
                stable_seed(pid, seg_id)
            if not freeze_warned and (last or (chain and prev_id)) and \
               not re.search(r"movement stops|holds? still|stays? still|freeze|定格", prompt, re.I):
                warns.append("%s 有尾帧/尾帧承接，但正文没有定格句（movement stops / holds still）" % shot)
                freeze_warned = True
            seg_prompt = prompt
            if not refs and (image or (chain and prev_id)):
                if not prompt.lstrip().startswith(("How the reference pictures align", "For the target video")):
                    seg_prompt = frame_instruction(length, bool(image and last)) + "\n\n" + prompt
            job = {
                "id": seg_id,
                "prompt": seg_prompt,
                "width": wa, "height": ha, "length": length,
                "steps": steps, "seed": seed, "use_lora": use_lora,
                "h3_mode": mode or "custom",
                "prefix": "h3_%s_%s" % (core.slugify(pid, 20), core.slugify(shot, 12)),
                "enhance": truthy(row.get("h3_enhance")) or enhance,
            }
            if refs:
                job["refs"] = refs
                job["mode"] = "r2v"
                # 逐镜参考图缩放策略：max 保身份细节，match 缩到视频面积；默认 match
                ref_size = (row.get("h3_ref_image_size") or "").strip()
                if ref_size in ("max", "match"):
                    job["ref_image_size"] = ref_size
                if ref_audios:
                    job["ref_audios"] = ref_audios
                if ref_videos:
                    job["ref_videos"] = ref_videos
            elif continuation == "prefix" and len(lengths) > 1:
                if k == 0:
                    job["save_latent"] = "h3ctx_%s_%s" % (
                        core.slugify(pid, 20), core.slugify(shot, 12))
                    if image:
                        job["image"] = image
                else:
                    job["continuation_from"] = prev_id
                    job["continuation_frames"] = str(overlap)
            elif image:
                job["image"] = image
                if last:
                    job["last_frame"] = last
                    job["mode"] = "fl2v"
            elif chain and prev_id:
                job["chain_from"] = prev_id
            jobs.append(job)
            index.append({
                "shot_id": shot, "segment_id": seg_id,
                "shot_duration_sec": round(dur, 3),
                "width": wa, "height": ha, "length": length,
                "clip_seconds": round(length / fps, 2),
                "tokens": core.est_tokens(wa, ha, length),
                "seed": seed,
                "mode": ("prefix" if job.get("continuation_from")
                         else "r2v" if refs else
                         ("fl2v" if (image and last) else
                          ("i2v" if image else
                           ("chain" if job.get("chain_from") else "t2v")))),
                "h3_mode": mode or "custom", "steps": steps, "use_lora": use_lora,
                "chain_from": job.get("chain_from") or "",
                "first_frame": image or "",
                "last_frame": last or "",
                "refs": len(refs),
                "ref_audios": len(ref_audios),
                "ref_videos": len(ref_videos),
                "prompt_status": (row.get("h3_prompt_status") or "").strip(),
                "prompt": seg_prompt,
                "words": wc,
            })
            prev_id = seg_id

    if len(set(ref_orders)) > 1:
        warns.append("全片参考图槽顺序不一致（%d 种），H3 跨段容易换脸/贴错图；建议全片固定同一顺序、每段全挂" % len(set(ref_orders)))

    return {
        "project": project, "project_id": pid, "fps": fps,
        "material_mode": material_mode,
        "jobs": jobs, "index": index,
        "problems": problems, "warnings": warns,
    }


def est_minutes(tokens):
    # 720p 50,400 tokens 实测 4.3–5.3 分钟；按 4.8 分钟线性折算，下限 2 分钟
    return max(2.0, tokens / 50400.0 * 4.8)


def write_plan(project_dir, planned):
    jobs_dir = os.path.join(project_dir, "07_H3_Jobs")
    os.makedirs(jobs_dir, exist_ok=True)
    jobs_path = os.path.join(jobs_dir, "jobs.jsonl")
    with open(jobs_path, "w", encoding="utf-8") as f:
        for j in planned["jobs"]:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")

    idx_path = os.path.join(jobs_dir, "job_index.csv")
    cols = ["shot_id", "segment_id", "shot_duration_sec", "width", "height",
            "length", "clip_seconds", "tokens", "seed", "mode", "chain_from",
            "first_frame", "last_frame", "refs", "ref_audios", "ref_videos",
            "prompt_status", "prompt", "words"]
    # 计划行可能随时新增字段（steps / h3_mode / use_lora ...），
    # 这里按出现顺序补列，避免 DictWriter 因缺列而整体失败。
    for _r in planned["index"]:
        for _k in _r:
            if _k not in cols:
                cols.append(_k)
    with open(idx_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in planned["index"]:
            w.writerow(r)

    total_tokens = sum(r["tokens"] for r in planned["index"])
    total_min = sum(est_minutes(r["tokens"]) for r in planned["index"])
    lines = ["# H3 任务计划", "",
             "项目：%s" % planned["project_id"],
             "镜头 %d 个 → 任务 %d 条，总时长约 %.1f 秒，总 tokens %d，预计 %d–%d 分钟" % (
                 len({r["shot_id"] for r in planned["index"]}),
                 len(planned["index"]),
                 sum(r["clip_seconds"] for r in planned["index"]),
                 total_tokens, int(total_min * 0.9), int(total_min * 1.15)),
             "",
             "| 镜头 | 片段 | 分辨率 | 帧数 | 秒 | tokens | 模式 | seed |",
             "|---|---|---|---|---|---|---|---|"]
    for r in planned["index"]:
        lines.append("| %s | %s | %dx%d | %d | %.2f | %d | %s | %d |" % (
            r["shot_id"], r["segment_id"], r["width"], r["height"],
            r["length"], r["clip_seconds"], r["tokens"], r["mode"], r["seed"]))
    if planned["warnings"]:
        lines += ["", "## 提醒", ""] + ["- " + x for x in planned["warnings"]]
    if planned["problems"]:
        lines += ["", "## 阻塞", ""] + ["- " + x for x in planned["problems"]]
    with open(os.path.join(jobs_dir, "plan.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return jobs_path, idx_path


def cmd_plan(args):
    planned = build_plan(args.project, enhance=args.enhance,
                         default_steps=args.steps, chain=not args.no_chain,
                         max_segments=args.max_segments, align=args.align,
                         continuation=args.continuation, overlap=args.overlap)
    jobs_path, idx_path = write_plan(args.project, planned)
    log("任务：%s（%d 条）" % (jobs_path, len(planned["jobs"])))
    log("索引：%s" % idx_path)
    log("计划：%s" % os.path.join(os.path.dirname(jobs_path), "plan.md"))
    for w in planned["warnings"]:
        log("[warn] " + w)
    for p in planned["problems"]:
        log("[error] " + p)
    return 1 if planned["problems"] else 0


# ---------------------------------------------------------------- check
def cmd_check(args):
    project_dir = args.project
    errs, warns = [], []
    for i in range(16):
        d = [x for x in os.listdir(project_dir) if x.startswith("%02d_" % i)]
        if not d:
            warns.append("缺少目录 %02d_*" % i)
    required = ["00_Project/project.json", "03_Storyboard/storyboard.csv"]
    for r in required:
        if not os.path.isfile(os.path.join(project_dir, r)):
            errs.append("缺少 %s" % r)
    if errs:
        for e in errs:
            log("[error] " + e)
        return 1

    try:
        planned = build_plan(project_dir, enhance=args.enhance,
                             default_steps=args.steps,
                             chain=not args.no_chain,
                             max_segments=args.max_segments,
                             align=args.align,
                             continuation=args.continuation,
                             overlap=args.overlap)
    except Exception as e:
        log("[error] 计划生成失败: %s" % e)
        return 1
    errs += planned["problems"]
    warns += planned["warnings"]

    v = (planned["project"].get("video") or {})
    if not v.get("width") or not v.get("height"):
        errs.append("project.json 缺少 video.width / video.height")
    prod = planned["project"].get("production") or {}
    if prod.get("video_generation") and "h3" not in str(prod["video_generation"]).lower():
        warns.append("production.video_generation 不是 MiniMax-H3：%s"
                     % prod.get("video_generation"))

    mf = core.max_frames(int(v.get("width") or 1280), int(v.get("height") or 720))
    if mf < 39:
        errs.append("当前画幅单段上限只有 %d 帧（%.2f 秒），几乎不可用；建议改 720p"
                    % (mf, mf / 24.0))

    for w in warns:
        log("[warn] " + w)
    for e in errs:
        log("[error] " + e)
    if not errs:
        n_jobs = len(planned["jobs"])
        total = sum(est_minutes(r["tokens"]) for r in planned["index"])
        log("校验通过：%d 个镜头 → %d 条任务，预计 %d–%d 分钟"
            % (len({r["shot_id"] for r in planned["index"]}), n_jobs,
               int(total * 0.9), int(total * 1.15)))
    return 1 if errs else 0


# ---------------------------------------------------------------- run
def cmd_run(args):
    planned = build_plan(args.project, enhance=args.enhance,
                         default_steps=args.steps, chain=not args.no_chain,
                         max_segments=args.max_segments, align=args.align)
    if planned["problems"]:
        for p in planned["problems"]:
            log("[error] " + p)
        log("存在阻塞问题，先修分镜再跑")
        return 1
    jobs_path, idx_path = write_plan(args.project, planned)

    raw_dir = os.path.join(args.project, "08_H3_Raw_Output")
    os.makedirs(raw_dir, exist_ok=True)
    stamp = args.batch or time.strftime("%Y%m%d_%H%M%S")

    cmd = [sys.executable, RUNNER,
           "--jobs", jobs_path,
           "--out", raw_dir,
           "--batch", stamp,
           "--naming", "id_seed",
           "--align", str(args.align),
           "--timeout", str(args.timeout),
           "--cooldown", str(args.cooldown)]
    if args.enhance:
        cmd.append("--enhance")
    if args.limit:
        cmd += ["--limit", str(args.limit)]
    if args.stop_on_error:
        cmd.append("--stop-on-error")
    if args.no_start:
        cmd.append("--no-start")

    log("开始出片：%d 条任务，批次 %s" % (len(planned["jobs"]), stamp))
    log("原始片段目录：%s" % os.path.join(raw_dir, stamp))
    rc = subprocess.call(cmd)

    # 归档索引：把本批次 manifest 汇总进 07_H3_Jobs
    batch_dir = os.path.join(raw_dir, stamp)
    for name, dst in (("manifest.jsonl", "manifest_%s.jsonl" % stamp),
                      ("state.json", "state_%s.json" % stamp),
                      ("runner.log", "runner_%s.log" % stamp)):
        src = os.path.join(batch_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(args.project, "07_H3_Jobs", dst))
    frames_dir = os.path.join(batch_dir, "_frames")
    if os.path.isdir(frames_dir):
        shutil.move(frames_dir, os.path.join(args.project, "07_H3_Jobs",
                                             "frames_%s" % stamp))

    update_assembly_log(args.project, planned, batch_dir, batch=stamp)
    summarize(args.project, batch_dir)
    return rc


def update_assembly_log(project_dir, planned, batch_dir, batch=""):
    """按镜头写入 09_Shot_Assembly/assembly_log.csv；同一镜头以最新批次为准。"""
    path = os.path.join(project_dir, "09_Shot_Assembly", "assembly_log.csv")
    header = ["director_shot_id", "segment_ids", "assembly_method",
              "source_files", "assembled_file", "audio_handled_separately",
              "review_status", "notes"]
    by_shot = {}
    for r in planned["index"]:
        by_shot.setdefault(r["shot_id"], []).append(r)
    files = {}
    for n in sorted(os.listdir(batch_dir)) if os.path.isdir(batch_dir) else []:
        if n.lower().endswith(".mp4"):
            files[n.split("_seed")[0]] = n
    existing = {}
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        with open(path, "r", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("director_shot_id"):
                    existing[r["director_shot_id"]] = r
    for shot, items in by_shot.items():
        segs = [x["segment_id"] for x in items]
        srcs = [os.path.join(batch_dir, files.get(s, "")) for s in segs]
        srcs = [s for s in srcs if os.path.isfile(s)]
        method = "chain-first-frame" if len(segs) > 1 else "single"
        existing[shot] = {
            "director_shot_id": shot,
            "segment_ids": ";".join(segs),
            "assembly_method": method,
            "source_files": ";".join(os.path.relpath(s, project_dir) for s in srcs),
            "assembled_file": "",
            "audio_handled_separately": "true",
            "review_status": "pending",
            "notes": ("batch=%s" % batch) if len(segs) == 1 else
                     ("batch=%s；多段需按顺序拼接并裁掉多余帧" % batch),
        }
    if not existing:
        return
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        for shot in sorted(existing):
            w.writerow(existing[shot])


def summarize(project_dir, batch_dir):
    manifest = os.path.join(batch_dir, "manifest.jsonl")
    if not os.path.isfile(manifest):
        log("没有找到 manifest，无法汇总")
        return
    done = failed = 0
    files = []
    with open(manifest, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if r.get("status") == "done":
                done += 1
                files += r.get("outputs") or []
            else:
                failed += 1
    log("批次完成：成功 %d / 失败 %d" % (done, failed))
    for p in files:
        log("  " + os.path.relpath(p, project_dir))


def cmd_status(args):
    jobs_dir = os.path.join(args.project, "07_H3_Jobs")
    idx = os.path.join(jobs_dir, "job_index.csv")
    if not os.path.isfile(idx):
        log("还没有生成的计划，先运行 plan")
        return 1
    with open(idx, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    raw = os.path.join(args.project, "08_H3_Raw_Output")
    have = set()
    if os.path.isdir(raw):
        for root, _dirs, names in os.walk(raw):
            for n in names:
                if n.lower().endswith(".mp4"):
                    have.add(n.split("_seed")[0])
    ok = sum(1 for r in rows if r["segment_id"] in have)
    log("任务 %d 条，已出片 %d 条，待出 %d 条" % (len(rows), ok, len(rows) - ok))
    for r in rows:
        flag = "OK " if r["segment_id"] in have else "-- "
        log("%s %-10s %dx%d %3d帧 %s" % (flag, r["segment_id"], int(r["width"]),
                                         int(r["height"]), int(r["length"]),
                                         r["mode"]))
    return 0


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(
        description="MindFrame 项目模板 → MiniMax-H3 出片适配器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_new = sub.add_parser("new", help="从模板新建项目")
    p_new.add_argument("project_id", help="如 MF-2026-001_MyFilm")
    p_new.add_argument("--format", choices=["long", "shorts"], default="long")
    p_new.add_argument("--name", default="")
    p_new.add_argument("--force", action="store_true")
    p_new.set_defaults(func=cmd_new)

    for name, fn in (("plan", cmd_plan), ("check", cmd_check),
                     ("run", cmd_run)):
        p = sub.add_parser(name)
        p.add_argument("project", help="项目目录")
        p.add_argument("--enhance", action="store_true",
                       help="用 Qwen3-VL 扩写提示词（需 8080 已启动）")
        p.add_argument("--steps", type=int, default=6)
        p.add_argument("--no-chain", action="store_true",
                       help="多段镜头不做首帧串联")
        p.add_argument("--max-segments", type=int, default=24)
        p.add_argument("--continuation", choices=("frame", "prefix"),
                       default="frame",
                       help="多段续接：frame=尾帧当首帧（默认）；prefix=AV latent 续接")
        p.add_argument("--overlap", choices=("5", "22", "39"), default="22",
                       help="prefix 模式的受保护重叠帧数")
        p.add_argument("--align", type=int, choices=(16, 32), default=32,
                       help="32 最稳（图生视频必须）；16 仅纯文生视频可用")
        if name == "run":
            p.add_argument("--batch", default="")
            p.add_argument("--timeout", type=int, default=5400)
            p.add_argument("--cooldown", type=int, default=5)
            p.add_argument("--limit", type=int, default=0)
            p.add_argument("--stop-on-error", action="store_true")
            p.add_argument("--no-start", action="store_true")
        p.set_defaults(func=fn)

    p_st = sub.add_parser("status")
    p_st.add_argument("project")
    p_st.set_defaults(func=cmd_status)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
