"""H3 片场 · 资产库（方案 B：项目文件为真源 + 轻索引）。

目录约定：
  05_References/characters/<CHAR_ID>/<variant>.<png|jpg|webp>
  05_References/scenes/<LOC_ID>/<variant>.<png|jpg|webp>
  05_References/asset_index.json   # 生成物，可删除后重建

资产 ID：<OWNER>.<variant>，例如 CHAR_001.front、LOC_002.wide
ComfyUI 只做执行缓存：上传时用 h3asset_<sha8>_<原名> 去重，不反向依赖 input。
"""

import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import struct
import time
from pathlib import Path

import h3_core
import p1

HERE = p1.HERE
WORKSPACE = p1.WORKSPACE
PROJECTS = p1.PROJECTS

KINDS = {"character": "characters", "scene": "scenes"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
VAR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
MAX_BYTES = 24 * 1024 * 1024


def _refs(pdir):
    return Path(pdir) / "05_References"


def _index_path(pdir):
    return _refs(pdir) / "asset_index.json"


def _sanitize_id(v):
    v = (v or "").strip()
    return v if ID_RE.match(v) else None


def _sanitize_variant(v):
    v = (v or "").strip()
    return v if VAR_RE.match(v) else None


def _img_size(raw):
    """PNG / JPEG / WebP 尺寸，不依赖 Pillow。"""
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
            w, h = struct.unpack(">II", raw[16:24])
            return w, h
        if raw[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(raw):
                if raw[i] != 0xFF:
                    i += 1
                    continue
                m = raw[i + 1]
                if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", raw[i + 5:i + 9])
                    return w, h
                if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7:
                    i += 2
                    continue
                seg = struct.unpack(">H", raw[i + 2:i + 4])[0]
                i += 2 + seg
            return None, None
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            if raw[12:16] == b"VP8X":
                w = 1 + int.from_bytes(raw[24:27], "little")
                h = 1 + int.from_bytes(raw[27:30], "little")
                return w, h
    except Exception:
        pass
    return None, None


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _entry(pdir, path):
    raw = path.read_bytes()
    w, h = _img_size(raw)
    rel = path.relative_to(pdir).as_posix()
    owner = path.parent.name
    kind = "character" if "characters" in path.parts else "scene"
    return {
        "asset_id": "%s.%s" % (owner, path.stem),
        "kind": kind,
        "owner_id": owner,
        "variant": path.stem,
        "path": rel,
        "sha256": _sha(raw),
        "size": len(raw),
        "width": w,
        "height": h,
        "mtime": path.stat().st_mtime,
    }


def scan(pdir):
    out = []
    base = _refs(pdir)
    for kind, sub in KINDS.items():
        d = base / sub
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*/*")):
            if f.is_file() and f.suffix.lower() in IMG_EXT:
                try:
                    out.append(_entry(pdir, f))
                except Exception:
                    continue
    out.sort(key=lambda x: (x["kind"], x["owner_id"], x["variant"]))
    return out


def rebuild(pdir, write=True):
    items = scan(pdir)
    if write:
        path = _index_path(pdir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "assets": items}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    return items


def list_assets(pdir, refresh=False):
    path = _index_path(pdir)
    if not refresh and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items = data.get("assets")
            if isinstance(items, list):
                return items
        except Exception:
            pass
    return rebuild(pdir)


def _grouped(items):
    groups = {}
    for a in items:
        key = (a["kind"], a["owner_id"])
        g = groups.setdefault(key, {"kind": a["kind"], "owner_id": a["owner_id"],
                                    "assets": []})
        g["assets"].append(a)
    return list(groups.values())


def payload(pdir, refresh=False):
    items = list_assets(pdir, refresh=refresh)
    return {"assets": items, "groups": _grouped(items),
            "counts": {"character": sum(1 for a in items if a["kind"] == "character"),
                       "scene": sum(1 for a in items if a["kind"] == "scene")}}


def upload(pdir, body):
    kind = (body.get("kind") or "").strip()
    if kind not in KINDS:
        return 400, {"error": "kind 必须是 character / scene"}
    owner = _sanitize_id(body.get("owner_id"))
    if not owner:
        return 400, {"error": "owner_id 需为字母开头的 1–32 位字母数字/下划线"}
    filename = (body.get("filename") or "image.png").strip()
    ext = Path(filename).suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in (".png", ".jpg", ".webp"):
        return 400, {"error": "只支持 png / jpg / webp"}
    variant = _sanitize_variant(body.get("variant") or Path(filename).stem)
    if not variant:
        return 400, {"error": "variant 需为 1–32 位字母数字/下划线/横线"}
    data = body.get("data") or ""
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        return 400, {"error": "base64 数据无效"}
    if not raw:
        return 400, {"error": "文件为空"}
    if len(raw) > MAX_BYTES:
        return 400, {"error": "文件超过 24MB"}

    target_dir = _refs(pdir) / KINDS[kind] / owner
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / (variant + ext)
    if target.exists() and not body.get("overwrite"):
        return 409, {"error": "已存在 %s.%s，勾选覆盖或换个 variant" % (owner, variant)}
    tmp = str(target) + ".tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, target)
    items = rebuild(pdir)
    aid = "%s.%s" % (owner, variant)
    item = next((a for a in items if a["asset_id"] == aid), None)
    return 200, {"ok": True, "asset": item, "count": len(items)}


def bind(pdir, body):
    sid = (body.get("shot_id") or "").strip()
    ids = body.get("asset_ids")
    if not sid:
        return 400, {"error": "shot_id is required"}
    if not isinstance(ids, list):
        return 400, {"error": "asset_ids 必须是数组"}
    known = {a["asset_id"] for a in list_assets(pdir)}
    unknown = [x for x in ids if x not in known]
    if unknown:
        return 400, {"error": "资产不存在: %s" % ", ".join(unknown)}
    fields = {"reference_asset_ids": ";".join(ids)}
    roles = body.get("roles") or {}
    if isinstance(roles, dict) and roles:
        fields["reference_roles"] = json.dumps({k: v for k, v in roles.items() if k in ids}, ensure_ascii=False)
    elif not ids:
        fields["reference_roles"] = ""
    return p1.save_storyboard(pdir, {"shot_id": sid, "fields": fields,
                                     "expected_mtime_ns": body.get("expected_mtime_ns")})


def comfy_name(pdir, asset_id):
    """把资产上传到 ComfyUI input，返回文件名；同名同内容复用。"""
    items = list_assets(pdir)
    item = next((a for a in items if a["asset_id"] == asset_id), None)
    if not item:
        return None, "资产不存在: %s" % asset_id
    src = Path(pdir) / item["path"]
    name = "h3asset_%s_%s" % (item["sha256"][:8], src.name)
    settings = h3_core.read_desktop_settings() or {}
    input_dir = settings.get("inputDir") or os.path.expanduser("~/ComfyUI-Shared/input")
    dest = Path(input_dir) / name
    if not dest.is_file():
        try:
            dest.write_bytes(src.read_bytes())
        except Exception as e:
            return None, "写入 ComfyUI input 失败: %s" % e
    return name, None


# ------------------------------------------------------------ 新建项目批量上传

VARIANTS = [
    ("front", ("front", "正面", "前视", "正视图", "frontview", "三视图正面")),
    ("side", ("side", "侧面", "侧视", "侧视图", "sideview")),
    ("back", ("back", "背面", "背视", "后视", "backview")),
    ("expr_smile", ("smile", "微笑", "开心", "笑")),
    ("expr_angry", ("angry", "生气", "愤怒")),
    ("expr_sad", ("sad", "悲伤", "难过")),
    ("expr_surprise", ("surprise", "惊讶", "吃惊")),
    ("wide", ("wide", "全景", "远景", "大景")),
    ("medium", ("medium", "中景")),
    ("close", ("close", "特写", "近景")),
    ("detail", ("detail", "细节", "局部")),
]
SCENE_VARIANTS = {"wide", "medium", "close", "detail"}
GENERIC = {"char", "character", "角色", "人物", "loc", "location", "场景",
           "scene", "view", "sheet", "三视图", "表情", "设定", "ref", "reference"}


def _variant_of(stem):
    low = stem.lower()
    for name, keys in VARIANTS:
        for k in keys:
            if k in low:
                return name
    return ""


def suggest(filename):
    stem = Path(filename).stem
    low = stem.lower()
    variant = _variant_of(stem)
    owner = ""
    m = re.match(r"^(char|loc|scene)[-_]?(\d+)", low)
    if m:
        prefix = "CHAR" if m.group(1) == "char" else "LOC"
        owner = "%s_%s" % (prefix, m.group(2))
    else:
        m2 = re.match(r"^(char|loc|scene)_([a-z0-9]+)", low)
        if m2:
            prefix = "CHAR" if m2.group(1) == "char" else "LOC"
            owner = "%s_%s" % (prefix, m2.group(2).upper())
    if not owner:
        for tok in re.split(r"[^A-Za-z0-9]+", stem):
            if not tok:
                continue
            if tok.lower() in GENERIC or tok.lower() in [k for _, ks in VARIANTS for k in ks]:
                continue
            owner = re.sub(r"[^A-Za-z0-9]", "", tok).upper()[:16]
            if owner:
                break
    kind = "scene" if (variant in SCENE_VARIANTS or owner.startswith("LOC")) else "character"
    if not owner:
        owner = "LOC_001" if kind == "scene" else "CHAR_001"
    if not variant:
        variant = "wide" if kind == "scene" else "front"
    confidence = "high" if (m or m2) and _variant_of(stem) else (
        "medium" if (m or m2 or _variant_of(stem)) else "low")
    return {"kind": kind, "owner_id": owner, "variant": variant,
            "confidence": confidence}


def inbox_upload(pdir, body):
    filename = (body.get("filename") or "image.png").strip()
    ext = Path(filename).suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in (".png", ".jpg", ".webp"):
        return 400, {"error": "只支持 png / jpg / webp"}
    data = body.get("data") or ""
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        return 400, {"error": "base64 数据无效"}
    if not raw or len(raw) > MAX_BYTES:
        return 400, {"error": "文件为空或超过 24MB"}
    sha = _sha(raw)
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(filename).stem)[:40] or "img"
    inbox_dir = _refs(pdir) / "_inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    dest = inbox_dir / ("%s_%s%s" % (sha[:8], stem, ext))
    dest.write_bytes(raw)
    w, h = _img_size(raw)
    return 200, {"ok": True, "inbox": dest.relative_to(pdir).as_posix(),
                 "sha256": sha, "width": w, "height": h,
                 "suggestion": suggest(filename)}


def commit(pdir, body):
    items = body.get("items")
    if not isinstance(items, list) or not items:
        return 400, {"error": "items 不能为空"}
    inbox_dir = (_refs(pdir) / "_inbox").resolve()
    done, errors = [], []
    for it in items:
        inbox = (Path(pdir) / (it.get("inbox") or "")).resolve()
        try:
            inbox.relative_to(inbox_dir)
        except ValueError:
            errors.append({"inbox": it.get("inbox"), "error": "不在 inbox 目录"})
            continue
        kind = (it.get("kind") or "").strip()
        if kind not in KINDS:
            errors.append({"inbox": it.get("inbox"), "error": "kind 无效"})
            continue
        owner = _sanitize_id(it.get("owner_id"))
        variant = _sanitize_variant(it.get("variant"))
        if not owner or not variant:
            errors.append({"inbox": it.get("inbox"), "error": "ID/变体名不合法"})
            continue
        if not inbox.is_file():
            errors.append({"inbox": it.get("inbox"), "error": "inbox 文件不存在"})
            continue
        target_dir = _refs(pdir) / KINDS[kind] / owner
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / (variant + inbox.suffix.lower())
        if target.exists() and not it.get("overwrite"):
            errors.append({"inbox": it.get("inbox"), "error": "已存在 %s.%s" % (owner, variant)})
            continue
        shutil.move(str(inbox), str(target))
        done.append("%s.%s" % (owner, variant))
    items_index = rebuild(pdir)
    return 200, {"ok": True, "committed": done, "errors": errors,
                 "count": len(items_index)}


def delete(pdir, body):
    """删除资产：asset_ids 或 owners（整组）。"""
    ids = set(body.get("asset_ids") or [])
    owners = set(body.get("owners") or [])
    if not ids and not owners:
        return 400, {"error": "asset_ids / owners 不能都为空"}
    items = list_assets(pdir)
    targets = [a for a in items
               if a["asset_id"] in ids or a["owner_id"] in owners]
    if not targets:
        return 404, {"error": "没有匹配的资产"}
    root = (_refs(pdir)).resolve()
    deleted, errors = [], []
    parents = set()
    for a in targets:
        p = (Path(pdir) / a["path"]).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            errors.append({"asset_id": a["asset_id"], "error": "路径不合法"})
            continue
        try:
            p.unlink()
            deleted.append(a["asset_id"])
            parents.add(p.parent)
        except Exception as e:
            errors.append({"asset_id": a["asset_id"], "error": str(e)})
    for d in parents:
        try:
            d.rmdir()
        except OSError:
            pass
    rebuild(pdir)
    return 200, {"ok": True, "deleted": deleted, "errors": errors,
                 "count": len(deleted)}
