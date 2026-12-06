"""Рендер вертикального видео по шаблону (тот же шаблон, что делает веб-версия reel-templater)."""
import json, math, os, re, shutil, subprocess


def _find_ffmpeg():
    """ffmpeg из системы, а если его нет (как на bothost) — встроенный из pip-пакета imageio-ffmpeg."""
    if not os.environ.get("FORCE_BUNDLED"):
        p = shutil.which("ffmpeg")
        if p:
            return p
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


FFMPEG = _find_ffmpeg()
FFPROBE = None if os.environ.get("FORCE_BUNDLED") else shutil.which("ffprobe")

W, H, FPS = 1080, 1920, 30
HERE = os.path.dirname(os.path.abspath(__file__))
TPL_DIR = os.path.join(HERE, "template")
MASK_DIR = os.path.join(HERE, "cache")
os.makedirs(MASK_DIR, exist_ok=True)

DEFAULTS = {
    "name": "Основной", "bgFile": None, "bannerFile": None,
    "meme": {"shape": "circle", "w": 800, "h": 800, "heightAuto": True, "radius": 60, "cx": 540, "cy": 960},
    "banner": {"w": 600, "cx": 540, "cy": 280, "rotate": 0, "onTop": True},
    "border": {"on": False, "color": "#4de1ff", "w": 6, "amp": 10, "glow": 14},
}


def load_template():
    t = json.loads(json.dumps(DEFAULTS))
    p = os.path.join(TPL_DIR, "template.json")
    if os.path.exists(p):
        raw = json.load(open(p, encoding="utf8"))
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(t.get(k), dict):
                t[k].update(v)
            else:
                t[k] = v
    return t


def save_template(t):
    os.makedirs(TPL_DIR, exist_ok=True)
    json.dump(t, open(os.path.join(TPL_DIR, "template.json"), "w", encoding="utf8"), ensure_ascii=False, indent=2)


def even(n):
    return max(2, int(n / 2 + 0.5) * 2)


def rnd(n):
    return int(math.floor(n + 0.5))


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        tail = " ".join(r.stderr.strip().split("\n")[-4:]) or f"{cmd[0]} exit {r.returncode}"
        raise RuntimeError(tail)
    return r.stdout


def probe_ffmpeg(path):
    """Запасной вариант без ffprobe: разбираем вывод ffmpeg -i."""
    err = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True).stderr
    d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", err)
    v = re.search(r"Video: .*?, (\d{2,5})x(\d{2,5})", err)
    if not v:
        raise RuntimeError("В файле нет видеодорожки")
    if not d:
        raise RuntimeError("Не удалось определить длительность")
    w, h = int(v.group(1)), int(v.group(2))
    rm = re.search(r"rotation of (-?[\d.]+) degrees", err) or re.search(r"rotate\s*:\s*(-?\d+)", err)
    if rm and abs(int(float(rm.group(1)))) in (90, 270):
        w, h = h, w
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))
    return {"w": w, "h": h, "duration": dur, "audio": bool(re.search(r"Stream #.*Audio:", err))}


def probe(path):
    if not FFPROBE:
        return probe_ffmpeg(path)
    j = json.loads(run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]))
    v = next((s for s in j["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise RuntimeError("В файле нет видеодорожки")
    w, h = v["width"], v["height"]
    rot = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rot = abs(int(float(sd["rotation"])))
    rot = rot or abs(int(v.get("tags", {}).get("rotate", 0) or 0))
    if rot in (90, 270):
        w, h = h, w
    dur = float(j["format"].get("duration") or v.get("duration") or 0)
    if dur <= 0:
        raise RuntimeError("Не удалось определить длительность")
    return {"w": w, "h": h, "duration": dur, "audio": any(s["codec_type"] == "audio" for s in j["streams"])}


def _lavfi_png(src, out):
    run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", src, "-frames:v", "1", out])


def ensure_mask(w, h, r):
    f = os.path.join(MASK_DIR, f"{w}x{h}r{round(r)}.png")
    if not os.path.exists(f):
        R = max(0, r)
        expr = f"clip(255*({R}-hypot(max(abs(X+0.5-W/2)-(W/2-{R}),0),max(abs(Y+0.5-H/2)-(H/2-{R}),0)))+128,0,255)"
        _lavfi_png(f"color=c=black:s={w}x{h},format=gray,geq=lum='{expr}'", f)
    return f


def ensure_ring(rw, rh, a, b, r, t):
    f = os.path.join(MASK_DIR, f"ring_{rw}x{rh}_{a}x{b}_r{round(r)}_t{t}.png")
    if not os.path.exists(f):
        qx, qy = f"(abs(X+0.5-W/2)-{a - r})", f"(abs(Y+0.5-H/2)-{b - r})"
        sdf = f"(min(max({qx},{qy}),0)+hypot(max({qx},0),max({qy},0))-{r})"
        _lavfi_png(f"color=c=black:s={rw}x{rh},format=gray,geq=lum='clip(255*({t / 2}-abs({sdf}))+128,0,255)'", f)
    return f


def loop_input(path):
    e = os.path.splitext(path)[1].lower()
    if e in (".png", ".jpg", ".jpeg", ".webp"):
        return ["-loop", "1", "-framerate", str(FPS), "-i", path]
    if e == ".gif":
        return ["-ignore_loop", "0", "-i", path]
    return ["-stream_loop", "-1", "-i", path]


def render(tpl, src, out):
    if not tpl.get("bgFile"):
        raise RuntimeError("В шаблоне нет фона: пришли картинку с подписью /bg")
    info = probe(src)
    m, bd = tpl["meme"], tpl["border"]
    mw = even(m["w"])
    mh = mw if m["shape"] == "circle" else (even(mw * info["h"] / info["w"]) if m["heightAuto"] else even(m["h"]))
    radius = min(mw, mh) / 2 if m["shape"] == "circle" else min(m["radius"], min(mw, mh) / 2)
    mask = ensure_mask(mw, mh, radius)
    bg = os.path.join(TPL_DIR, tpl["bgFile"])
    banner = os.path.join(TPL_DIR, tpl["bannerFile"]) if tpl.get("bannerFile") else None

    args = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", *loop_input(bg), "-i", src,
            "-loop", "1", "-framerate", str(FPS), "-i", mask]
    pad = rw = rh = 0
    if bd["on"]:
        pad = even(math.ceil(bd["w"] / 2 + bd["amp"] * 1.5 + bd["glow"] * 2 + 8))
        rw, rh = mw + pad * 2, mh + pad * 2
        args += ["-loop", "1", "-framerate", str(FPS), "-i", ensure_ring(rw, rh, mw / 2, mh / 2, radius, bd["w"])]
    ban_idx = 4 if bd["on"] else 3
    if banner:
        args += loop_input(banner)

    mx, my = rnd(m["cx"] - mw / 2), rnd(m["cy"] - mh / 2)
    f = [
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS},format=yuv420p[bg]",
        f"[1:v]scale={mw}:{mh}:force_original_aspect_ratio=increase,crop={mw}:{mh},setsar=1,fps={FPS},format=rgba[mv]",
        "[2:v]format=gray[mk]",
        "[mv][mk]alphamerge[meme]",
    ]

    def meme_overlay(inp, o):
        if not bd["on"]:
            return f"[{inp}][meme]overlay=x={mx}:y={my}:format=auto[{o}]"
        nw, nh, k = math.ceil(rw / 14), math.ceil(rh / 14), min(100, bd["amp"] * 3)
        hexc = bd["color"][1:]

        def noise(lbl, seed):
            return (f"color=c=gray:s={nw}x{nh}:r=15,format=gray,noise=alls={k}:allf=t:all_seed={seed},"
                    f"scale={rw}:{rh}:flags=bicubic,fps={FPS},format=gray[{lbl}]")
        return ";".join([
            f"[3:v]format=gray,fps={FPS}[rg{o}]",
            noise(f"xm{o}", 11), noise(f"ym{o}", 77),
            f"[rg{o}][xm{o}][ym{o}]displace=edge=smear,split=2[cr{o}][gl{o}]",
            f"[gl{o}]gblur=sigma={max(1, bd['glow'])},lut=y='clip(val*2.5,0,255)'[hl{o}]",
            f"color=c=0x{hexc}:s={rw}x{rh}:r={FPS},format=rgba[hc{o}]",
            f"[hc{o}][hl{o}]alphamerge[halo{o}]",
            f"color=c=white:s={rw}x{rh}:r={FPS},format=rgba[cc{o}]",
            f"[cc{o}][cr{o}]alphamerge[core{o}]",
            f"[{inp}][meme]overlay=x={mx}:y={my}:format=auto[{o}a]",
            f"[{o}a][halo{o}]overlay=x={mx - pad}:y={my - pad}:format=auto[{o}b]",
            f"[{o}b][core{o}]overlay=x={mx - pad}:y={my - pad}:format=auto[{o}]",
        ])

    if banner:
        b = tpl["banner"]
        chain = f"[{ban_idx}:v]format=rgba,fps={FPS},scale={even(b['w'])}:-2"
        if b["rotate"]:
            chain += f",rotate=a='t*{b['rotate']}*PI/180':c=none:ow='hypot(iw,ih)':oh='hypot(iw,ih)'"
        f.append(chain + "[ban]")

        def ban_overlay(inp, o):
            return f"[{inp}][ban]overlay=x='{rnd(b['cx'])}-w/2':y='{rnd(b['cy'])}-h/2':format=auto[{o}]"
        if b["onTop"]:
            f += [meme_overlay("bg", "l1"), ban_overlay("l1", "l2")]
        else:
            f += [ban_overlay("bg", "l1"), meme_overlay("l1", "l2")]
        f.append("[l2]format=yuv420p[v]")
    else:
        f += [meme_overlay("bg", "l1"), "[l1]format=yuv420p[v]"]

    args += ["-filter_complex", ";".join(f), "-map", "[v]"]
    if info["audio"]:
        args += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "44100"]
    args += ["-t", f"{info['duration']:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", os.environ.get("PRESET", "veryfast"), "-threads", os.environ.get("FF_THREADS", "0"),
             "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]
    run(args, timeout=1800)
    return info
