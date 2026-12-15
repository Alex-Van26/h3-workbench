#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiniMax H3 ref2va 台词/口播工作流 Runner（macOS MPS）

用途：用「首帧图 + 参考干声」固定说话人音色，按给定中文台词生成带原生对白音轨的视频。
模型：minimax_h3_ref2va_pruned_bf16.safetensors + minimax_h3_ref2v_turbo_4step LoRA（MPS 只能 bf16 直载）。
文本编码器 / 视频 VAE / 音频 VAE 与 fl2va 共用。

用法示例：
  python3 run_h3_ref2va.py --image h3_first.png --audio ref_voice.wav \
      --text "这条路我走过一百次，今天才知道它通向哪儿。" --seconds 5 \
      --width 704 --height 384 --seed 20261129 --prefix h3_ref2va_S01 --dry-run

关键约束：
  - length 必须是 17k+5（124 = 约 5 秒；训练区间 124~362）。
  - token 估算 ≈ (w/16)*(h/16)*ceil(length/4)，安全线约 6 万。
  - ref_audios 必须同时接 audio_vae，否则参考音频只影响文本编码器、不生效。
"""
import argparse
import json
import math
import os
import shutil
import sys
import time
import urllib.request

SERVER = "http://127.0.0.1:8188"
COMFY = os.path.expanduser("~/ComfyUI-Installs/ComfyUI/ComfyUI")
INPUT_DIR = os.path.expanduser("~/ComfyUI-Shared/input")
OUTPUT_DIR = os.path.expanduser("~/ComfyUI-Shared/output")

UNET = "minimax_h3_ref2va_pruned_bf16.safetensors"
LORA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
CLIP = "MiniMax-H3-TextEncoder-Qwen3VL-32B-abliterated-13.6G_vis.gguf"
VAE_VIDEO = "minimax_h3_video_vae_fp16.safetensors"
VAE_AUDIO = "minimax_h3_audio_vae_fp32.safetensors"

TOKEN_LIMIT = 60000


def post(path, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(SERVER + path, data=data, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def get(path):
    return json.load(urllib.request.urlopen(SERVER + path, timeout=60))


def ensure_input(path):
    """把绝对路径素材放进 ComfyUI/input，返回 input 内的文件名。"""
    if os.path.isabs(path):
        base = os.path.basename(path)
        dst = os.path.join(INPUT_DIR, base)
        if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(path):
            shutil.copy2(path, dst)
        return base
    return path


def build_prompt(subject, summary, desc, soundscape, music):
    return "\n\n".join([subject, summary, desc, soundscape, music])


def default_five_part(image_name, audio_name, text, seconds, speaker="S1", scene=""):
    """按 H3 官方五段式组织提示词；台词只放在 <d>[Chinese] 标签内。"""
    subject = (
        "subject_definitions:\n"
        f"- <Picture 1>: the first frame of the video. It defines the character's identity, hairstyle, clothing and the scene layout.\n"
        f"- <Audio 1>: a reference voice sample. Use it ONLY to define the speaker's timbre and delivery style, do not copy its words.\n"
        f"- ({speaker}): the on-screen speaker, whose face matches <Picture 1> and whose voice matches <Audio 1>."
    )
    summary = f"summary: One continuous shot, {seconds} seconds. {scene or 'The speaker faces the camera and speaks naturally.'}"
    desc = (
        "detailed_description:\n"
        f"A single continuous take in the same framing as <Picture 1>. "
        f"({speaker}) looks toward the camera, keeps the same identity as the reference image, "
        f"and speaks with the timbre of <Audio 1>. Lips move in sync with the dialogue.\n"
        f"({speaker}): <d>[Chinese] {text}</d>"
    )
    soundscape = "overall_soundscape: Soft room tone, minimal ambient noise, no music."
    music = "non_diegetic_music: No music."
    return build_prompt(subject, summary, desc, soundscape, music)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, help="首帧图（绝对路径或 input 内文件名）")
    ap.add_argument("--audio", required=True, help="参考干声 10-15s wav（绝对路径或 input 内文件名）")
    ap.add_argument("--ref-image", action="append", default=[], help="额外角色参考图，可多次")
    ap.add_argument("--text", default="", help="中文台词，仅放在 <d>[Chinese] 内")
    ap.add_argument("--scene", default="", help="画面一句话补充（英文）")
    ap.add_argument("--seconds", type=float, default=5.0, help="成片时长（秒），用于 summary")
    ap.add_argument("--prompt-file", default="", help="直接给完整五段式提示词文件，覆盖 --text")
    ap.add_argument("--width", type=int, default=704)
    ap.add_argument("--height", type=int, default=384)
    ap.add_argument("--length", type=int, default=124, help="帧数，17k+5")
    ap.add_argument("--steps", type=int, default=4, help="turbo 4step LoRA 对应 4")
    ap.add_argument("--shift-video", type=float, default=12.0)
    ap.add_argument("--shift-audio", type=float, default=3.0)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--prefix", default="h3_ref2va")
    ap.add_argument("--outdir", default=OUTPUT_DIR)
    ap.add_argument("--rename", default="", help="成片重命名（不含扩展名）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if (args.length - 5) % 17 != 0:
        print(f"[warn] length={args.length} 不是 17k+5，模型可能异常")
    tokens = (args.width // 16) * (args.height // 16) * math.ceil(args.length / 4)
    if tokens > TOKEN_LIMIT:
        print(f"[warn] 估算 token={tokens} 超过安全线 {TOKEN_LIMIT}，可能输出噪声")

    image_name = ensure_input(args.image)
    audio_name = ensure_input(args.audio)
    extra_names = [ensure_input(x) for x in (args.ref_image or [])]
    if args.prompt_file:
        prompt = open(os.path.expanduser(args.prompt_file), encoding="utf-8").read()
    else:
        prompt = default_five_part(image_name, audio_name, args.text, args.seconds, scene=args.scene)

    wf = {
        "1": {"class_type": "CLIPLoaderGGUF", "inputs": {"clip_name": CLIP, "type": "minimax"}},
        "2": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_VIDEO}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_AUDIO}},
        "4": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
        "5": {"class_type": "LoraLoaderModelOnly",
              "inputs": {"model": ["4", 0], "lora_name": LORA, "strength_model": 1.0}},
        "6": {"class_type": "MiniMaxH3SigmaShift",
              "inputs": {"model": ["5", 0], "shift_video": args.shift_video, "shift_audio": args.shift_audio}},
        "7": {"class_type": "BasicScheduler",
              "inputs": {"model": ["6", 0], "scheduler": "simple", "steps": args.steps, "denoise": 1.0}},
        "8": {"class_type": "BasicGuider", "inputs": {"model": ["6", 0], "conditioning": ["12", 0]}},
        "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "res_multistep"}},
        "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": args.seed}},
        "11": {"class_type": "EmptyMiniMaxH3LatentAV",
               "inputs": {"width": args.width, "height": args.height, "length": args.length}},
        "12": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {
            "clip": ["1", 0],
            "prompt": prompt,
            "width": args.width,
            "height": args.height,
            "length": args.length,
            "ref_image_size": "match",
            "vae": ["2", 0],
            "audio_vae": ["3", 0],
            "ref_images.ref_image_0": ["14", 0],
            "ref_audios.ref_audio_0": ["15", 0],
        }},
        "13": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["10", 0], "guider": ["8", 0], "sampler": ["9", 0],
            "sigmas": ["7", 0], "latent_image": ["11", 0]}},
        "14": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "15": {"class_type": "LoadAudio", "inputs": {"audio": audio_name}},
        "16": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["2", 0]}},
        "17": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["13", 0], "vae": ["3", 0]}},
        "18": {"class_type": "CreateVideo", "inputs": {
            "images": ["16", 0], "audio": ["17", 0], "fps": 24.0,
            "bit_depth": 8, "color_space": "sRGB", "chroma_subsampling": "420"}},
        "19": {"class_type": "SaveVideo", "inputs": {
            "video": ["18", 0], "filename_prefix": args.prefix, "format": "auto", "codec": "h264"}},
    }

    for i, name in enumerate(extra_names, 1):
        nid = str(20 + i)
        wf[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        wf["12"]["inputs"]["ref_images.ref_image_%d" % i] = [nid, 0]

    if args.dry_run:
        print(json.dumps(wf, ensure_ascii=False, indent=2))
        print(f"[dry-run] token≈{tokens}  frames={args.length}  {args.width}x{args.height}  steps={args.steps}")
        return 0

    try:
        resp = post("/prompt", {"prompt": wf, "client_id": "h3_ref2va_runner"})
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        print("[FAIL] /prompt 校验失败：")
        print(body[:4000])
        return 1
    pid = resp.get("prompt_id")
    print(f"[queued] prompt_id={pid}")

    t0 = time.time()
    last = None
    while True:
        time.sleep(5)
        h = get(f"/history/{pid}")
        if pid in h:
            entry = h[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error" or not status.get("completed", True):
                print("[error]", json.dumps(status, ensure_ascii=False)[:2000])
            files = []
            for _, out in (entry.get("outputs") or {}).items():
                for key in ("images", "videos", "gifs"):
                    for it in out.get(key, []) or []:
                        if it.get("type") == "output" or "filename" in it:
                            files.append(os.path.join(OUTPUT_DIR, it.get("subfolder", ""), it["filename"]))
            cost = round(time.time() - t0, 1)
            print(f"[done] {cost}s  files={files}")
            if files and args.rename:
                src = files[0]
                dst = os.path.join(args.outdir, args.rename + os.path.splitext(src)[1])
                shutil.copy2(src, dst)
                print(f"[renamed] {dst}")
            return 0
        q = get("/queue")
        state = ("running" if q.get("queue_running") else "pending") if q.get("queue_pending") else "idle"
        if state != last:
            print(f"[{round(time.time()-t0)}s] {state}")
            last = state


if __name__ == "__main__":
    sys.exit(main())
