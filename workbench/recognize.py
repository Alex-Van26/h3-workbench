"""用本地 Qwen VL 识别参考图：场景/人物、视角/表情/景别。

只在需要时调用；Qwen 未启动时返回 503，由前端退回文件名规则。
"""

import base64
import json
import mimetypes
import re
from pathlib import Path

import assets
import h3_core as core
import qwen_ctl

CHAR_VARIANTS = {"front", "side", "back", "expr_smile", "expr_angry",
                 "expr_sad", "expr_surprise"}
SCENE_VARIANTS = {"wide", "medium", "close", "detail"}

PROMPT = """你是影视参考图标注器。看图片并只输出一个 JSON 对象：
{"kind":"character|scene","variant":"...","summary":"一句中文描述"}

规则：
- 有明确人物/角色 → kind=character；variant 取 front（正面）、side（侧面）、back（背面）、expr_smile、expr_angry、expr_sad、expr_surprise 之一。
- 场景/环境/空镜 → kind=scene；variant 取 wide（全景）、medium（中景）、close（特写）、detail（局部细节）之一。
- 多视图拼图（三视图）优先 front。
- 不要解释，不要 Markdown，只输出 JSON。"""


def _parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        text = m.group(0)
    return json.loads(text)


def suggest(pdir, body):
    inbox = (body.get("inbox") or "").strip()
    filename = (body.get("filename") or Path(inbox).name).strip()
    root = (Path(pdir) / "05_References" / "_inbox").resolve()
    try:
        path = (Path(pdir) / inbox).resolve()
        path.relative_to(root)
    except ValueError:
        return 400, {"error": "inbox 路径不合法"}
    if not path.is_file():
        return 404, {"error": "inbox 文件不存在"}
    if not qwen_ctl.probe():
        return 503, {"error": "Qwen VL 未启动"}

    raw = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    b64 = base64.b64encode(raw).decode()
    model = qwen_ctl.model_id() or "qwen3-vl-32b"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": "标注这张参考图，只输出 JSON。"},
                {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}},
            ]},
        ],
        "temperature": 0.1,
        "max_tokens": 200,
    }
    try:
        r = core.http_json(qwen_ctl.BASE + "/chat/completions", payload,
                           timeout=120, retries=0)
        content = (r["choices"][0]["message"]["content"] or "").strip()
    except Exception as e:
        return 502, {"error": "Qwen 识别失败: %s" % e}

    base = assets.suggest(filename)
    try:
        obj = _parse_json(content)
    except Exception:
        return 502, {"error": "Qwen 返回不是 JSON: %s" % content[:160]}

    kind = obj.get("kind") if obj.get("kind") in ("character", "scene") else base["kind"]
    variant = (obj.get("variant") or "").strip()
    allowed = CHAR_VARIANTS if kind == "character" else SCENE_VARIANTS
    if variant not in allowed:
        variant = base["variant"]
    owner = base["owner_id"]
    if kind == "scene" and owner.upper().startswith("CHAR"):
        owner = "LOC" + owner[4:]
    elif kind == "character" and owner.upper().startswith("LOC"):
        owner = "CHAR" + owner[3:]
    return 200, {"ok": True, "suggestion": {
        "kind": kind,
        "owner_id": owner,
        "variant": variant,
        "confidence": "vision",
        "summary": (obj.get("summary") or "")[:120],
    }, "raw": content[:400]}
