"""30s 1080x1920 reel: Wikimedia Commons clips (CC0/PD/CC BY) + slow zoom + crossfades + kinetic captions + lower third + edge-tts VO + music."""
import sys, json, asyncio, subprocess, math, re
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from common import *

FPS, W, H, DUR = 30, 1080, 1920, 30.0
NF = int(FPS * DUR)
SW, SH = 1188, 2112            # pre-scaled source size (10% headroom for zoom)
NSEG, XF = 5, 0.5              # clips, crossfade seconds
SEG = (DUR + (NSEG - 1) * XF) / NSEG
VO_START = 2.2
R = CONTENT.get("reel", {})
DATE = R.get("date_label", "Nov 26, 2026")      # shown in the intro and the lower third
VOICE = "en-US-AndrewNeural"
FIT = R.get("fit", "crop")       # "crop" (approved): portrait crop at fx; "blur": whole clip over a blurred copy
TTS_WAIT = (8, 15)   # seconds between the 3 TTS tries; if all fail, the engine moves on to the next story
TMP = CACHE / "reel"
TMP.mkdir(exist_ok=True)


def ease_out(x):
    x = min(max(x, 0), 1)
    return 1 - (1 - x) ** 3


def ease_io(x):
    x = min(max(x, 0), 1)
    return x * x * (3 - 2 * x)


def ffprobe_dur(p):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", str(p)]).strip())


# ---------------- voiceover ----------------
async def _tts(text, rate, out):
    import edge_tts
    words = []
    c = edge_tts.Communicate(text, VOICE, rate=rate, boundary="WordBoundary")
    with open(out, "wb") as fh:
        async for ch in c.stream():
            if ch["type"] == "audio":
                fh.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                words.append({"w": ch["text"], "s": ch["offset"] / 1e7, "d": ch["duration"] / 1e7})
    return words


# Voice segments (default for every reel): each TTS segment gets a 0.15s fade-in/out applied over padded
# silence (never over a word), and segments are joined with a short silence gap -- no hard splices, no clipped
# sibilants. "voiceover" in content.json may be one string (one segment) or a list of strings (one per segment).
VO_SR = 24000
VO_FADE = 0.15
VO_GAP = 0.20
VO_EDGE_DB = -45      # an edge louder than this means the take was cut mid-word


def _decode(p):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(p), "-f", "f32le", "-ac", "1", "-ar", str(VO_SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).copy()


def _db(x):
    return 20 * math.log10(float(np.sqrt(np.mean(x ** 2))) + 1e-9) if len(x) else -180.0


def _hiss_ratio(x):
    """Share of energy above 5 kHz (high = sibilant/hissy)."""
    if len(x) < 64:
        return 0.0
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / VO_SR)
    return float(sp[f >= 5000].sum() / (sp.sum() + 1e-12))


def check_segment(a, words, k):
    """Report on one segment's joins: cut mid-word at either edge, or a hissy final syllable."""
    e = int(0.02 * VO_SR)
    notes = []
    if _db(a[:e]) > VO_EDGE_DB:
        notes.append(f"starts mid-sound ({_db(a[:e]):.0f} dB)")
    if _db(a[-e:]) > VO_EDGE_DB:
        notes.append(f"ends mid-sound ({_db(a[-e:]):.0f} dB)")
    if words:
        end = int((words[-1]["s"] + words[-1]["d"]) * VO_SR)
        hr = _hiss_ratio(a[max(end - int(0.08 * VO_SR), 0):end + int(0.12 * VO_SR)])
        if hr > 0.35:
            notes.append(f"hissy tail on '{words[-1]['w']}' ({hr:.0%} >5 kHz)")
    print(f"  VO segment {k}: {len(a) / VO_SR:.2f}s, " + ("; ".join(notes) + " -> fades + gap fix it" if notes else "clean edges"))


def fade_segment(a, words):
    """Pad with silence so the 0.15s fades sit entirely outside speech, then apply raised-cosine fades.
    Returns (audio, lead_pad_seconds)."""
    first = words[0]["s"] if words else 0.0
    last = (words[-1]["s"] + words[-1]["d"]) if words else len(a) / VO_SR
    lead = max(0.0, VO_FADE + 0.02 - first)
    tail = max(0.0, VO_FADE + 0.02 - (len(a) / VO_SR - last))
    a = np.concatenate([np.zeros(int(lead * VO_SR), np.float32), a, np.zeros(int(tail * VO_SR), np.float32)])
    n = int(VO_FADE * VO_SR)
    ramp = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n))).astype(np.float32)
    a[:n] *= ramp
    a[-n:] *= ramp[::-1]
    return a, lead


def tts_retry(text, rate, out, tries=3):
    """edge-tts now and then answers with no audio (NoAudioReceived) or drops the connection: retry after a short wait."""
    import time
    for i in range(tries):
        try:
            words = asyncio.run(_tts(text, rate, out))
            if words and out.stat().st_size > 0:
                return words
            err = "empty audio"
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        if i == tries - 1:
            raise SystemExit(f"voiceover TTS failed {tries} times: {err}")
        print(f"  TTS attempt {i + 1} failed ({err}); retrying", flush=True)
        time.sleep(TTS_WAIT[i])


def _tokens(text):
    return re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?", text)


def split_points(words, segments):
    """Word indexes where each segment after the first starts, in one TTS take of the whole script. Each cut goes
    at the longest pause within 2 words of where the segment's word count says it should be."""
    import itertools
    exp = list(itertools.accumulate(len(_tokens(x)) for x in segments))      # expected start of segment k+1
    cuts = []
    for k, expected in enumerate(exp[:-1]):
        prev = cuts[-1] if cuts else 0
        nxt = exp[k + 1] if k + 1 < len(exp) - 1 else len(words)            # never reach past the next segment
        lo, hi = max(prev + 1, expected - 2), min(len(words) - 1, expected + 2, nxt - 1)
        if lo > hi:
            cuts.append(min(max(expected, prev + 1), len(words) - 1))
            continue
        gap = lambda i: words[i]["s"] - (words[i - 1]["s"] + words[i - 1]["d"])
        cuts.append(max(range(lo, hi + 1), key=lambda i: (gap(i), -abs(i - expected))))
    return cuts


def build_voice(segments, rate):
    """One TTS request for the whole script, split at the sentence pauses into the segments, each faded and joined
    with a short silence gap. Returns (wav path, words, duration)."""
    mp3 = TMP / "voice_all.mp3"
    all_words = tts_retry(" ".join(x.strip() for x in segments), rate, mp3)
    audio = _decode(mp3)
    cuts = split_points(all_words, segments)
    bounds = [0] + [int((all_words[i - 1]["s"] + all_words[i - 1]["d"] + all_words[i]["s"]) / 2 * VO_SR) for i in cuts]         + [len(audio)]
    widx = [0] + cuts + [len(all_words)]
    parts, words, t = [], [], 0.0
    for k in range(len(bounds) - 1):
        a = audio[bounds[k]:bounds[k + 1]].copy()
        t0 = bounds[k] / VO_SR
        sw = [{**w, "s": w["s"] - t0} for w in all_words[widx[k]:widx[k + 1]]]
        check_segment(a, sw, k)
        a, lead = fade_segment(a, sw)
        if k:
            parts.append(np.zeros(int(VO_GAP * VO_SR), np.float32))
            t += VO_GAP
        words += [{**w, "s": w["s"] + t + lead} for w in sw]
        parts.append(a)
        t += len(a) / VO_SR
    out = TMP / "voice.wav"
    pcm = (np.clip(np.concatenate(parts), -1, 1) * 32767).astype("<i2")
    import wave
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(VO_SR)
        wf.writeframes(pcm.tobytes())
    return out, words, t


def voiceover():
    segments = R["voiceover"] if isinstance(R["voiceover"], list) else [R["voiceover"]]
    for rate in ("+4%", "+8%", "+12%", "+16%"):
        out, words, dur = build_voice(segments, rate)
        follow = next((w["s"] for w in words if w["w"].lower() == "follow"), dur)
        if VO_START + dur <= DUR - 0.6 and VO_START + follow <= DUR - 3.2:
            break
    else:
        raise SystemExit(f"voiceover too long: {dur:.1f}s even at {rate} (max {DUR - 0.6 - VO_START:.1f}s); shorten the script")
    print(f"  VO {dur:.2f}s at {rate}, {len(words)} words, {len(segments)} segment(s)")
    toks = " ".join(segments).split()
    ti = 0
    for w in words:
        w["s"] += VO_START
        for j in range(ti, min(ti + 4, len(toks))):
            if w["w"].lower().strip("'") in toks[j].lower():
                w["w"] = toks[j].rstrip()
                ti = j + 1
                break
    json.dump(words, open(TMP / "words.json", "w"), indent=1)
    return out, words, VO_START + follow


# ---------------- clips ----------------
def resolve_clip(cl):
    """Pixabay first; if that fails, the clip's Wikimedia Commons backup (with its own start/fx).
    Returns (local path, effective clip spec, credit key)."""
    import media
    if cl.get("pixabay"):
        key = f"reel:pixabay:{cl['pixabay']}"
        try:
            return media.pixabay_video(cl["pixabay"], key), cl, key
        except Exception as e:
            if not cl.get("backup"):
                raise
            print(f"  pixabay {cl['pixabay']} failed ({e}); using Commons backup", flush=True)
        cl = {**cl["backup"]}
    key = "reel:" + cl["commons"]
    p, _ = media.commons_video(cl["commons"], key)
    return p, cl, key


def prep_clips(test=False):
    """Cut each clip from its source (Pixabay, Commons backup): portrait crop placed on the subject (fx), 30fps, graded."""
    import media
    paths, keys = [], []
    for i, cl in enumerate(R["clips"][:NSEG]):
        out = TMP / f"seg{i}.mp4"
        key = None
        if test:
            src = ["-f", "lavfi", "-i", f"gradients=s={SW}x{SH}:speed=0.03:seed={i + 3}:n=4,format=yuv420p"]
        else:
            p, cl, key = resolve_clip(cl)
            m = media.load_credits()[key]
            print(f"  clip {i}: {m['title'][:50]} @ {cl['start']}s ({m['via']}, {m['author'][:40]})")
            src = ["-ss", f"{cl['start']:.2f}", "-i", str(p)]
        if key:
            keys.append(key)
        fx = cl.get("fx", 0.5)
        grade_f = cl.get("eq", "eq=contrast=1.06:saturation=0.92")
        if FIT == "blur":
            # whole frame visible: the clip fitted to the width over a blurred, darkened full-bleed copy of itself
            vf = (f"split[a][b];[a]scale=-2:{SH}:flags=lanczos,crop={SW}:{SH}:(iw-{SW})*{fx}:0,"
                  f"boxblur=40:3,eq=brightness=-0.10:saturation=0.85[bg];"
                  f"[b]scale={SW}:{SH}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS},setsar=1,{grade_f}")
        else:
            vf = (f"scale=-2:{SH}:flags=lanczos,crop={SW}:{SH}:(iw-{SW})*{fx}:0,"
                  f"fps={FPS},setsar=1,{grade_f}")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *src, "-t", f"{SEG + 0.1:.2f}",
                        "-filter_complex" if FIT == "blur" else "-vf", vf,
                        "-an", "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)],
                       check=True)
        n = ffprobe_dur(out)
        if n < SEG - 0.05:
            raise SystemExit(f"clip {i} too short ({n:.2f}s) - source chunk ended early")
        paths.append(out)
    return paths, list(dict.fromkeys(keys))


class Reader:
    def __init__(self, path):
        self.p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.last = None
        self.n = 0

    def next(self):
        buf = self.p.stdout.read(SW * SH * 3)
        if len(buf) == SW * SH * 3:
            self.last = Image.frombuffer("RGB", (SW, SH), buf, "raw", "RGB", 0, 1)
        self.n += 1
        return self.last

    def close(self):
        self.p.kill()


def zoom_frame(img, seg_i, local_t):
    p = local_t / SEG
    z = 1.0 + 0.09 * (p if seg_i % 2 == 0 else 1 - p)
    cw, ch = SW / z, SH / z
    dx = (SW - cw) / 2 + (12 * (p - 0.5) if seg_i % 2 else -12 * (p - 0.5))
    dy = (SH - ch) / 2
    return img.transform((W, H), Image.EXTENT, (dx, dy, dx + cw, dy + ch), Image.BILINEAR)


# ---------------- overlay elements ----------------
def static_shade():
    """Top+bottom gradient for legibility plus a soft vignette."""
    g = vgradient(W, H, [(0, (0, 0, 0, 150)), (0.14, (0, 0, 0, 40)), (0.4, (0, 0, 0, 0)),
                         (0.55, (0, 0, 0, 40)), (0.8, (0, 0, 0, 160)), (1, (0, 0, 0, 200))])
    yy, xx = np.mgrid[0:H, 0:W]
    v = np.clip((((xx - W / 2) / (W * 0.75)) ** 2 + ((yy - H / 2) / (H * 0.75)) ** 2) - 0.25, 0, 1) * 170
    vig = np.zeros((H, W, 4), np.uint8)
    vig[..., 3] = v.astype(np.uint8)
    return Image.alpha_composite(g, Image.fromarray(vig, "RGBA"))


def lower_third():
    """Pre-render the headline bar (RGBA)."""
    pw = 880
    im = Image.new("RGBA", (pw, 260), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    fk = font("Montserrat", "ExtraBold", 22)
    kt = R["kicker"]
    kw = tracked_len(d, kt, fk, 3)
    hf, hl = fit_text(d, R["headline"], "Inter", "ExtraBold", pw - 70, 2, 54, 36)
    h_text = len(hl) * int(hf.size * 1.12)
    ph = 74 + h_text + 58
    d.rounded_rectangle((0, 0, pw, ph), radius=14, fill=(10, 10, 11, 228))
    d.rectangle((0, 0, 10, ph), fill=AMBER)
    d.rounded_rectangle((36, 26, 36 + kw + 30, 26 + 38), radius=6, fill=AMBER)
    tracked(d, (51, 33), kt, fk, BLACK, 3)
    y = 82
    for ln in hl:
        d.text((36, y), ln, font=hf, fill=WHITE)
        y += int(hf.size * 1.12)
    fs = font("Inter", "Medium", 22)
    d.text((36, y + 12), f"via {R['source']}  ·  {DATE}", font=fs, fill=STEEL_L)
    return im.crop((0, 0, pw, ph + 2))


def caption_groups(words, end_t):
    groups, cur = [], []
    for w in words:
        if w["s"] >= end_t - 0.05:
            break
        cur.append(w)
        if len(cur) == 3 or re.search(r"[.,!?]$", w["w"]):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    for i, g in enumerate(groups):
        g_end = g[-1]["s"] + g[-1]["d"] + 0.25
        nxt = groups[i + 1][0]["s"] if i + 1 < len(groups) else end_t
        groups[i] = {"words": g, "start": g[0]["s"], "end": min(nxt, max(g_end, g[0]["s"] + 0.6), end_t)}
    return groups


CAP_F = None


def caption_layer(group, t):
    """Kinetic word-by-word caption: words appear as spoken with a pop; current word amber."""
    global CAP_F
    if CAP_F is None:
        CAP_F = font("Montserrat", "Black", 92)
    f = CAP_F
    toks = [re.sub(r"[,.]$", "", w["w"]).upper() for w in group["words"]]
    tmp = ImageDraw.Draw(Image.new("L", (1, 1)))
    space = tmp.textlength(" ", font=f)
    widths = [tmp.textlength(tk, font=f) for tk in toks]
    maxw = W - 2 * 90
    lines, cur, cw = [], [], 0
    for i, wd in enumerate(widths):
        if cur and cw + space + wd > maxw:
            lines.append(cur)
            cur, cw = [], 0
        cw += (space if cur else 0) + wd
        cur.append(i)
    lines.append(cur)
    lh = 108
    ch = len(lines) * lh + 60
    layer = Image.new("RGBA", (W, ch), (0, 0, 0, 0))
    shadow = Image.new("L", (W, ch), 0)
    sd = ImageDraw.Draw(shadow)
    words_img = Image.new("RGBA", (W, ch), (0, 0, 0, 0))
    for li, idxs in enumerate(lines):
        lw = sum(widths[i] for i in idxs) + space * (len(idxs) - 1)
        x = (W - lw) / 2
        y = 30 + li * lh
        for i in idxs:
            w = group["words"][i]
            age = t - w["s"]
            if age < 0:
                x += widths[i] + space
                continue
            active = (i == len(group["words"]) - 1 or t < group["words"][i + 1]["s"]) and age < w["d"] + 0.15
            is_num = bool(re.search(r"\d", toks[i]))
            col = AMBER if (active or is_num) else WHITE
            sc = 0.72 + 0.28 * ease_out(age / 0.14)
            ww = Image.new("RGBA", (int(widths[i]) + 40, lh + 40), (0, 0, 0, 0))
            ImageDraw.Draw(ww).text((20, 10), toks[i], font=f, fill=col)
            if sc < 0.999:
                nw, nh = int(ww.width * sc), int(ww.height * sc)
                ww = ww.resize((nw, nh), Image.BILINEAR)
            cx = x + widths[i] / 2
            cy = y + lh / 2
            words_img.alpha_composite(ww, (int(cx - ww.width / 2), int(cy - ww.height / 2 + 6)))
            sd.text((x, y + 6), toks[i], font=f, fill=200)
            x += widths[i] + space
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    sh = Image.new("RGBA", (W, ch), (0, 0, 0, 0))
    sh.putalpha(shadow)
    layer.alpha_composite(sh)
    layer.alpha_composite(words_img)
    return layer


def draw_logo_layer(scale, alpha_bars=1.0, wipe=1.0, daily_a=1.0):
    """Animated wordmark (from content.json brand) on its own RGBA canvas, sized to the wordmark."""
    s = scale
    p1, p2 = wordmark_parts()
    f = font("Montserrat", "Black", int(30 * s))
    f2 = font("Montserrat", "Medium", int(30 * s))
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    w1 = tracked_len(probe, p1, f, int(3 * s))
    x2 = int(34 * s) + w1 + int(12 * s)
    total_w = x2 + tracked_len(probe, p2, f2, int(3 * s))
    lw = int(total_w + 8 * s)
    lh = int(60 * scale)
    im = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    bh = int(34 * s)
    b1 = int(bh * alpha_bars)
    b2 = int((bh - int(10 * s)) * alpha_bars)
    if b1 > 0:
        d.rounded_rectangle((0, bh - b1, int(12 * s), bh), radius=int(2 * s), fill=AMBER)
    if b2 > 0:
        d.rounded_rectangle((int(17 * s), bh - b2, int(23 * s), bh), radius=int(2 * s), fill=AMBER)
    tracked(d, (int(34 * s), int(1 * s)), p1, f, WHITE, int(3 * s))
    tl = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    tracked(ImageDraw.Draw(tl), (x2, int(1 * s)), p2, f2, AMBER, int(3 * s))
    if daily_a < 1:
        a = tl.getchannel("A").point(lambda v: int(v * daily_a))
        tl.putalpha(a)
    im.alpha_composite(tl)
    # wipe reveal of the text part
    if wipe < 1:
        mask = Image.new("L", (lw, lh), 0)
        ImageDraw.Draw(mask).rectangle((0, 0, int(int(30 * s) + (total_w - int(30 * s)) * wipe), lh), fill=255)
        im.putalpha(Image.composite(im.getchannel("A"), Image.new("L", (lw, lh), 0), mask))
    return im.crop((0, 0, int(total_w) + 4, lh)), int(total_w)


def with_alpha(im, a):
    if a >= 0.999:
        return im
    im = im.copy()
    im.putalpha(im.getchannel("A").point(lambda v: int(v * a)))
    return im


def intro_layer(t):
    """0..~2.2s: dark wash, wordmark builds, tagline, then lifts away."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out_p = ease_io((t - 1.75) / 0.45)              # 0 -> 1 exit
    wash = int(150 * (1 - out_p))
    layer.paste((8, 8, 9, wash), (0, 0, W, H))
    sc = 2.55 - 0.25 * ease_out(t / 0.6) + 0.08 * ease_io((t - 0.6) / 1.6)
    logo_im, lw = draw_logo_layer(sc, alpha_bars=0.55 + 0.45 * ease_out(t / 0.4),
                                  wipe=0.55 + 0.45 * ease_out(t / 0.45), daily_a=0.5 + 0.5 * ease_out(t / 0.5))
    logo_im = with_alpha(logo_im, 1 - out_p)
    ly = int(H * 0.44 - 40 * out_p)
    layer.alpha_composite(logo_im, ((W - lw) // 2, ly))
    d = ImageDraw.Draw(layer)
    # amber rule grows
    rp = ease_out((t - 0.3) / 0.5) * (1 - out_p)
    if rp > 0:
        rw = int(160 * rp)
        d.rectangle((W // 2 - rw, ly + 110, W // 2 + rw, ly + 115), fill=AMBER + (int(255 * (1 - out_p)),))
    ta = ease_out((t - 0.5) / 0.4) * (1 - out_p)
    if ta > 0:
        f = font("Montserrat", "Bold", 26)
        txt = f"US FREIGHT NEWS  ·  {DATE.upper()}"
        tw = tracked_len(d, txt, f, 5)
        tl = Image.new("RGBA", (W, 60), (0, 0, 0, 0))
        tracked(ImageDraw.Draw(tl), ((W - tw) / 2, 10), txt, f, STEEL_L, 5)
        layer.alpha_composite(with_alpha(tl, ta), (0, ly + 140 + int(14 * (1 - ta))))
    return layer


def outro_layer(t, t0, base_frame):
    """From t0: blurred footage, wordmark, CTA pill, source credit."""
    p = ease_io((t - t0) / 0.5)
    blur = base_frame.filter(ImageFilter.GaussianBlur(4 + 14 * p)).convert("RGBA")
    wash = Image.new("RGBA", (W, H), (8, 8, 9, int(185 * p)))
    blur.alpha_composite(wash)
    frame = Image.blend(base_frame.convert("RGBA"), blur, p)

    def stag(delay):
        return ease_out((t - t0 - delay) / 0.45)

    a1 = stag(0.15)
    logo_im, lw = draw_logo_layer(2.2)
    frame.alpha_composite(with_alpha(logo_im, a1), ((W - lw) // 2, int(700 + 30 * (1 - a1))))
    d = ImageDraw.Draw(frame)
    a2 = stag(0.35)
    if a2 > 0:
        tl = Image.new("RGBA", (W, 160), (0, 0, 0, 0))
        td = ImageDraw.Draw(tl)
        f = font("Inter", "ExtraBold", 58)
        for i, ln in enumerate(["US trucking news,", "every day."]):
            tw = td.textlength(ln, font=f)
            td.text(((W - tw) / 2, i * 70), ln, font=f, fill=WHITE if i == 0 else AMBER)
        frame.alpha_composite(with_alpha(tl, a2), (0, int(830 + 30 * (1 - a2))))
    a3 = stag(0.6)
    if a3 > 0:
        pl = Image.new("RGBA", (W, 120), (0, 0, 0, 0))
        pd = ImageDraw.Draw(pl)
        fb = font("Montserrat", "ExtraBold", 38)
        t_ = f"FOLLOW  {CONTENT['brand']['handle'].upper()}"
        tw = pd.textlength(t_, font=fb)
        bw = tw + 100
        pd.rounded_rectangle(((W - bw) / 2, 10, (W + bw) / 2, 106), radius=48, fill=AMBER)
        pd.text(((W - tw) / 2, 36), t_, font=fb, fill=BLACK)
        sc = 0.9 + 0.1 * a3
        pl2 = pl.resize((int(W * sc), int(120 * sc)), Image.BILINEAR)
        frame.alpha_composite(with_alpha(pl2, a3), ((W - pl2.width) // 2, 1010))
    a4 = stag(0.85)
    if a4 > 0:
        f = font("Inter", "Medium", 26)
        txt = R.get("source_line") or f"Source: {R['source']}"
        tw = d.textlength(txt, font=f)
        sl = Image.new("RGBA", (W, 50), (0, 0, 0, 0))
        ImageDraw.Draw(sl).text(((W - tw) / 2, 8), txt, font=f, fill=STEEL_L)
        frame.alpha_composite(with_alpha(sl, a4), (0, 1180))
        # media credits are never drawn on the video: they live only at the bottom of the caption
    return frame.convert("RGB")


# ---------------- render ----------------
def render(clips, words, outro_t, out_video):
    shade = static_shade()
    lt = lower_third()
    groups = caption_groups(words, outro_t)
    top_logo, top_w = draw_logo_layer(0.85)
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow",
                            "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_video)],
                           stdin=subprocess.PIPE)
    readers = {}
    starts = [i * (SEG - XF) for i in range(NSEG)]
    LT_IN, LT_Y = VO_START + 0.15, 1300
    for fi in range(NF):
        t = fi / FPS
        active = [i for i in range(NSEG) if starts[i] - 1e-6 <= t < starts[i] + SEG]
        frames = []
        for i in active:
            if i not in readers:
                readers[i] = Reader(clips[i])
            img = readers[i].next()
            frames.append(zoom_frame(img, i, t - starts[i]))
        for i in list(readers):
            if i not in active:
                readers.pop(i).close()
        if len(frames) == 2:
            a = ease_io((t - starts[active[1]]) / XF)
            frame = Image.blend(frames[0], frames[1], a)
        else:
            frame = frames[0]
        frame = frame.convert("RGBA")
        frame.alpha_composite(shade)
        in_outro = t >= outro_t
        # top wordmark (after intro, before outro)
        ta = ease_out((t - 2.0) / 0.4) * (1 - ease_out((t - outro_t) / 0.3))
        if ta > 0:
            frame.alpha_composite(with_alpha(top_logo, ta), (64, 150))
        # lower third: amber bar drops, panel wipes right
        lp = ease_out((t - LT_IN) / 0.55)
        lo = ease_out((t - outro_t + 0.1) / 0.3)
        if lp > 0 and lo < 1:
            wv = int(lt.width * lp)
            if wv > 2:
                piece = with_alpha(lt.crop((0, 0, wv, lt.height)), 1 - lo)
                frame.alpha_composite(piece, (60 - int(40 * lo), LT_Y + int(20 * (1 - lp))))
        # kinetic captions
        if not in_outro:
            g = next((g for g in groups if g["start"] <= t < g["end"]), None)
            if g:
                cl = caption_layer(g, t)
                frame.alpha_composite(cl, (0, 1010 - cl.height // 2))
        if t < 2.25:
            frame.alpha_composite(intro_layer(t))
        frame = frame.convert("RGB")
        if in_outro:
            frame = outro_layer(t, outro_t, frame)
        enc.stdin.write(frame.tobytes())
        if fi % 90 == 0:
            print(f"  frame {fi}/{NF}", flush=True)
    for r in readers.values():
        r.close()
    enc.stdin.close()
    enc.wait()


# The complete list of audio layers in a reel besides the voiceover. verify.py fails the reel if anything here (or
# any cached file) is a whoosh/swoosh/transition effect: clip changes are carried by the music alone.
AUDIO_BEDS = ("music.wav", "impact.wav")


def mix_audio(voice, out_video, final, outro_t):
    """Voice + music bed + intro impact. No transition sound effects (no whooshes) by default.
    Ducking is slow and gentle so the bed doesn't pump in the pauses between lines."""
    inputs = ["-i", str(out_video), "-i", str(voice)]
    for bed in AUDIO_BEDS:
        inputs += ["-i", str(CACHE / bed)]
    vd = int(VO_START * 1000)
    fc = [f"[1:a]aresample=44100,aformat=channel_layouts=stereo,highpass=f=70,"
          f"acompressor=threshold=-18dB:ratio=3:attack=5:release=120,equalizer=f=3000:t=q:w=1:g=2,"
          f"adelay={vd}|{vd},apad,volume=1.6[vo]",
          "[vo]asplit=2[vo1][vo2]",
          "[2:a]volume=0.55[mu]",
          "[mu][vo2]sidechaincompress=threshold=0.03:ratio=5:attack=120:release=1200:makeup=1[duck]",
          "[3:a]volume=0.55[imp]",
          f"[vo1][duck][imp]amix=inputs=3:normalize=0:duration=longest,"
          f"atrim=0:{DUR},afade=t=out:st={DUR - 1.2}:d=1.2,loudnorm=I=-14:TP=-1.5:LRA=11[a]"]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc),
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                    "-t", f"{DUR}", "-movflags", "+faststart", str(final)], check=True)


def write_caption(path, keys):
    """Caption: headline, body, hashtags, then the source and the media credits at the very end."""
    import media
    lines = [R.get("caption_title") or R["headline"], "", R["caption_body"], "",
             R.get("hashtags") or "#trucking #freight #truckers #logistics #supplychain #owneroperator", "",
             f"Source: {R['source']}, \"{R['source_title']}\" ({R['source_url']})", ""]
    # media credits: bottom of the caption only (never on the video)
    lines += media.caption_credits(keys, extra=["Music: original composition (royalty-free)",
                                                "Voice: synthetic (Microsoft Edge TTS)"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if path.parent == PREVIEW:
        media.save_post_media(path.name, keys)
    print("saved", path.name)


def main(test=False):
    voice, words, outro_t = voiceover()
    outro_t = min(max(outro_t - 0.15, DUR - 6.0), DUR - 3.0)
    print(f"  outro at {outro_t:.2f}s")
    clips, credit_keys = prep_clips(test)
    vid = TMP / "video_only.mp4"
    render(clips, words, outro_t, vid)
    final = (CACHE / "_test" / "reel_test.mp4") if test else (PREVIEW / R.get("out_name", "reel_reefer_capacity.mp4"))
    final.parent.mkdir(exist_ok=True)
    mix_audio(voice, vid, final, outro_t)
    print("saved", final)
    if not test:
        write_caption(PREVIEW / "reel_caption.txt", credit_keys)


if __name__ == "__main__":
    main(test="--test" in sys.argv)
