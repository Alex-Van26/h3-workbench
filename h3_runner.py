#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniMax-H3 批量出片 Runner（无人值守）

一条命令把一份 prompt 清单跑成一组成片：
  预检 → 自动拉起后端 → 逐条排队 → 轮询 → 产物归位 → manifest 留痕

用法：
  /usr/bin/python3 h3_runner.py --jobs jobs.example.csv
  /usr/bin/python3 h3_runner.py --jobs jobs.example.jsonl --batch tokyo --fit
  /usr/bin/python3 h3_runner.py --check                # 只做环境自检
  /usr/bin/python3 h3_runner.py --jobs jobs.example.csv --dry-run
  /usr/bin/python3 h3_runner.py --jobs jobs.csv --resume --timeout 10800

退出码：0 全部成功；1 有失败；2 预检失败；3 参数/清单错误；130 人工中断
"""
import argparse
import json
import os
import random
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import h3_core as core  # noqa: E402


class Tee(object):
    """同时写 stdout 和日志文件。"""

    def __init__(self, path):
        self.f = None
        if path:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                self.f = open(path, "a", encoding="utf-8")
            except Exception:
                self.f = None

    def __call__(self, msg=""):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        print(line, flush=True)
        if self.f:
            self.f.write(line + "\n")
            self.f.flush()

    def close(self):
        if self.f:
            self.f.close()
            self.f = None


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="MiniMax-H3 批量出片 Runner（串行、可续跑、带留痕）")
    ap.add_argument("--jobs", help="任务清单：.csv / .jsonl / .json / .txt")
    ap.add_argument("--out", default=os.path.join(os.getcwd(), "outputs"),
                    help="产物根目录（默认 ./outputs）")
    ap.add_argument("--batch", default=time.strftime("%Y%m%d_%H%M%S"),
                    help="批次名（默认时间戳），也是产物子目录与续跑键")
    ap.add_argument("-w", "--width", type=int, default=704)
    ap.add_argument("--height", type=int, default=384)
    ap.add_argument("-l", "--length", type=int, default=124,
                    help="帧数@24fps，自动对齐 17k+5")
    ap.add_argument("-s", "--steps", type=int, default=6)
    ap.add_argument("--seed", type=int, default=None,
                    help="--seed-mode fixed 时所有任务共用")
    ap.add_argument("--naming", choices=["seq", "id_seed"], default="seq",
                    help="产物命名：seq=001_id_seed（默认）；id_seed=id_seed<seed>")
    ap.add_argument("--seed-mode", choices=["job", "random", "fixed"],
                    default="job",
                    help="job=清单给的 seed 否则随机；random=全部随机；fixed=共用 --seed")
    ap.add_argument("--align", type=int, choices=(16, 32), default=32,
                    help="宽高对齐步长：32 最稳（默认）；16 可保留 720p 精确尺寸")
    ap.add_argument("--fit", dest="fit", action="store_true", default=True,
                    help="超 token 预算时自动等比降分辨率（默认开）")
    ap.add_argument("--no-fit", dest="fit", action="store_false",
                    help="超预算直接报错，不降档")
    ap.add_argument("--enhance", dest="enhance", action="store_true", default=False,
                    help="用本地 Qwen3-VL 扩写提示词（不可用则回退原文）")
    ap.add_argument("--no-enhance", dest="enhance", action="store_false")
    ap.add_argument("--start-qwen", action="store_true",
                    help="需要扩写时先尝试启动 qwen3vl-server.sh")
    ap.add_argument("--comfy", default=core.COMFY)
    ap.add_argument("--qwen", default=core.QWEN)
    ap.add_argument("--timeout", type=int, default=7200,
                    help="单任务超时秒数（默认 7200=2h）")
    ap.add_argument("--retries", type=int, default=1,
                    help="网络/超时/丢失类失败的重试次数（执行错误不重试）")
    ap.add_argument("--retry-delay", type=int, default=30)
    ap.add_argument("--cooldown", type=int, default=10,
                    help="任务间隔秒数，给 MPS 释放显存")
    ap.add_argument("--exclusive", dest="exclusive", action="store_true",
                    default=True, help="提交前等队列清空（默认开）")
    ap.add_argument("--no-exclusive", dest="exclusive", action="store_false")
    ap.add_argument("--queue-wait", type=int, default=600)
    ap.add_argument("--start", dest="start", action="store_true", default=True,
                    help="后端未运行则自动拉起 Comfy Desktop（默认开）")
    ap.add_argument("--no-start", dest="start", action="store_false")
    ap.add_argument("--direct-start", dest="direct_start", action="store_true",
                    default=True, help="后端未运行时直启 main.py（默认开）")
    ap.add_argument("--no-direct-start", dest="direct_start", action="store_false",
                    help="禁止直启，只尝试 Comfy Desktop")
    ap.add_argument("--boot-timeout", type=int, default=180)
    ap.add_argument("--allow-multi-instance", action="store_true",
                    help="允许同时存在多个 ComfyUI 实例（默认拒绝，避免双份模型吃满内存）")
    ap.add_argument("--no-model-check", action="store_true",
                    help="跳过五件套大小校验（不建议）")
    ap.add_argument("--resume", dest="resume", action="store_true", default=True,
                    help="续跑：已完成的跳过，已提交的接着轮询（默认开）")
    ap.add_argument("--no-resume", dest="resume", action="store_false")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全部）")
    ap.add_argument("--stop-on-error", action="store_true",
                    help="任一任务失败即停（默认继续跑完）")
    ap.add_argument("--check", action="store_true", help="只做环境自检后退出")
    ap.add_argument("--dry-run", action="store_true",
                    help="只做参数换算与工作流构建，不碰网络")
    ap.add_argument("--emit-workflows", action="store_true",
                    help="dry-run 时把每条工作流写成 json 便于核对")
    a = ap.parse_args(argv)
    if not a.jobs and not a.check:
        ap.error("需要 --jobs <清单> 或 --check")
    return a


def output_base(job_id, seq, seed, naming="seq"):
    if naming == "id_seed":
        return "%s_seed%s" % (core.slugify(job_id, 32), seed)
    return "%03d_%s_%s" % (seq, core.slugify(job_id, 12), seed)


def resolve_seed(job, mode, fixed_seed):
    if mode == "fixed":
        return fixed_seed if fixed_seed is not None else 1234
    if mode == "random":
        return random.randint(1, 2 ** 31 - 1)
    return job.get("seed") if job.get("seed") is not None \
        else random.randint(1, 2 ** 31 - 1)


def job_plan(job, args):
    max_steps = 30 if job.get("use_lora") is False else core.MAX_STEPS
    return core.plan(
        job.get("width", args.width),
        job.get("height", args.height),
        job.get("length", args.length),
        job.get("steps", args.steps),
        fit=args.fit, align=args.align, max_steps=max_steps)


def print_plan_table(rows):
    head = ("序号", "任务ID", "分辨率", "帧数", "秒", "tokens", "步数", "状态")
    widths = (4, 10, 11, 5, 6, 8, 4, 10)
    print("  ".join(h.ljust(w) for h, w in zip(head, widths)))
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)))


def preflight_or_die(args, log):
    settings = core.read_desktop_settings()
    out_dir = core.detect_output_dir(settings)
    install_dir = core.detect_install_dir(settings)
    log("[pre] 输出目录 %s" % out_dir)
    try:
        mode = core.ensure_backend(
            args.comfy, boot_timeout=args.boot_timeout,
            allow_launch=args.start, allow_direct=args.direct_start,
            install_dir=install_dir, log=log)
        log("[pre] 后端状态：%s" % mode)
    except Exception as e:
        log("[pre] 后端不可用：%s" % e)
        return None
    res = core.preflight(args.comfy,
                         check_model_files=not args.no_model_check,
                         allow_multi=args.allow_multi_instance,
                         log=log)
    log("[pre] " + core.describe_preflight(res).replace("\n", "\n[pre] "))
    return res if res.get("ok") else None


def run_one(job, seq, args, ctx, log):
    """执行单条任务，返回 manifest record。"""
    t_start = time.time()
    rec = {
        "job_id": job["id"], "seq": seq, "status": "failed",
        "started_at": core.now_iso(),
        "prompt_raw": job["prompt"],
        "prompt": job["prompt"],
        "image": job.get("image"),
        "enhanced": False,
        "comfy_prompt_id": None,
        "outputs": [],
        "comfy_outputs": [],
        "error": None,
    }
    try:
        plan = job_plan(job, args)
    except Exception as e:
        rec["error"] = "参数非法: %s" % e
        rec["elapsed_s"] = round(time.time() - t_start, 1)
        return rec

    if plan["adjusted"]:
        log("[job %s] 请求 %dx%d x %d帧 超预算，自动降为 %dx%d（≈%d tokens）"
            % (job["id"], plan["requested"]["width"], plan["requested"]["height"],
               plan["requested"]["length"], plan["width"], plan["height"],
               plan["tokens"]))

    seed = resolve_seed(job, args.seed_mode, args.seed)
    prefix = job.get("prefix") or ("h3_%s" % core.slugify(job["id"], 16))
    rec.update({"seed": seed, "width": plan["width"], "height": plan["height"],
                "length": plan["length"], "steps": plan["steps"],
                "tokens": plan["tokens"], "adjusted": plan["adjusted"],
                "requested": plan["requested"], "prefix": prefix})

    prompt = job["prompt"]
    want_enhance = job.get("enhance", False) or args.enhance
    if want_enhance:
        if ctx.get("qwen_ready"):
            prompt, ok = core.qwen_enhance(prompt, qwen=args.qwen,
                                           model=ctx.get("qwen_model"), log=log)
            rec["enhanced"] = ok
            rec["prompt"] = prompt
        else:
            log("[job %s] 提示词引擎不可用，跳过扩写" % job["id"])

    image_name = None
    img_path = job.get("image")
    if not img_path and job.get("chain_from"):
        _src = (ctx.get("outputs_by_id") or {}).get(job["chain_from"])
        if _src and os.path.isfile(_src):
            try:
                img_path = core.extract_last_frame(
                    _src, os.path.join(ctx["batch_dir"], "_frames"),
                    tag=job["chain_from"])
                log("[job %s] 串联：取 %s 的尾帧作首帧"
                    % (job["id"], job["chain_from"]))
            except Exception as e:
                log("[job %s] 抽尾帧失败（%s），退化为文生视频" % (job["id"], e))
        else:
            log("[job %s] 串联源 %s 无产物，退化为文生视频"
                % (job["id"], job["chain_from"]))
    if img_path:
        if not os.path.isfile(img_path):
            rec["error"] = "首帧图不存在: %s" % img_path
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
        try:
            image_name = core.upload_image(img_path, comfy=args.comfy, dedupe=True)
            log("[job %s] 首帧已上传: %s" % (job["id"], image_name))
        except Exception as e:
            rec["error"] = "首帧上传失败: %s" % e
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec

    last_name = None
    last_path = job.get("last_frame")
    if last_path:
        if not os.path.isfile(last_path):
            rec["error"] = "尾帧图不存在: %s" % last_path
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
        try:
            last_name = core.upload_image(last_path, comfy=args.comfy, dedupe=True)
            log("[job %s] 尾帧已上传: %s" % (job["id"], last_name))
        except Exception as e:
            rec["error"] = "尾帧上传失败: %s" % e
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec

    ref_paths = job.get("refs") or []
    ref_names = []
    if ref_paths:
        if not isinstance(ref_paths, list) or len(ref_paths) > 9:
            rec["error"] = "refs 需要 1–9 张参考图"
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
        for rp in ref_paths:
            if not os.path.isfile(rp):
                rec["error"] = "参考图不存在: %s" % rp
                rec["elapsed_s"] = round(time.time() - t_start, 1)
                return rec
            try:
                n = core.upload_image(rp, comfy=args.comfy, dedupe=True)
                ref_names.append(n)
                log("[job %s] 参考图已上传: %s" % (job["id"], n))
            except Exception as e:
                rec["error"] = "参考图上传失败: %s" % e
                rec["elapsed_s"] = round(time.time() - t_start, 1)
                return rec
        rec["refs"] = ref_paths
        rec["mode"] = "r2v"

    ref_audio_names = []
    for rp in (job.get("ref_audios") or []):
        if not os.path.isfile(rp):
            rec["error"] = "参考音频不存在: %s" % rp
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
        try:
            ref_audio_names.append(core.upload_image(rp, comfy=args.comfy, dedupe=True))
            log("[job %s] 参考音频已上传: %s" % (job["id"], os.path.basename(rp)))
        except Exception as e:
            rec["error"] = "参考音频上传失败: %s" % e
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec

    ref_video_names = []
    for rp in (job.get("ref_videos") or []):
        if not os.path.isfile(rp):
            rec["error"] = "参考视频不存在: %s" % rp
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
        try:
            ref_video_names.append(core.upload_image(rp, comfy=args.comfy, dedupe=True))
            log("[job %s] 参考视频已上传: %s" % (job["id"], os.path.basename(rp)))
        except Exception as e:
            rec["error"] = "参考视频上传失败: %s" % e
            rec["elapsed_s"] = round(time.time() - t_start, 1)
            return rec
    if ref_audio_names:
        rec["ref_audios"] = len(ref_audio_names)
    if ref_video_names:
        rec["ref_videos"] = len(ref_video_names)

    cont_path = job.get("continuation_path") or ""
    if not cont_path and job.get("continuation_from"):
        cont_path = (ctx.get("latents_by_id") or {}).get(job["continuation_from"], "")
        if not cont_path:
            log("[job %s] 找不到续接源 %s 的 latent，退回普通生成"
                % (job["id"], job["continuation_from"]))
    if cont_path and ref_paths:
        log("[job %s] 参考图与 latent 续接互斥，忽略续接" % job["id"])
        cont_path = ""
    if cont_path:
        wf = core.build_continuation_workflow(
            prompt, plan["width"], plan["height"], plan["length"],
            plan["steps"], seed, cont_path,
            continuation_frames=str(job.get("continuation_frames") or "22"),
            prefix=prefix, use_lora=job.get("use_lora", True))
        rec["continuation"] = True
    elif ref_paths:
        wf = core.build_reference_workflow(
            prompt, plan["width"], plan["height"], plan["length"],
            plan["steps"], seed, ref_names, prefix=prefix,
            ref_image_size=job.get("ref_image_size") or "match",
            ref_video_names=ref_video_names, ref_audio_names=ref_audio_names,
            use_lora=job.get("use_lora", True))
    else:
        wf = core.build_workflow(prompt, plan["width"], plan["height"],
                                 plan["length"], plan["steps"], seed,
                                 image_name=image_name, prefix=prefix,
                                 last_frame_name=last_name,
                                 use_lora=job.get("use_lora", True),
                                 save_latent_prefix=job.get("save_latent"))
    if ctx.get("wf_dir"):
        with open(os.path.join(ctx["wf_dir"], "%03d_%s.json" % (seq, job["id"])),
                  "w", encoding="utf-8") as f:
            json.dump(wf, f, ensure_ascii=False, indent=1)

    if args.exclusive:
        core.wait_queue_idle(args.comfy, timeout=args.queue_wait, log=log)

    attempts = max(0, args.retries) + 1
    for attempt in range(1, attempts + 1):
        t_submit = time.time()
        try:
            pid = core.submit(args.comfy, wf)
        except Exception as e:
            rec["error"] = "提交失败: %s" % e
            log("[job %s] 第 %d/%d 次提交失败：%s"
                % (job["id"], attempt, attempts, e))
            if attempt < attempts:
                core.wait_backend(args.comfy, timeout=60, log=log)
                time.sleep(args.retry_delay)
                continue
            break
        rec["comfy_prompt_id"] = pid
        ctx["state"]["jobs"][job["id"]] = {
            "status": "submitted", "prompt_id": pid, "seq": seq,
            "width": plan["width"], "height": plan["height"],
            "length": plan["length"], "steps": plan["steps"],
            "seed": seed, "prompt": prompt, "prefix": prefix,
            "submitted_at": core.now_iso(),
        }
        core.save_state(ctx["state_path"], ctx["state"])
        log("[job %s] 已提交 %s（%dx%d x %d帧, %d步, seed=%d, ≈%d tokens）"
            % (job["id"], pid[:8], plan["width"], plan["height"],
               plan["length"], plan["steps"], seed, plan["tokens"]))

        res = core.poll_job(args.comfy, pid, timeout=args.timeout, log=log,
                            output_dir=ctx["output_dir"])
        rec["poll_status"] = res["status"]
        rec["attempt"] = attempt
        if res["status"] == "timeout":
            core.cancel_job(args.comfy, pid, log=log)

        if res["status"] == "success":
            outs = res.get("outputs") or []
            if not outs:
                outs = core.scan_outputs_since(ctx["output_dir"], t_submit, prefix)
            rec["comfy_outputs"] = outs
            base = output_base(job["id"], seq, seed, args.naming)
            copied = core.copy_outputs(outs, ctx["batch_dir"], base)
            rec["outputs"] = copied
            rec["status"] = "done" if copied else "failed"
            if not copied:
                rec["error"] = "任务成功但未找到产物文件（已扫盘兜底）"
            ctx["state"]["jobs"][job["id"]].update(
                {"status": rec["status"], "outputs": copied})
            core.save_state(ctx["state_path"], ctx["state"])
            if copied:
                ctx["outputs_by_id"][job["id"]] = copied[0]
            # 若本任务要求保存 AV latent，登记给后续续接任务
            if job.get("save_latent"):
                import glob
                pat = os.path.join(ctx["output_dir"],
                                   job["save_latent"] + "_*.safetensors")
                files = sorted(glob.glob(pat), key=os.path.getmtime)
                if files:
                    ctx["latents_by_id"][job["id"]] = os.path.basename(files[-1])
                    ctx["state"]["jobs"][job["id"]]["latent"] = os.path.basename(files[-1])
                    log("[job %s] 已保存 AV latent: %s"
                        % (job["id"], os.path.basename(files[-1])))
                else:
                    log("[job %s] 警告：没找到 SaveLatent 产物（%s）"
                        % (job["id"], pat))
            break

        rec["error"] = res.get("error")
        log("[job %s] 第 %d/%d 次失败（%s）：%s"
            % (job["id"], attempt, attempts, res["status"], res.get("error")))
        if res["status"] == "error" and attempt >= 1:
            break            # 执行错误是确定性的，重试只会重复失败
        if attempt < attempts:
            core.wait_backend(args.comfy, timeout=120, log=log)
            time.sleep(args.retry_delay)
    rec["elapsed_s"] = round(time.time() - t_start, 1)
    rec["finished_at"] = core.now_iso()
    return rec


def main(argv=None):
    args = parse_args(argv)
    base_dir = os.path.join(os.path.abspath(args.out), args.batch)
    os.makedirs(base_dir, exist_ok=True)
    log = Tee(os.path.join(base_dir, "runner.log"))
    log("MiniMax-H3 Runner 批次=%s 目录=%s" % (args.batch, base_dir))

    if args.check:
        try:
            settings = core.read_desktop_settings()
            core.ensure_backend(args.comfy, boot_timeout=args.boot_timeout,
                                allow_launch=args.start,
                                allow_direct=args.direct_start,
                                install_dir=core.detect_install_dir(settings),
                                log=log)
        except Exception as e:
            log("[pre] %s" % e)
            log.close()
            return 2
        res = core.preflight(args.comfy, check_model_files=not args.no_model_check,
                             allow_multi=args.allow_multi_instance)
        log(core.describe_preflight(res))
        if not res["ok"]:
            log("[pre] 结论：不可出片")
            log.close()
            return 2
        log("[pre] 结论：可以出片")
        log.close()
        return 0

    try:
        defaults = {"width": args.width, "height": args.height,
                    "length": args.length, "steps": args.steps}
        jobs = core.load_jobs(args.jobs, defaults=defaults)
    except Exception as e:
        log("[清单] 读取失败：%s" % e)
        log.close()
        return 3
    if args.limit and args.limit > 0:
        jobs = jobs[:args.limit]
    if not jobs:
        log("[清单] 没有任何任务")
        log.close()
        return 3
    log("[清单] 共 %d 条任务：%s" % (len(jobs), args.jobs))

    if args.dry_run:
        rows = []
        wf_dir = base_dir if args.emit_workflows else None
        ctx = {"wf_dir": wf_dir}
        for i, job in enumerate(jobs, 1):
            try:
                plan = job_plan(job, args)
                seed = resolve_seed(job, args.seed_mode, args.seed)
                refs = job.get("refs") or []
                if refs:
                    wf = core.build_reference_workflow(
                        job["prompt"], plan["width"], plan["height"],
                        plan["length"], plan["steps"], seed,
                        [os.path.basename(r) for r in refs],
                        prefix=job.get("prefix") or "dry",
                        ref_video_names=[os.path.basename(x) for x in (job.get("ref_videos") or [])],
                        ref_audio_names=[os.path.basename(x) for x in (job.get("ref_audios") or [])],
                        use_lora=job.get("use_lora", True))
                else:
                    wf = core.build_workflow(job["prompt"], plan["width"],
                                             plan["height"], plan["length"],
                                             plan["steps"], seed,
                                             image_name=(os.path.basename(job["image"]) if job.get("image") else None),
                                             prefix=job.get("prefix") or "dry",
                                             last_frame_name=(os.path.basename(job["last_frame"]) if job.get("last_frame") else None),
                                             use_lora=job.get("use_lora", True))
                if wf_dir:
                    with open(os.path.join(wf_dir, "%03d_%s.json" % (i, job["id"])),
                              "w", encoding="utf-8") as f:
                        json.dump(wf, f, ensure_ascii=False, indent=1)
                rows.append((i, job["id"], "%dx%d" % (plan["width"], plan["height"]),
                             plan["length"], "%.1f" % (plan["length"] / 24.0),
                             plan["tokens"], plan["steps"],
                             ("r2v·%d参考" % len(refs)) if refs else ("降档" if plan["adjusted"] else "OK")))
            except Exception as e:
                rows.append((i, job["id"], "-", "-", "-", "-", "-", "拒绝:%s" % e))
        print_plan_table(rows)
        log("[dry-run] 未提交任何任务")
        log.close()
        return 0

    ctx = {
        "batch_dir": base_dir,
        "state_path": os.path.join(base_dir, "state.json"),
        "output_dir": core.detect_output_dir(),
        "state": core.load_state(os.path.join(base_dir, "state.json")),
        "wf_dir": base_dir if args.emit_workflows else None,
        "outputs_by_id": {},
        "latents_by_id": {},
    }
    ctx["state"].setdefault("jobs", {})
    ctx["state"]["batch"] = args.batch
    # 续跑时恢复"已完成任务的产物"，串联任务才能接着抽尾帧
    for _jid, _st in ctx["state"]["jobs"].items():
        _outs = _st.get("outputs") or []
        if _st.get("status") == "done" and _outs and os.path.isfile(_outs[0]):
            ctx["outputs_by_id"][_jid] = _outs[0]
        if _st.get("latent"):
            ctx["latents_by_id"][_jid] = _st["latent"]

    ready = preflight_or_die(args, log)
    if ready is None:
        log("[pre] 预检失败，终止")
        log.close()
        return 2

    ctx["qwen_ready"] = False
    if args.enhance or any(j.get("enhance") for j in jobs):
        if args.start_qwen:
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "qwen3vl-server.sh")
            if os.path.isfile(script):
                log("[qwen] 启动提示词引擎 ...")
                env = dict(os.environ,
                           H3_QWEN_LOG=os.path.join(base_dir, "qwen3vl-server.log"))
                try:
                    subprocess.call(["bash", script, "start"], env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=180)
                except Exception as e:
                    log("[qwen] 启动失败：%s" % e)
        ctx["qwen_ready"] = core.qwen_ready(args.qwen)
        if ctx["qwen_ready"]:
            ctx["qwen_model"] = core.qwen_model_id(args.qwen)
            log("[qwen] 引擎就绪，模型 id=%s" % ctx["qwen_model"])
        else:
            log("[qwen] 引擎未就绪，全部任务按原始提示词出片")

    results = []
    manifest = os.path.join(base_dir, "manifest.jsonl")
    t_all = time.time()
    for i, job in enumerate(jobs, 1):
        prev = ctx["state"]["jobs"].get(job["id"]) or {}
        if (args.resume and prev.get("status") == "done" and prev.get("outputs")
                and all(os.path.isfile(p) for p in prev["outputs"])):
            log("[job %s] 续跑跳过（已完成）" % job["id"])
            results.append({"job_id": job["id"], "seq": i, "status": "skipped",
                            "outputs": prev.get("outputs") or []})
            continue
        if args.resume and prev.get("prompt_id") and prev.get("status") == "submitted":
            log("[job %s] 发现未完成任务 %s，先续查"
                % (job["id"], prev["prompt_id"][:8]))
            res = core.poll_job(args.comfy, prev["prompt_id"],
                                timeout=args.timeout, log=log,
                                output_dir=ctx["output_dir"])
            if res["status"] == "success":
                outs = res.get("outputs") or []
                base = output_base(job["id"], i, prev.get("seed"),
                                   args.naming)
                copied = core.copy_outputs(outs, base_dir, base)
                rec = {"job_id": job["id"], "seq": i, "status": "done",
                       "seed": prev.get("seed"), "width": prev.get("width"),
                       "height": prev.get("height"), "length": prev.get("length"),
                       "steps": prev.get("steps"), "outputs": copied,
                       "comfy_outputs": outs, "resumed": True,
                       "prompt": prev.get("prompt")}
                core.append_manifest(manifest, rec)
                ctx["state"]["jobs"][job["id"]]["status"] = "done"
                ctx["state"]["jobs"][job["id"]]["outputs"] = copied
                core.save_state(ctx["state_path"], ctx["state"])
                log("[job %s] 续查成功，产物 %d 个" % (job["id"], len(copied)))
                results.append(rec)
                continue
            log("[job %s] 续查未成功（%s），重新提交" % (job["id"], res["status"]))

        log("──── [%d/%d] %s: %s" % (i, len(jobs), job["id"], job["prompt"][:60]))
        rec = run_one(job, i, args, ctx, log)
        rec["seq"] = i
        core.append_manifest(manifest, rec)
        results.append(rec)
        ctx["state"]["jobs"].setdefault(job["id"], {}).update({
            "status": rec["status"],
            "outputs": rec.get("outputs") or [],
            "error": rec.get("error"),
            "finished_at": core.now_iso(),
        })
        core.save_state(ctx["state_path"], ctx["state"])
        if rec["status"] == "done":
            log("[job %s] 完成，用时 %s，产物：%s"
                % (job["id"], core.fmt_dur(rec.get("elapsed_s") or 0),
                   ", ".join(os.path.basename(p) for p in rec["outputs"])))
        else:
            log("[job %s] 失败：%s" % (job["id"], rec.get("error")))
            if args.stop_on_error:
                log("[runner] --stop-on-error，中止后续任务")
                break
        if i < len(jobs) and args.cooldown > 0:
            time.sleep(args.cooldown)

    # 汇总
    total = len(results)
    done = sum(1 for r in results if r.get("status") == "done")
    skipped = sum(1 for r in results if r.get("status") == "skipped")
    failed = total - done - skipped
    log("════════ 批次汇总 ════════")
    log("总计 %d / 成功 %d / 跳过 %d / 失败 %d / 总用时 %s"
        % (total, done, skipped, failed, core.fmt_dur(time.time() - t_all)))
    if done:
        log("产物目录：%s" % base_dir)
    log("清单：%s" % manifest)
    log.close()
    if failed:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[runner] 人工中断，状态已保存，可 --resume 续跑")
        sys.exit(130)
