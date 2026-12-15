#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""H3 官方提示词格式：生成器 + 校验器

依据：官方 `skills/h3-prompt-writing`（见 H3官方提示词-学习与差距.md）
- Ref2VA 六段式，顺序固定：
  subject_definitions / summary / retention_analysis /
  detailed_description / overall_soundscape / non_diegetic_music
- 台词语法：(S1) with <音色> says: <d>[English] ...</d>
- 关键帧三法：I2VA / FL2VA / L2VA 的对齐句

用法：
  python3 h3_prompt.py demo
  python3 h3_prompt.py check 提示词.txt --refs 3
"""
import argparse
import json
import re
import sys

SECTIONS = ["subject_definitions", "summary", "retention_analysis",
            "detailed_description", "overall_soundscape", "non_diegetic_music"]

TASKS = ("keyframe completion", "reference generation", "video editing",
         "video continuation", "audio reuse", "audio reference")
RETENTION_IMAGE = ("fully_preserved", "partially_preserved",
                   "attribute_transfer", "weak_reference")
RETENTION_AUDIO = ("fully_copy", "partially_copy", "reference", "weak_reference")


def _line(text, section):
    """取某段正文（到下一个 'xxx:' 段头为止）。"""
    m = re.search(r"(?ims)^%s:\s*\n?(.*?)(?=^[a-z_]+:\s*$|\Z)" % section,
                  text or "")
    return m.group(1).strip() if m else ""


def build_ref2va(subjects, task, summary, retention, description,
                 soundscape, music="N/A"):
    """按官方顺序拼六段式。

    subjects     : list[str]，每项是主体描述（可省略 "<Subject N> is" 前缀）
    task         : TASKS 之一，写进 summary 的方括号
    summary      : 一句总述（不含方括号）
    retention    : list[str]，形如 "<Subject 1> (appears in [Shot 1]): fully_preserved - ..."
    description  : detailed_description 正文（含 [Shot 1] 等）
    soundscape   : 1–4 句环境/动作/非语言人声
    music        : 1–3 句配乐；没有就 "N/A"
    """
    if task not in TASKS:
        raise ValueError("task 必须是 %s 之一" % " / ".join(TASKS))
    out = ["subject_definitions:"]
    for i, s in enumerate(subjects or [], 1):
        s = (s or "").strip()
        if not re.match(r"(?i)^<subject\s+\d+>", s):
            s = "<Subject %d> is %s" % (i, s)
        out.append(s)
    out += ["", "summary:", "[%s] %s" % (task, (summary or "").strip())]
    out += ["", "retention_analysis:"]
    out += [r.strip() for r in (retention or [])]
    out += ["", "detailed_description:", (description or "").strip()]
    out += ["", "overall_soundscape:", (soundscape or "").strip() or "N/A"]
    out += ["", "non_diegetic_music:", (music or "").strip() or "N/A"]
    return "\n".join(out)


def build_dialogue(speaker, text, voice="", lang=None, offscreen=False,
                   cutoff=False):
    """(S1) with <音色> says: <d>[English] ...</d>；截断加 <cutoff>。"""
    text = (text or "").strip()
    if lang is None:
        lang = "Chinese" if re.search(r"[\u4e00-\u9fff]", text) else "English"
    head = "(%s)" % speaker
    if voice:
        head += " with %s" % voice
    verb = "says in an off-screen voiceover:" if offscreen else "says:"
    tag = "<d>[%s] %s" % (lang, text)
    if cutoff:
        tag += " <cutoff>"
    return "%s %s %s</d>" % (head, verb, tag)


def keyframe_instruction(mode, marks, duration=None):
    """I2VA / FL2VA / L2VA 的对齐句（放整段第一行 + 空行）。

    marks: [(picture_no, seconds), ...]；I2VA 传 [(1, 0.0)]
    """
    if mode == "i2va":
        return ("For the target video, at 0.00 seconds into the target video, "
                "<Picture 1> (from [Shot 1]) is fully referenced.")
    if mode == "fl2va":
        a, b = marks[0], marks[1]
        return ("How the reference pictures align with the target video — "
                "Picture %d (from Shot 1) aligns with the %.2f-second mark of "
                "the target video; Picture %d (from Shot 1) aligns with the "
                "%.2f-second mark of the target video."
                % (a[0], a[1], b[0], b[1]))
    if mode == "l2va":
        a = marks[0]
        return ("How the reference pictures align with the target video — "
                "<Picture %d> (from [Shot 1]) aligns with the %.2f-second "
                "mark of the target video." % (a[0], a[1]))
    raise ValueError("mode 只能是 i2va / fl2va / l2va")


def validate(prompt, n_refs=None, check_words=True):
    """返回 {errors, warnings, stats}；errors 非空即不该提交。"""
    text = prompt or ""
    errors, warns = [], []

    idx = dict((s, text.find(s + ":")) for s in SECTIONS)
    missing = [s for s in SECTIONS if idx[s] < 0]
    if missing:
        errors.append("缺少段落: " + ", ".join(missing))
    elif [idx[s] for s in SECTIONS] != sorted(idx[s] for s in SECTIONS):
        errors.append("六段顺序不对，官方要求 " + " → ".join(SECTIONS))

    m = re.search(r"(?ims)^summary:\s*\n?\s*\[([^\]]+)\]", text)
    if not m:
        errors.append("summary 缺少 [任务类型] 前缀（如 [reference generation]）")
    elif not any(m.group(1).strip().startswith(t) for t in TASKS):
        warns.append("summary 任务类型不在官方清单：%s" % m.group(1))

    subs = sorted(set(int(x) for x in re.findall(r"<Subject\s+(\d+)>", text)))
    if subs:
        if subs != list(range(1, len(subs) + 1)):
            errors.append("<Subject N> 编号不连续: %s" % subs)
        if n_refs is not None and len(subs) != n_refs:
            errors.append("<Subject N> 有 %d 个，但参考图是 %d 张（必须一一对应）"
                          % (len(subs), n_refs))

    subj_sec = _line(text, "subject_definitions")
    if "<Picture" in subj_sec and "<Subject" not in subj_sec:
        warns.append("subject_definitions 里用了 <Picture N>；Ref2VA 应使用 "
                     "<Subject N>，<Picture N> 只留给真正的关键帧")

    ret = _line(text, "retention_analysis")
    if ret:
        if not any(k in ret for k in RETENTION_IMAGE + RETENTION_AUDIO):
            warns.append("retention_analysis 没有官方标记词（fully_preserved 等）")
        for i in subs:
            if "<Subject %d>" % i not in ret:
                warns.append("retention_analysis 没提到 <Subject %d>" % i)

    if "<d>" in text:
        for ln in text.splitlines():
            if "<d>" not in ln:
                continue
            if not re.search(r"\(S\d+(?:\s*,\s*S\d+)*\)", ln):
                errors.append("台词行缺 (S1) 发言人 ID：%s" % ln.strip()[:80])
            if not re.search(r"<d>\[(?:English|Chinese|Japanese|Korean|Spanish|French)\]", ln):
                warns.append("台词 <d> 内缺语言标签：%s" % ln.strip()[:80])
        if "<cutoff>" in text and "(cutoff)" in text:
            warns.append("截断应写 <cutoff>，不是 (cutoff)")

    ss = _line(text, "overall_soundscape")
    if "<d>" in ss or re.search(r"\bsays\b", ss):
        errors.append("台词不能写进 overall_soundscape（声音要分三层）")

    dd = _line(text, "detailed_description")
    wc = len(re.findall(r"[A-Za-z]+", dd))
    warnings_words = []
    if check_words:
        if wc and wc < 250:
            warnings_words.append("detailed_description 只有 %d 词，官方 Ref2VA 建议 350–500" % wc)
        elif wc > 600:
            warnings_words.append("detailed_description %d 词，超过官方建议上限 600" % wc)
    warns += warnings_words

    return {"errors": errors, "warnings": warns,
            "stats": {"subjects": len(subs), "desc_words": wc,
                      "sections_found": sum(1 for s in SECTIONS if idx[s] >= 0)}}


DEMO = build_ref2va(
    ["the coconut-headed man in <Picture 1>, wearing a white tee and a dark "
     "green apron, with a low, even male voice in his thirties",
     "the strawberry-skinned young woman in <Picture 2>, with a human face, "
     "long red-brown wavy hair, a small leaf crown and a pale pink dress"],
    "reference generation",
    "The target video is a five-and-a-half-second single take. The man closes "
    "the freezer's glass door on the woman and speaks one line through it.",
    ["<Subject 1> (appears in [Shot 1]): fully_preserved - face, coconut head "
     "shape, apron and proportions stay identical to <Picture 1>.",
     "<Subject 2> (appears in [Shot 1]): fully_preserved - human face, red "
     "seeded skin, leaf crown and pink dress stay identical to <Picture 2>."],
    "Live-action, cinematic, warm tungsten interior with cool blue spill from "
    "the freezer.\n[Shot 1] A static medium shot holds both subjects, the man "
    "at the left third beside the counter, the woman at the right third at the "
    "open glass-door freezer, her right foot already on the cold shelf. The "
    "camera holds a static shot with small amplitude as she lifts her left "
    "foot onto the shelf and turns her shoulders toward him. The man steps to "
    "the door, takes the handle at its right edge and swings the single glass "
    "panel shut on its left hinge, then presses his palm flat against the "
    "glass. He looks at her face through the pane and says in a low, even, "
    "unhurried voice (S1): <d>[English] Just chill for a sec, will you?</d>",
    "A chest freezer compressor hums steadily beneath the room tone. A rubber "
    "sole scrapes on the cold shelf, the glass door swings with a soft hinge "
    "hiss, and a palm lands flat on the pane with a light thud.",
    "N/A")


def main(argv=None):
    ap = argparse.ArgumentParser(description="H3 官方提示词格式工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="校验一份提示词")
    p.add_argument("file", nargs="?", help="提示词文件；省略则读 stdin")
    p.add_argument("--refs", type=int, default=None, help="参考图张数")
    p.add_argument("--json", action="store_true")
    sub.add_parser("demo", help="打印官方格式示例")
    a = ap.parse_args(argv)

    if a.cmd == "demo":
        print(DEMO)
        return 0

    text = open(a.file, encoding="utf-8").read() if a.file else sys.stdin.read()
    res = validate(text, n_refs=a.refs)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for e in res["errors"]:
            print("[error] " + e)
        for w in res["warnings"]:
            print("[warn]  " + w)
        print("段落 %d/6 · 主体 %d · 描述 %d 词"
              % (res["stats"]["sections_found"], res["stats"]["subjects"],
                 res["stats"]["desc_words"]))
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
