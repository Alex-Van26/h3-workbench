#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniMax-H3 核心库（批量出片用）

职责：参数守卫 → 环境预检 → 提交 → 轮询 → 产物归位 → 清单留痕。
约束来源：MiniMax-H3-操作手册.md（§2 资产、§5 token 预算、§6 禁止项）。
仅用标准库，兼容 /usr/bin/python3 (3.9)。
"""
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- 常量
COMFY = "http://127.0.0.1:8188"
QWEN = "http://127.0.0.1:8080/v1"
TOKEN_BUDGET = 60000          # MPS 实测安全上限，超出不报错只出噪声
GRID_STEP, GRID_OFFSET = 17, 5
# 单实例策略：本机只允许一个 ComfyUI 在跑，扫描这段端口
COMFY_SCAN_PORTS = tuple(range(8188, 8198))
MAX_STEPS = 8                 # 8-step turbo LoRA，手册 D6

MODEL_ROOT = os.path.expanduser("~/ComfyUI-Shared/models")
M_UNET = "minimax_h3_fl2va_pruned_bf16.safetensors"
M_CLIP = "MiniMax-H3-TextEncoder-Qwen3VL-32B-abliterated-13.6G_vis.gguf"
M_VAE_V = "minimax_h3_video_vae_fp16.safetensors"
M_VAE_A = "minimax_h3_audio_vae_fp32.safetensors"
M_LORA = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
# Ref2VA 专用：模型与 4 步 Turbo LoRA（2026-11-29 到位）
M_UNET_REF2VA = "minimax_h3_ref2va_pruned_bf16.safetensors"
M_LORA_4STEP = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"

# (子目录, 文件名, 期望字节数) —— 与手册 §2 表格逐字一致
MODELS = [
    ("diffusion_models", M_UNET, 40225724176),
    ("text_encoders", M_CLIP, 14798019264),
    ("vae", M_VAE_V, 5207808496),
    ("vae", M_VAE_A, 605254808),
    ("loras", M_LORA, 1956193000),
    ("diffusion_models", M_UNET_REF2VA, 40225724176),
    ("loras", M_LORA_4STEP, 1956193000),
]

# API 图里出现过的节点类；缺任一 → 工作流必失败
REQUIRED_NODES = [
    "UNETLoader", "CLIPLoaderGGUF", "VAELoader", "LoraLoaderModelOnly",
    "MiniMaxH3SigmaShift", "BasicScheduler", "BasicGuider", "KSamplerSelect",
    "RandomNoise", "EmptyMiniMaxH3LatentAV", "MiniMaxH3ImageToVideo",
    "SamplerCustomAdvanced", "VAEDecode", "VAEDecodeAudio", "CreateVideo",
    "SaveVideo",
]
OPTIONAL_NODES = ["LoadImage", "MiniMaxH3ReferenceToVideo"]

APP_BUNDLE_ID = "com.todesktop.241012ess7yxs0e"
VENV_PY = os.path.expanduser("~/ComfyUI-Installs/ComfyUI/ComfyUI/.venv/bin/python")
APP_NAME = "Comfy Desktop"
DEFAULT_INSTALL_DIR = os.path.expanduser("~/ComfyUI-Installs/ComfyUI/ComfyUI")
DEFAULT_OUTPUT_DIR = os.path.expanduser("~/ComfyUI-Shared/output")


class PreflightError(RuntimeError):
    """环境不满足，禁止继续出片。"""


class BudgetError(ValueError):
    """参数超出 token 预算且禁止自动降档。"""


class H3HTTPError(RuntimeError):
    def __init__(self, url, code, body):
        self.url = url
        self.code = code
        self.body = body
        RuntimeError.__init__(self, "HTTP %s %s: %s" % (code, url, body[:300]))


# ---------------------------------------------------------------- 参数数学
def est_tokens(w, h, length):
    """与 run_h3.py / 手册 §5 同一公式：patch 16，时间维 4 帧压 1 latent。"""
    return int((w / 16.0) * (h / 16.0) * math.ceil(length / 4.0))


def snap_length(n):
    """向上取到最近的 17k+5（22/39/56/.../124），保证时间维整除。"""
    n = int(n)
    if n <= GRID_OFFSET:
        return GRID_OFFSET
    k = math.ceil((n - GRID_OFFSET) / float(GRID_STEP))
    return k * GRID_STEP + GRID_OFFSET


def align_to(v, step=32, minimum=None):
    """向上取到 step 的整数倍（只增不减）。"""
    step = int(step)
    minimum = step if minimum is None else int(minimum)
    v = int(v)
    return max(minimum, int(math.ceil(v / float(step))) * step)


def align32(v, minimum=32):
    """向上取到 32 的整数倍：只增不减，避免悄悄降分辨率。

    与 run_h3.py 的 round() 略有差异（如 480x272 → 480x288 而非 480x256），
    方向是"不低于用户请求"，且随后仍要过 token 预算校验。
    """
    return align_to(v, 32, minimum)


def fit_resolution(w, h, length, budget=TOKEN_BUDGET, align=32):
    """等比缩小（对齐 align）直到预算内；返回 (w, h, adjusted)。"""
    w, h = align_to(w, align), align_to(h, align)
    if est_tokens(w, h, length) <= budget:
        return w, h, False
    scale = 0.94
    cur_w, cur_h = w, h
    for _ in range(40):
        cur_w = max(align, int(round(w * scale / float(align))) * align)
        cur_h = max(align, int(round(h * scale / float(align))) * align)
        if est_tokens(cur_w, cur_h, length) <= budget:
            return cur_w, cur_h, True
        scale *= 0.94
    return cur_w, cur_h, True


def plan(width, height, length, steps=6, fit=True, budget=TOKEN_BUDGET,
         align=32, max_steps=MAX_STEPS):
    """把用户请求换算成可提交参数；超预算时按 fit 决定降档还是拒绝。"""
    req = {"width": int(width), "height": int(height), "length": int(length)}
    length = snap_length(length)
    w, h = align_to(width, align), align_to(height, align)
    adjusted = False
    tokens = est_tokens(w, h, length)
    if tokens > budget:
        if not fit:
            raise BudgetError(
                "%dx%d x %d帧 ≈ %d tokens 超出安全线 %d，且已禁用自动降档"
                % (w, h, length, tokens, budget))
        w, h, adjusted = fit_resolution(w, h, length, budget, align=align)
        tokens = est_tokens(w, h, length)
        if tokens > budget:
            raise BudgetError("无法降到预算内：%dx%d x %d ≈ %d tokens"
                              % (w, h, length, tokens))
    steps = int(steps)
    if steps < 1 or steps > max_steps:
        raise ValueError("steps=%d 非法：当前模式只允许 1~%d 步"
                         % (steps, max_steps))
    return {
        "requested": req,
        "width": w, "height": h, "length": length,
        "steps": steps, "tokens": tokens,
        "adjusted": adjusted,
        "adjusted_geometry": (w != align_to(width, align)
                              or h != align_to(height, align)),
    }


def max_frames(w, h, budget=TOKEN_BUDGET, cap=1200):
    """该分辨率在 token 预算内可用的最大帧数（17k+5 网格）。"""
    best = GRID_OFFSET
    length = GRID_OFFSET
    while length <= cap:
        if est_tokens(w, h, length) > budget:
            break
        best = length
        length += GRID_STEP
    return best


def split_lengths(total, w, h, budget=TOKEN_BUDGET, max_segments=24):
    """把一个镜头总帧数切成若干段，每段都在网格上且不超预算。

    返回段长列表；首段尽量长，末段吸收余量（可能比目标多 1 格，剪辑时裁掉）。
    """
    total = snap_length(total)
    mf = max_frames(w, h, budget)
    if total <= mf:
        return [total]
    n = int(math.ceil(total / float(mf)))
    while n <= max_segments:
        k = mf
        while k > GRID_OFFSET and (n - 1) * k >= total:
            k -= GRID_STEP
        out = [k] * (n - 1)
        rest = total - (n - 1) * k
        out.append(snap_length(rest))
        if all(GRID_OFFSET <= x <= mf for x in out):
            return out
        n += 1
    raise BudgetError("镜头 %d 帧在 %dx%d 下需要超过 %d 段，请缩短或降分辨率"
                      % (total, w, h, max_segments))


def split_prefix(total, w, h, overlap=22, budget=TOKEN_BUDGET, max_segments=30):
    """prefix 续接的分段：返回每段目标长度（含 overlap），以及首段长度。

    末段的输出帧数 = 目标长度 - overlap，所以目标长度必须 > overlap。
    """
    total = snap_length(total)
    overlap = int(overlap)
    mf = max_frames(w, h, budget)
    if mf <= overlap:
        raise BudgetError("%dx%d 单段上限 %d 帧，小于重叠 %d，无法做 latent 续接"
                          % (w, h, mf, overlap))
    max_chunk = mf - overlap
    lengths = []
    if total <= mf:
        return [total]
    lengths.append(mf)
    remain = total - mf
    n = 1
    while remain > 0:
        if n >= max_segments:
            raise BudgetError("需要超过 %d 段，请缩短或降分辨率" % max_segments)
        chunk = min(max_chunk, remain)
        target = snap_length(overlap + chunk)
        if target > mf:
            target = mf
        actual = target - overlap
        if actual <= 0:
            raise BudgetError("重叠 %d 太大，目标段长为 0" % overlap)
        lengths.append(target)
        remain -= actual
        n += 1
    return lengths


def extract_last_frame(video_path, out_dir=None, tag="frame"):
    """用 ComfyUI venv 的 PyAV 抽出视频最后一帧，供下一段做首帧串联。"""
    import subprocess
    py = VENV_PY if os.path.isfile(VENV_PY) else "python3"
    out_dir = out_dir or os.path.join(os.path.dirname(video_path), "_frames")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "%s_last_%d.png"
                       % (slugify(tag, 20), int(time.time() * 1000)))
    code = ("import sys, av\n"
            "c = av.open(sys.argv[1])\n"
            "last = None\n"
            "for f in c.decode(video=0):\n"
            "    last = f\n"
            "last.to_image().save(sys.argv[2])\n")
    p = subprocess.run([py, "-c", code, video_path, out],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=300)
    if p.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("抽尾帧失败: %s"
                           % p.stderr.decode("utf-8", "replace")[:300])
    return out


# ---------------------------------------------------------------- HTTP
def http_json(url, payload=None, timeout=30, retries=0, retry_delay=1.5):
    """GET/POST JSON；retries 只用于幂等 GET，提交任务时必须 retries=0。"""
    last = None
    for attempt in range(retries + 1):
        try:
            data = None
            if payload is not None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            last = H3HTTPError(url, e.code, body)
            if e.code < 500:      # 4xx 是确定性错误，重试无意义
                raise last
        except Exception as e:     # 连接拒绝 / 超时
            last = e
        if attempt < retries:
            time.sleep(retry_delay)
    raise last


def _hostport(url):
    u = urllib.parse.urlsplit(url)
    return u.hostname or "127.0.0.1", u.port or (443 if u.scheme == "https" else 80)


def port_open(url, timeout=1.0):
    host, port = _hostport(url)
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def backend_alive(comfy=COMFY, timeout=3):
    if not port_open(comfy, timeout=min(timeout, 2)):
        return False
    try:
        st = http_json(comfy.rstrip("/") + "/system_stats", timeout=timeout, retries=1)
        return isinstance(st, dict) and "system" in st
    except Exception:
        return False


def wait_backend(comfy=COMFY, timeout=180, interval=2, log=print):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if backend_alive(comfy):
            return True
        time.sleep(interval)
    return False


def launch_backend(comfy=COMFY, log=print):
    """通过 Comfy Desktop 拉起后端（不直接跑 main.py，避免与 Desktop 抢管理权）。"""
    log("[backend] 尝试拉起 %s（bundle %s）" % (APP_NAME, APP_BUNDLE_ID))
    for cmd in (["open", "-b", APP_BUNDLE_ID],
                ["open", "-a", APP_NAME],
                ["open", "-a", "/Applications/%s.app" % APP_NAME]):
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=30)
            if p.returncode == 0:
                return True
            log("[backend] %s 失败: %s" % (" ".join(cmd),
                                          p.stderr.decode("utf-8", "replace").strip()))
        except Exception as e:
            log("[backend] %s 异常: %s" % (" ".join(cmd), e))
    return False


def _instance_model_paths():
    """取 Desktop 留下的 instance-model-paths yaml（共享 models 的关键）。"""
    d = os.path.expanduser(
        "~/Library/Application Support/Comfy Desktop/instance-model-paths")
    try:
        files = [os.path.join(d, x) for x in os.listdir(d) if x.endswith(".yaml")]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return files[0] if files else None
    except OSError:
        return None


def direct_launch(install_dir=DEFAULT_INSTALL_DIR, port=8188, log=print,
                  log_dir=".", input_dir=None, output_dir=None):
    """直启 ComfyUI（不经过 Comfy Desktop）。

    与 workbench/comfy-direct.command 同一套参数：带 instance-model-paths，
    保证 models / input / output 与桌面版一致。这是现在的默认启动方式。
    """
    py = os.path.join(install_dir, ".venv", "bin", "python")
    main = os.path.join(install_dir, "main.py")
    if not (os.path.isfile(py) and os.path.isfile(main)):
        raise PreflightError("找不到 %s 或 %s，无法直接拉起" % (py, main))
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception:
        pass
    cmd = [py, main, "--listen", "127.0.0.1", "--port", str(port)]
    cfg = _instance_model_paths()
    if cfg:
        cmd += ["--extra-model-paths-config", cfg]
    cmd += ["--output-directory", output_dir or DEFAULT_OUTPUT_DIR,
            "--input-directory", input_dir or os.path.expanduser("~/ComfyUI-Shared/input")]
    logf = open(os.path.join(log_dir, "comfy-direct.log"), "ab")
    log("[backend] 直接启动: %s" % " ".join(cmd))
    subprocess.Popen(cmd, cwd=install_dir, stdout=logf, stderr=logf,
                     start_new_session=True)
    return True


def find_comfy_instances(ports=None, timeout=1.0):
    """扫描本机端口，返回所有在响应 /system_stats 的 ComfyUI 地址。"""
    found = []
    for p in (ports or COMFY_SCAN_PORTS):
        base = "http://127.0.0.1:%d" % p
        if not port_open(base, timeout=0.3):
            continue
        try:
            st = http_json(base + "/system_stats", timeout=timeout, retries=0)
        except Exception:
            continue
        if isinstance(st, dict) and "system" in st:
            found.append(base)
    return found


def check_single_instance(comfy=COMFY, allow_multi=False, ports=None, log=print):
    """只允许一个 ComfyUI 实例；发现多个就拒绝继续（MPS 会被双份模型吃满）。"""
    target = comfy.rstrip("/")
    found = find_comfy_instances(ports)
    others = [u for u in found if u != target]
    if others and not allow_multi:
        raise PreflightError(
            "检测到多个 ComfyUI 实例：%s。本机只允许一个（目标 %s）。\n"
            "处理：`lsof -ti tcp:<端口> | xargs kill` 关掉多余的，"
            "或加 --allow-multi-instance 强制继续。"
            % (", ".join(found), target))
    return found


def ensure_backend(comfy=COMFY, boot_timeout=180, allow_launch=True,
                   allow_direct=False, install_dir=DEFAULT_INSTALL_DIR, log=print):
    if backend_alive(comfy):
        log("[backend] 已在运行：%s" % comfy)
        return "up"
    others = [u for u in find_comfy_instances()
              if u != comfy.rstrip("/")]
    if others:
        raise PreflightError(
            "目标 %s 未运行，但本机已有其他 ComfyUI 实例：%s。"
            "请先关掉多余实例，不要同时开两个。" % (comfy, ", ".join(others)))
    if not allow_launch and not allow_direct:
        raise PreflightError("后端未运行且禁止自动拉起（%s 无响应）" % comfy)
    # 直启优先：Desktop 在 8188 被占时会自己改绑 8189，已经退役
    if allow_direct:
        try:
            direct_launch(install_dir=install_dir,
                          port=_hostport(comfy)[1], log=log)
            if wait_backend(comfy, timeout=boot_timeout, log=log):
                log("[backend] 直启就绪：%s" % comfy)
                return "direct"
        except Exception as e:
            log("[backend] 直启失败：%s" % e)
    if allow_launch:
        launch_backend(comfy, log=log)
        if wait_backend(comfy, timeout=boot_timeout, log=log):
            log("[backend] 已就绪：%s" % comfy)
            return "launched"
    raise PreflightError("后端在 %d 秒内仍未就绪：%s" % (boot_timeout, comfy))


# ---------------------------------------------------------------- 预检
def read_desktop_settings():
    path = os.path.expanduser(
        "~/Library/Application Support/Comfy Desktop/settings.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def detect_output_dir(settings=None):
    s = settings if settings is not None else read_desktop_settings()
    return s.get("outputDir") or DEFAULT_OUTPUT_DIR


def detect_install_dir(settings=None):
    """定位含 main.py 的 ComfyUI 根目录。

    优先读 Desktop 的 installations.json（installPath 指向安装根），
    再拼 /ComfyUI；兼容 installPath 本身就是根的情况。
    """
    s = settings if settings is not None else read_desktop_settings()
    base = s.get("installDir")
    try:
        with open(os.path.expanduser(
                "~/Library/Application Support/Comfy Desktop/installations.json"),
                "r", encoding="utf-8") as f:
            inst = json.load(f)
        if inst and inst[0].get("installPath"):
            base = inst[0]["installPath"]
    except Exception:
        pass
    if base:
        for cand in (os.path.join(base, "ComfyUI"), base):
            if os.path.isfile(os.path.join(cand, "main.py")):
                return cand
    return DEFAULT_INSTALL_DIR


def check_nodes(comfy=COMFY, nodes=None, include_optional=True):
    nodes = list(nodes or REQUIRED_NODES)
    if include_optional:
        nodes += OPTIONAL_NODES
    missing = []
    for n in nodes:
        try:
            obj = http_json("%s/object_info/%s" % (comfy.rstrip("/"), n),
                            timeout=15, retries=1)
        except Exception:
            missing.append(n)
            continue
        if not isinstance(obj, dict) or n not in obj or not isinstance(obj[n], dict):
            missing.append(n)
    return missing


def check_models(model_root=MODEL_ROOT):
    bad = []
    for sub, name, expect in MODELS:
        p = os.path.join(model_root, sub, name)
        try:
            actual = os.stat(p).st_size
        except OSError:
            bad.append({"file": p, "expected": expect, "actual": None,
                        "reason": "缺失"})
            continue
        if actual != expect:
            bad.append({"file": p, "expected": expect, "actual": actual,
                        "reason": "大小不符（可能损坏/未下完）"})
    return bad


def preflight(comfy=COMFY, check_model_files=True, model_root=MODEL_ROOT,
              check_node_defs=True, allow_multi=False, log=print):
    """返回 dict；ok=False 时 runner 必须停止。"""
    res = {"ok": True, "backend": False, "missing_nodes": [], "bad_models": [],
           "system": None, "output_dir": detect_output_dir(),
           "instances": [], "instance_error": None}
    res["backend"] = backend_alive(comfy)
    if res["backend"]:
        try:
            res["instances"] = check_single_instance(comfy, allow_multi=allow_multi)
        except PreflightError as e:
            res["instance_error"] = str(e)
    if res["backend"]:
        try:
            res["system"] = http_json(comfy.rstrip("/") + "/system_stats", timeout=10)
        except Exception:
            pass
    if check_node_defs and res["backend"]:
        res["missing_nodes"] = check_nodes(comfy)
    if check_model_files:
        res["bad_models"] = check_models(model_root)
    if (not res["backend"] or res["missing_nodes"] or res["bad_models"]
            or res["instance_error"]):
        res["ok"] = False
    return res


def describe_preflight(res):
    lines = []
    sysinfo = res.get("system") or {}
    dev = (sysinfo.get("devices") or [{}])[0]
    lines.append("后端: %s%s" % ("在线" if res.get("backend") else "离线",
                                (" / " + str(dev.get("name"))) if dev.get("name") else ""))
    if res.get("missing_nodes"):
        lines.append("缺失节点(%d): %s" % (len(res["missing_nodes"]),
                                          ", ".join(res["missing_nodes"])))
    for b in res.get("bad_models") or []:
        lines.append("模型异常: %s (%s, 期望 %s, 实际 %s)"
                     % (b["file"], b["reason"], b["expected"], b["actual"]))
    if not res.get("bad_models"):
        lines.append("五件套: 大小全部匹配")
    if res.get("instance_error"):
        lines.append("实例: " + res["instance_error"].split("\n")[0])
    elif res.get("instances"):
        lines.append("实例: %s" % ", ".join(res["instances"]))
    lines.append("输出目录: %s" % res.get("output_dir"))
    return "\n".join(lines)


# ---------------------------------------------------------------- 提示词扩写
def qwen_ready(qwen=QWEN, timeout=2):
    try:
        http_json(qwen.rstrip("/") + "/models", timeout=timeout)
        return True
    except Exception:
        return False


def qwen_model_id(qwen=QWEN):
    """读 /v1/models 的真实 id，避免 --alias 与请求体写死名字不一致。"""
    try:
        data = http_json(qwen.rstrip("/") + "/models", timeout=5, retries=1)
        items = data.get("data") or []
        if items and items[0].get("id"):
            return items[0]["id"]
    except Exception:
        pass
    return "qwen3-vl"


def qwen_enhance(prompt, qwen=QWEN, image=None, model=None, timeout=180, log=print):
    """扩写为 H3 友好英文提示词；失败一律回退原文，不阻塞出片。"""
    import base64
    import mimetypes
    sys_prompt = ("你是视频生成提示词工程师。把用户的简短描述扩写成一段英文提示词，"
                  "包含主体动作、镜头运动、光线氛围、环境细节与自然音效描述，"
                  "单段、不超过 90 个英文单词，不要解释、不要分点。")
    content = [{"type": "text", "text": prompt}]
    if image:
        mime = mimetypes.guess_type(image)[0] or "image/png"
        b64 = base64.b64encode(open(image, "rb").read()).decode()
        content.append({"type": "image_url",
                        "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}})
    payload = {
        "model": model or qwen_model_id(qwen),
        "messages": [{"role": "system", "content": sys_prompt},
                     {"role": "user", "content": content}],
        "temperature": 0.7, "max_tokens": 400,
    }
    try:
        r = http_json(qwen.rstrip("/") + "/chat/completions", payload, timeout=timeout)
        txt = (r["choices"][0]["message"]["content"] or "").strip()
        return (txt or prompt), bool(txt)
    except Exception as e:
        log("[enhance] 提示词引擎不可用（%s），回退原文" % e)
        return prompt, False


# ---------------------------------------------------------------- 图生视频
def upload_image(path, comfy=COMFY, dedupe=False):
    boundary = "----h3form"
    name = os.path.basename(path)
    with open(path, "rb") as f:
        raw = f.read()
    if dedupe:
        import hashlib
        stem, ext = os.path.splitext(name)
        ext = (ext or ".png").lower()
        safe = slugify(stem, 24) or "img"
        name = "h3img_%s_%s%s" % (hashlib.sha256(raw).hexdigest()[:8], safe, ext)
    body = b"".join([
        ("--%s\r\nContent-Disposition: form-data; name=\"image\"; "
         "filename=\"%s\"\r\nContent-Type: application/octet-stream\r\n\r\n"
         % (boundary, name)).encode("utf-8") + raw + b"\r\n",
        ("--%s\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\n"
         "true\r\n" % boundary).encode("utf-8"),
    ]) + ("--%s--\r\n" % boundary).encode("utf-8")
    req = urllib.request.Request(
        comfy.rstrip("/") + "/upload/image", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read()).get("name", name)


# ---------------------------------------------------------------- 工作流
def build_workflow(prompt, w, h, length, steps, seed, image_name=None,
                   prefix="h3_minimax", last_frame_name=None, use_lora=True,
                   unet_name=None, lora_name=None, save_latent_prefix=None):
    wf = {
        "1": {"class_type": "CLIPLoaderGGUF",
              "inputs": {"clip_name": M_CLIP, "type": "minimax"}},
        "2": {"class_type": "VAELoader", "inputs": {"vae_name": M_VAE_V}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": M_VAE_A}},
        "4": {"class_type": "UNETLoader",
              "inputs": {"unet_name": unet_name or M_UNET,
                         "weight_dtype": "default"}},
        "6": {"class_type": "MiniMaxH3SigmaShift",
              "inputs": {"model": (["5", 0] if use_lora else ["4", 0]),
                         "shift_video": 12.0, "shift_audio": 3.0}},
        "7": {"class_type": "BasicScheduler",
              "inputs": {"model": ["6", 0], "scheduler": "simple",
                         "steps": steps, "denoise": 1.0}},
        "8": {"class_type": "BasicGuider",
              "inputs": {"model": ["6", 0], "conditioning": ["12", 0]}},
        "9": {"class_type": "KSamplerSelect",
              "inputs": {"sampler_name": ("res_multistep" if use_lora else "euler")}},
        "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "11": {"class_type": "EmptyMiniMaxH3LatentAV",
               "inputs": {"width": w, "height": h, "length": length}},
        "12": {"class_type": "MiniMaxH3ImageToVideo",
               "inputs": {"clip": ["1", 0], "vae": ["2", 0], "prompt": prompt,
                          "width": w, "height": h, "length": length}},
        "13": {"class_type": "SamplerCustomAdvanced",
               "inputs": {"noise": ["10", 0], "guider": ["8", 0],
                          "sampler": ["9", 0], "sigmas": ["7", 0],
                          "latent_image": ["11", 0]}},
        "14": {"class_type": "VAEDecode",
               "inputs": {"samples": ["13", 0], "vae": ["2", 0]}},
        "15": {"class_type": "VAEDecodeAudio",
               "inputs": {"samples": ["13", 0], "vae": ["3", 0]}},
        "16": {"class_type": "CreateVideo",
               "inputs": {"images": ["14", 0], "audio": ["15", 0], "fps": 24.0,
                          "bit_depth": 8, "color_space": "sRGB",
                          "chroma_subsampling": "420"}},
        "17": {"class_type": "SaveVideo",
               "inputs": {"video": ["16", 0], "filename_prefix": prefix,
                          "format": "auto", "codec": "h264"}},
    }
    if use_lora:
        wf["5"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": ["4", 0],
                              "lora_name": lora_name or M_LORA,
                              "strength_model": 1.0}}
    if image_name:
        wf["18"] = {"class_type": "LoadImage", "inputs": {"image": image_name}}
        wf["12"]["inputs"]["first_frame"] = ["18", 0]
    if last_frame_name:
        wf["19"] = {"class_type": "LoadImage", "inputs": {"image": last_frame_name}}
        wf["12"]["inputs"]["last_frame"] = ["19", 0]
    if save_latent_prefix:
        wf["30"] = {"class_type": "MiniMaxSaveLatent",
                    "inputs": {"latent": ["13", 0],
                               "filename_prefix": save_latent_prefix,
                               "clip_index": 1}}
    return wf


def build_continuation_workflow(prompt, w, h, length, steps, seed,
                                context_latent, continuation_frames="39",
                                prefix="h3_cont", use_lora=True,
                                unet_name=None, lora_name=None,
                                cache_mode="Native Masked AV (Recommended)",
                                match_tail=True):
    """段间续接：把上一段 AV latent 接到本段开头（Native Masked AV）。

    context_latent 是 MiniMaxSaveLatent 产出的 safetensors 路径（相对 output 或绝对）。
    生成的片段已用 MiniMaxTrimPrefixLatent 裁掉重叠开头。
    """
    wf = build_workflow(prompt, w, h, length, steps, seed, prefix=prefix,
                        use_lora=use_lora, unet_name=unet_name,
                        lora_name=lora_name)
    wf["31"] = {"class_type": "MiniMaxLoadLatent",
                "inputs": {"latent_path": context_latent, "clip_index": 1}}
    wf["32"] = {"class_type": "MiniMaxPrefixCacheConfig",
                "inputs": {"cache_mode": cache_mode,
                           "continuation_frames": str(continuation_frames)}}
    wf["33"] = {"class_type": "MiniMaxPrefixCacheApplier",
                "inputs": {"model": ["6", 0], "conditioning": ["12", 0],
                           "cache_config": ["32", 0],
                           "context_latent": ["31", 0],
                           "target_latent": ["11", 0]}}
    wf["7"]["inputs"]["model"] = ["33", 0]
    wf["8"]["inputs"]["model"] = ["33", 0]
    wf["8"]["inputs"]["conditioning"] = ["33", 1]
    wf["13"]["inputs"]["latent_image"] = ["33", 3]
    wf["34"] = {"class_type": "MiniMaxTrimPrefixLatent",
                "inputs": {"images": ["14", 0], "audio": ["15", 0],
                           "session": ["33", 2], "cache_config": ["32", 0],
                           "trim_frames": int(continuation_frames),
                           "fps": 24.0, "match_tail": match_tail}}
    wf["16"]["inputs"]["images"] = ["34", 0]
    wf["16"]["inputs"]["audio"] = ["34", 1]
    return wf


def build_reference_workflow(prompt, w, h, length, steps, seed, ref_image_names,
                             prefix="h3_ref", ref_image_size="match",
                             ref_video_names=None, ref_audio_names=None,
                             use_lora=True):
    """Ref2VA：prompt + 参考图（<Picture i>）/ 参考视频（<Video k>）/ 参考音频（<Audio j>）。"""
    if not ref_image_names or len(ref_image_names) > 9:
        raise ValueError("Ref2VA 需要 1–9 张参考图")
    ref_video_names = ref_video_names or []
    ref_audio_names = ref_audio_names or []
    if len(ref_video_names) > 3:
        raise ValueError("参考视频最多 3 段")
    if len(ref_audio_names) > 3:
        raise ValueError("参考音频最多 3 段")
    wf = build_workflow(prompt, w, h, length, steps, seed, prefix=prefix,
                        use_lora=use_lora, unet_name=M_UNET_REF2VA,
                        lora_name=M_LORA_4STEP)
    # 去掉 i2v 的 latent 与首帧槽，改为参考节点
    wf.pop("11", None)
    refs = {}
    for i, name in enumerate(ref_image_names):
        nid = str(20 + i)
        wf[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        refs["ref_images.ref_image_%d" % i] = [nid, 0]
    ref_videos = {}
    ref_video_audios = {}
    for i, name in enumerate(ref_video_names):
        vid = str(40 + i)
        gvc = str(50 + i)
        wf[vid] = {"class_type": "LoadVideo", "inputs": {"file": name}}
        wf[gvc] = {"class_type": "GetVideoComponents",
                   "inputs": {"video": [vid, 0]}}
        ref_videos["ref_videos.ref_video_%d" % i] = [gvc, 0]
        ref_video_audios["ref_video_audios.ref_video_audio_%d" % i] = [gvc, 1]

    ref_audios = {}
    for i, name in enumerate(ref_audio_names):
        aud = str(60 + i)
        wf[aud] = {"class_type": "LoadAudio", "inputs": {"audio": name}}
        ref_audios["ref_audios.ref_audio_%d" % i] = [aud, 0]

    node_inputs = {
        "clip": ["1", 0], "vae": ["2", 0], "audio_vae": ["3", 0],
        "prompt": prompt, "width": w, "height": h, "length": length,
        "ref_image_size": ref_image_size,
    }
    node_inputs.update(refs)
    node_inputs.update(ref_videos)
    node_inputs.update(ref_video_audios)
    node_inputs.update(ref_audios)
    wf["12"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": node_inputs}
    wf["13"]["inputs"]["latent_image"] = ["12", 1]
    return wf


def submit(comfy, wf, client_id=None):
    payload = {"prompt": wf}
    if client_id:
        payload["client_id"] = client_id
    resp = http_json(comfy.rstrip("/") + "/prompt", payload, timeout=60, retries=0)
    if resp.get("node_errors"):
        raise RuntimeError("工作流节点校验失败: %s"
                           % json.dumps(resp["node_errors"], ensure_ascii=False)[:500])
    if not resp.get("prompt_id"):
        raise RuntimeError("提交失败，后端未返回 prompt_id: %s"
                           % json.dumps(resp, ensure_ascii=False)[:300])
    return resp["prompt_id"]


def queue_snapshot(comfy=COMFY):
    try:
        q = http_json(comfy.rstrip("/") + "/queue", timeout=10, retries=1)
    except Exception:
        return {"running": [], "pending": []}
    return {
        "running": [it[1] for it in q.get("queue_running", []) if len(it) > 1],
        "pending": [it[1] for it in q.get("queue_pending", []) if len(it) > 1],
    }


def cancel_job(comfy=COMFY, prompt_id=None, log=print):
    """超时/放弃时清掉后端任务，避免重提后两条任务同时抢显存。"""
    snap = queue_snapshot(comfy)
    try:
        if prompt_id and prompt_id in snap["pending"]:
            http_json(comfy.rstrip("/") + "/queue", {"delete": [prompt_id]},
                      timeout=10, retries=0)
            log("[cancel] 已从等待队列移除 %s" % prompt_id[:8])
            return True
        if prompt_id and prompt_id in snap["running"]:
            http_json(comfy.rstrip("/") + "/interrupt", {"prompt_id": prompt_id},
                      timeout=10, retries=0)
            http_json(comfy.rstrip("/") + "/queue", {"delete": [prompt_id]},
                      timeout=10, retries=0)
            log("[cancel] 已中断运行中的 %s" % prompt_id[:8])
            return True
    except Exception as e:
        log("[cancel] 取消失败（%s），请人工在 ComfyUI 面板确认" % e)
    return False


def wait_queue_idle(comfy=COMFY, timeout=600, interval=5, log=print):
    """串行保证：队列里还有别人的任务时先让路，避免 MPS 显存争抢。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        snap = queue_snapshot(comfy)
        if not snap["running"] and not snap["pending"]:
            return True
        time.sleep(interval)
    log("[queue] 等待队列清空超时（%ds），仍继续" % timeout)
    return False


def extract_outputs(entry, output_dir=DEFAULT_OUTPUT_DIR):
    outs = []
    for _node, out in (entry.get("outputs") or {}).items():
        if not isinstance(out, dict):
            continue
        for key in ("images", "gifs", "videos", "audio", "files"):
            for it in out.get(key) or []:
                if isinstance(it, dict) and it.get("filename"):
                    p = os.path.join(output_dir, it.get("subfolder") or "",
                                     it["filename"])
                    if p not in outs:
                        outs.append(p)
    return outs


def scan_outputs_since(output_dir, ts, prefix=""):
    """兜底：SaveVideo 若未在 history 暴露文件，按时间戳+前缀扫盘。"""
    found = []
    try:
        for name in os.listdir(output_dir):
            p = os.path.join(output_dir, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_mtime >= ts - 5 and (not prefix or name.startswith(prefix)):
                found.append(p)
    except OSError:
        pass
    return sorted(found)


def poll_job(comfy, prompt_id, timeout=7200, interval=5, heartbeat=300,
             log=print, output_dir=None):
    """轮询到终态。返回 dict(status, outputs, error, elapsed, messages)。

    status ∈ success / error / timeout / lost
    """
    out_dir = output_dir or DEFAULT_OUTPUT_DIR
    t0 = time.time()
    last_hb = 0.0
    absent = 0
    while True:
        elapsed = time.time() - t0
        if elapsed > timeout:
            return {"status": "timeout", "outputs": [], "elapsed": elapsed,
                    "error": "单任务超时 %ds" % timeout}
        time.sleep(interval)
        try:
            hist = http_json("%s/history/%s" % (comfy.rstrip("/"), prompt_id),
                             timeout=15, retries=1)
        except Exception:
            hist = {}
        if hist:
            entry = hist.get(prompt_id) or list(hist.values())[0]
            status = entry.get("status") or {}
            st = status.get("status_str") or ""
            err = None
            for m in status.get("messages") or []:
                if isinstance(m, list) and m and m[0] == "execution_error":
                    info = m[1] or {}
                    err = "%s: %s" % (info.get("node_type"),
                                      info.get("exception_message"))
                elif isinstance(m, list) and m and m[0] == "execution_interrupted":
                    err = "任务被中断"
            outputs = extract_outputs(entry, out_dir)
            if st == "success":
                return {"status": "success", "outputs": outputs,
                        "elapsed": time.time() - t0, "error": None}
            if st == "error" or err:
                return {"status": "error", "outputs": outputs,
                        "elapsed": time.time() - t0, "error": err or st}
        snap = queue_snapshot(comfy)
        known = prompt_id in snap["running"] or prompt_id in snap["pending"]
        if known:
            absent = 0
        else:
            # 只有后端活着才认为"真的丢了"，避免后端短暂重启造成误判重提
            absent = absent + 1 if backend_alive(comfy, timeout=3) else 0
        if absent >= 6:      # 约 30s 既不在队列也无 history
            return {"status": "lost", "outputs": [],
                    "elapsed": time.time() - t0,
                    "error": "prompt_id 既不在队列也无 history 记录"}
        if elapsed - last_hb >= heartbeat:
            last_hb = elapsed
            pos = ("排队中" if prompt_id in snap["pending"]
                   else "采样中" if prompt_id in snap["running"] else "状态未知")
            log("[poll] %s 已 %.1f 分钟（%s，队列 %d 运行 / %d 等待）"
                % (prompt_id[:8], elapsed / 60.0, pos,
                   len(snap["running"]), len(snap["pending"])))


# ---------------------------------------------------------------- 产物与留痕
def slugify(text, maxlen=28):
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", (text or "").strip())
    s = s.strip("_")
    return (s[:maxlen] or "job")


def copy_outputs(paths, dest_dir, base_name, move=False):
    os.makedirs(dest_dir, exist_ok=True)
    copied = []
    for src in paths:
        if not os.path.isfile(src):
            continue
        ext = os.path.splitext(src)[1] or ".mp4"
        dst = os.path.join(dest_dir, base_name + ext)
        n = 2
        while os.path.exists(dst):
            dst = os.path.join(dest_dir, "%s_%d%s" % (base_name, n, ext))
            n += 1
        (shutil.move if move else shutil.copy2)(src, dst)
        copied.append(dst)
    return copied


def append_manifest(path, record):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"jobs": {}}


def save_state(path, state):
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def fmt_dur(sec):
    sec = int(sec)
    if sec < 60:
        return "%ds" % sec
    if sec < 3600:
        return "%dm%02ds" % (sec // 60, sec % 60)
    return "%dh%02dm" % (sec // 3600, (sec % 3600) // 60)


# ---------------------------------------------------------------- 任务清单
def _norm_job(raw, seq, defaults):
    j = dict(defaults or {})
    j.update({k: v for k, v in raw.items() if v not in (None, "")})
    j["prompt"] = str(j.get("prompt", "")).strip()
    if not j["prompt"]:
        raise ValueError("第 %d 条任务缺少 prompt" % seq)
    j["id"] = str(j.get("id") or "j%03d" % seq)
    for k in ("width", "height", "length", "steps"):
        if k in j and j[k] is not None:
            j[k] = int(j[k])
    if j.get("seed") is not None and str(j["seed"]).strip() != "":
        j["seed"] = int(j["seed"])
    else:
        j["seed"] = None
    j["image"] = os.path.expanduser(str(j["image"])) if j.get("image") else None
    enh = str(j.get("enhance", "")).strip().lower()
    j["enhance"] = enh in ("1", "true", "yes", "y", "是", "on")
    j["prefix"] = str(j.get("prefix") or "").strip()
    return j


def load_jobs(path, defaults=None):
    """支持 .csv / .jsonl / .json / .txt（一行一个 prompt）。"""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    ext = os.path.splitext(path)[1].lower()
    raw_jobs = []
    if ext == ".csv":
        import csv
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = [x.strip() for x in (reader.fieldnames or [])]
            if "prompt" not in fields:
                raise ValueError("CSV 缺少 prompt 列（当前表头: %s）"
                                 % (", ".join(fields) or "空"))
            for row in reader:
                if not (row.get("prompt") or "").strip():
                    continue
                raw_jobs.append({k: (v.strip() if isinstance(v, str) else v)
                                 for k, v in row.items() if k})
    elif ext == ".jsonl":
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    raw_jobs.append(json.loads(line))
    elif ext == ".json":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw_jobs = data.get("jobs") if isinstance(data, dict) else data
        raw_jobs = list(raw_jobs or [])
    elif ext == ".txt":
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    raw_jobs.append({"prompt": line})
    else:
        raise ValueError("不支持的任务清单格式: %s（用 csv/jsonl/json/txt）" % ext)
    return [_norm_job(r, i + 1, defaults) for i, r in enumerate(raw_jobs)]
