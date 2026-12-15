"""Take PSNR check: sample frames and report how much the picture changes."""
import json
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg") or os.path.join(HERE, "bin", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE") or shutil.which("ffprobe") or os.path.join(HERE, "bin", "ffprobe")


def _run(args, timeout=30):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stderr.decode("utf-8", "replace")


def duration_of(path):
    rc, err = _run([FFMPEG, "-hide_banner", "-i", path])
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return 0.0

def extract(path, t, out):
    vf = "crop=iw*0.6:ih*0.6,scale=256:-1"
    rc, err = _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", "%.3f" % t, "-i", path, "-frames:v", "1", "-vf", vf, out])
    return rc == 0 and os.path.isfile(out), err


def psnr(a, b):
    rc, err = _run([FFMPEG, "-hide_banner", "-i", a, "-i", b,
                    "-lavfi", "[0:v][1:v]psnr", "-f", "null", "-"])
    m = re.search(r"average:([0-9.]+)", err)
    return float(m.group(1)) if m else None


def verify(path):
    dur = duration_of(path)
    if dur <= 0:
        return {"ok": False, "error": "读不到视频时长"}
    fracs = [0.2, 0.5, 0.8]
    tmp = tempfile.mkdtemp(prefix="psnr_")
    frames = []
    try:
        for i, f in enumerate(fracs):
            out = os.path.join(tmp, "f%d.png" % i)
            ok, err = extract(path, dur * f, out)
            if not ok:
                return {"ok": False, "error": "抽帧失败: %s" % err[-200:]}
            frames.append(out)
        pairs = [("20%-50%", psnr(frames[0], frames[1])),
                 ("50%-80%", psnr(frames[1], frames[2])),
                 ("20%-80%", psnr(frames[0], frames[2]))]
        vals = [v for _, v in pairs if v is not None]
        avg = sum(vals) / len(vals) if vals else None
        note = "全画面中心裁切 60%，不是人脸专用"
        if avg is not None and avg > 35:
            note += "；PSNR >35dB，画面几乎没变，情绪拍可能没发生"
        elif avg is not None and avg < 30:
            note += "；PSNR <30dB，画面变化明显"
        return {"ok": True, "duration": round(dur, 3),
                "psnr": {k: v for k, v in pairs}, "average": round(avg, 2) if avg else None,
                "note": note}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
