"""图片生成：Z-Image Turbo 文生图 → 直接写入项目资产库。

角色默认按三视图拼图生成，可自动三等分裁成 front / side / back；
场景生成单张 wide。生成结果落 05_References，重建索引后可被分镜绑定。
"""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import assets
import h3_core as core

HERE = Path(__file__).resolve().parent
FFMPEG = HERE / "bin" / "ffmpeg"


def workflow(prompt, width, height, seed):
    return {
        "1": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "lumina2",
                         "device": "default"}},
        "2": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "3": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "z_image_turbo_bf16.safetensors",
                         "weight_dtype": "default"}},
        "4": {"class_type": "CLIPTextEncode",
              "inputs": {"clip": ["1", 0], "text": prompt}},
        "5": {"class_type": "ConditioningZeroOut",
              "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptySD3LatentImage",
              "inputs": {"width": width, "height": height, "batch_size": 1}},
        "7": {"class_type": "ModelSamplingAuraFlow",
              "inputs": {"model": ["3", 0], "shift": 3}},
        "8": {"class_type": "KSampler",
              "inputs": {"model": ["7", 0], "positive": ["4", 0],
                         "negative": ["5", 0], "latent_image": ["6", 0],
                         "seed": seed, "steps": 8, "cfg": 1,
                         "sampler_name": "res_multistep",
                         "scheduler": "simple", "denoise": 1}},
        "9": {"class_type": "VAEDecode",
              "inputs": {"samples": ["8", 0], "vae": ["2", 0]}},
        "10": {"class_type": "SaveImage",
               "inputs": {"images": ["9", 0], "filename_prefix": "zgen"}},
    }


EXPR_ALIASES = {
    "neutral": "neutral", "平静": "neutral", "中性": "neutral", "默认": "neutral",
    "smile": "smile", "微笑": "smile", "开心": "smile", "笑": "smile",
    "angry": "angry", "生气": "angry", "愤怒": "angry",
    "sad": "sad", "悲伤": "sad", "难过": "sad",
    "surprised": "surprised", "惊讶": "surprised", "吃惊": "surprised",
    "thinking": "thinking", "思考": "thinking", "沉思": "thinking",
}
EXPR_LABEL = {"neutral": "平静", "smile": "微笑", "angry": "生气",
              "sad": "悲伤", "surprised": "惊讶", "thinking": "思考"}


def _crop_cell(src, dst, cols, rows, idx):
    cmd = [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(src),
           "-vf", "crop=iw/%d:ih/%d:iw/%d*%d:ih/%d*%d"
                  % (cols, rows, cols, idx % cols, rows, idx // cols),
           "-frames:v", "1", str(dst)]
    subprocess.run(cmd, check=True, timeout=60)


def _crop_third(src, dst, idx):
    cmd = [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(src), "-vf", "crop=iw/3:ih:iw/3*%d:0" % idx,
           "-frames:v", "1", str(dst)]
    subprocess.run(cmd, check=True, timeout=60)


EXPR_PROMPT = {
    "neutral": "neutral expression, relaxed face, looking at the camera",
    "smile": "smiling warmly, happy expression, corners of the mouth lifted",
    "angry": "angry expression, furrowed brows, tightened jaw",
    "sad": "sad expression, downcast eyes, slight frown",
    "surprised": "surprised expression, wide eyes, slightly open mouth",
    "thinking": "thoughtful expression, looking slightly away, hand near chin",
}


def img2img_workflow(prompt, image_name, seed, denoise=0.5):
    return {
        "1": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "lumina2",
                         "device": "default"}},
        "2": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "3": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "z_image_turbo_bf16.safetensors",
                         "weight_dtype": "default"}},
        "4": {"class_type": "CLIPTextEncode",
              "inputs": {"clip": ["1", 0], "text": prompt}},
        "5": {"class_type": "ConditioningZeroOut",
              "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "7": {"class_type": "VAEEncode",
              "inputs": {"pixels": ["6", 0], "vae": ["2", 0]}},
        "8": {"class_type": "ModelSamplingAuraFlow",
              "inputs": {"model": ["3", 0], "shift": 3}},
        "9": {"class_type": "KSampler",
              "inputs": {"model": ["8", 0], "positive": ["4", 0],
                         "negative": ["5", 0], "latent_image": ["7", 0],
                         "seed": seed, "steps": 8, "cfg": 1,
                         "sampler_name": "res_multistep",
                         "scheduler": "simple", "denoise": denoise}},
        "10": {"class_type": "VAEDecode",
               "inputs": {"samples": ["9", 0], "vae": ["2", 0]}},
        "11": {"class_type": "SaveImage",
               "inputs": {"images": ["10", 0], "filename_prefix": "zexpr"}},
    }


def _generate_expressions(pdir, owner, base_prompt, seed, overwrite, expressions,
                          denoise=0.5):
    names = []
    if isinstance(expressions, str):
        expressions = re.split(r"[,，;；\s]+", expressions)
    for x in (expressions or []):
        key = EXPR_ALIASES.get(str(x).strip().lower()) or EXPR_ALIASES.get(str(x).strip())
        if key and key not in names:
            names.append(key)
    if len(names) < 2:
        return 400, {"error": "至少选择 2 个表情"}
    front = Path(pdir) / "05_References" / "characters" / owner / "front.png"
    if not front.is_file():
        return 400, {"error": "缺少 %s/front.png，先生成角色正面图再批量表情" % owner}
    targets = []
    for name in names:
        dst = front.parent / ("expr_%s.png" % name)
        if dst.exists() and not overwrite:
            return 409, {"error": "已存在 %s，勾选覆盖或换表情" % dst.name}
        targets.append(dst)

    try:
        src_name = core.upload_image(str(front), dedupe=True)
    except Exception as e:
        return 502, {"error": "参考图上传失败: %s" % e}

    t0 = time.time()
    made = []
    for i, (name, dst) in enumerate(zip(names, targets)):
        prompt = "%s, %s, same framing, same lighting, same background, headshot" % (
            base_prompt.rstrip(" ."), EXPR_PROMPT[name])
        try:
            wf = img2img_workflow(prompt, src_name, seed + i, denoise=denoise)
            pid = core.submit(core.COMFY, wf)
            res = core.poll_job(core.COMFY, pid, timeout=180, log=lambda *_: None)
        except Exception as e:
            return 502, {"error": "表情 %s 生成失败: %s" % (name, e)}
        if res.get("status") != "success" or not res.get("outputs"):
            return 502, {"error": "表情 %s 未产出（status=%s）" % (name, res.get("status"))}
        shutil.copy2(res["outputs"][0], dst)
        made.append(dst)

    items = assets.rebuild(pdir)
    out = []
    for dst in made:
        rel = dst.relative_to(pdir).as_posix()
        hit = next((a for a in items if a["path"] == rel), None)
        out.append({"asset_id": "%s.%s" % (owner, dst.stem), "path": rel,
                    "width": (hit or {}).get("width"), "height": (hit or {}).get("height")})
    try:
        gpath = Path(pdir) / "05_References" / "generated.json"
        data = json.loads(gpath.read_text(encoding="utf-8")) if gpath.is_file() else []
        data.append({"owner_id": owner, "kind": "character", "template": "expressions",
                     "expressions": names, "prompt": base_prompt, "seed": seed,
                     "assets": [x["asset_id"] for x in out],
                     "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        gpath.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    return 200, {"ok": True, "assets": out, "seed": seed,
                 "elapsed": round(time.time() - t0, 1), "expressions": names}



ASPECTS = {"1:1": 1.0, "16:9": 16 / 9, "9:16": 9 / 16, "4:3": 4 / 3, "3:4": 3 / 4}
QUALITY_MP = {"1k": 1.0, "2k": 4.0, "4k": 8.3}


def resolve_dims(body):
    aspect = (body.get("aspect") or "").strip()
    quality = (body.get("quality") or "").strip().lower()
    if aspect and quality:
        if aspect not in ASPECTS:
            raise ValueError("画幅只支持 1:1 / 16:9 / 9:16 / 4:3 / 3:4")
        if quality not in QUALITY_MP:
            raise ValueError("清晰度只支持 1k / 2k / 4k")
        ratio = ASPECTS[aspect]
        mp = QUALITY_MP[quality]
        w = int(((mp * 1e6 * ratio) ** 0.5 + 8) // 16 * 16)
        h = int(((mp * 1e6 / ratio) ** 0.5 + 8) // 16 * 16)
        return w, h
    w = int(body.get("width") or 1024)
    h = int(body.get("height") or 1024)
    return w, h


def generate(pdir, body):
    pid = (body.get("project_id") or "").strip()
    owner = (body.get("asset_id") or "").strip()
    kind = (body.get("kind") or "character").strip()
    prompt = (body.get("prompt") or "").strip()
    if not owner or not assets.ID_RE.match(owner):
        return 400, {"error": "asset_id 需为字母开头的 1–32 位字母数字/下划线"}
    if kind not in ("character", "scene"):
        return 400, {"error": "kind 必须是 character / scene"}
    if not prompt:
        return 400, {"error": "prompt 不能为空"}
    try:
        width, height = resolve_dims(body)
        seed = int(body.get("seed") if body.get("seed") not in (None, "") else int(time.time()) % 2**31)
    except (TypeError, ValueError) as e:
        return 400, {"error": "尺寸/seed 不合法: %s" % e}
    if width % 16 or height % 16 or not (256 <= width <= 4096 and 256 <= height <= 4096):
        return 400, {"error": "尺寸需为 16 的倍数，且在 256–4096 之间"}

    template = (body.get("template") or "sheet").strip()
    if template == "expressions":
        return _generate_expressions(pdir, owner, prompt, seed,
                                     body.get("overwrite"),
                                     body.get("expressions"),
                                     denoise=float(body.get("denoise") or 0.5))
    split = bool(body.get("split")) if kind == "character" else False
    variants = ("front", "side", "back") if split else (("wide",) if kind == "scene" else ("front",))
    targets = []
    for v in variants:
        p = Path(pdir) / "05_References" / assets.KINDS[kind] / owner / (v + ".png")
        if p.exists() and not body.get("overwrite"):
            return 409, {"error": "已存在 %s.%s（勾选覆盖或换 ID）" % (owner, v)}
        targets.append(p)

    t0 = time.time()
    try:
        wf = workflow(prompt, width, height, seed)
        prompt_id = core.submit(core.COMFY, wf)
        res = core.poll_job(core.COMFY, prompt_id, timeout=240, log=lambda *_: None)
    except Exception as e:
        return 502, {"error": "生成失败: %s" % e}
    if res.get("status") != "success" or not res.get("outputs"):
        return 502, {"error": "生成未产出图片（status=%s）" % res.get("status")}
    src = Path(res["outputs"][0])
    if not src.is_file():
        return 500, {"error": "找不到生成结果: %s" % src}

    made = []
    try:
        if split:
            for i, dst in enumerate(targets):
                dst.parent.mkdir(parents=True, exist_ok=True)
                _crop_third(src, dst, i)
                made.append(dst)
        else:
            dst = targets[0]
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            made.append(dst)
    except Exception as e:
        return 500, {"error": "落盘/裁切失败: %s" % e}

    items = assets.rebuild(pdir)
    out = []
    for dst in made:
        rel = dst.relative_to(pdir).as_posix()
        hit = next((a for a in items if a["path"] == rel), None)
        out.append({"asset_id": "%s.%s" % (owner, dst.stem), "path": rel,
                    "width": (hit or {}).get("width"), "height": (hit or {}).get("height")})

    # 记录生成参数，便于回溯
    try:
        gpath = Path(pdir) / "05_References" / "generated.json"
        data = json.loads(gpath.read_text(encoding="utf-8")) if gpath.is_file() else []
        data.append({"owner_id": owner, "kind": kind, "split": split, "template": template,
                     "expressions": expressions,
                     "prompt": prompt, "seed": seed, "width": width, "height": height,
                     "assets": [x["asset_id"] for x in out],
                     "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        gpath.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    return 200, {"ok": True, "assets": out, "seed": seed,
                 "width": width, "height": height,
                 "elapsed": round(time.time() - t0, 1), "split": split}
