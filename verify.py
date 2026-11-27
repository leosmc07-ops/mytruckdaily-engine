"""Check every output: image sizes, blank images, video duration/resolution/fps, black or frozen-blank frames,
and (reels) that the audio recipe has no transition sound effect / whoosh."""
import subprocess, json, sys, re
import numpy as np
from PIL import Image
from common import PREVIEW, CACHE, ROOT

SR = 48000
SFX = re.compile(r"whoosh|swoosh|swish|riser|transition_?sfx", re.I)


def audio_recipe_issues():
    """Deterministic no-whoosh check: the reel's declared audio layers, the cache and the music generator must
    contain no transition effect. (Audio heuristics can't tell a quiet whoosh from sibilants reliably.)"""
    import make_reel as r
    issues = [f"audio layer '{b}'" for b in r.AUDIO_BEDS if SFX.search(b)]
    issues += [f"cached file {p.relative_to(ROOT)}" for p in CACHE.rglob("*") if p.is_file() and SFX.search(p.name)]
    code = (ROOT / "make_music.py").read_text(encoding="utf-8")
    issues += ["make_music.py writes a whoosh file"] if re.search(r"write_wav\([^)]*(whoosh|swoosh)", code, re.I) else []
    return issues


def clip_changes():
    """Clip-change times of the reel (crossfade starts) plus the outro cut, from make_reel's timing constants."""
    import make_reel as r
    times = [i * (r.SEG - r.XF) for i in range(1, r.NSEG)]
    wp = CACHE / "reel" / "words.json"
    if wp.exists():
        words = json.loads(wp.read_text())
        follow = next((w["s"] for w in words if w["w"].lower().startswith("follow")), None)
        if follow:
            times.append(min(max(follow - 0.15, r.DUR - 6.0), r.DUR - 3.0))
    return times


def noise_band_db(path):
    """3-12 kHz energy (where whooshes live) in 20 ms frames, dB."""
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)
    hop, win = int(0.02 * SR), int(0.04 * SR)
    f = np.fft.rfftfreq(win, 1 / SR)
    band = (f >= 3000) & (f <= 12000)
    w = np.hanning(win)
    e = [np.sum(np.abs(np.fft.rfft(a[i:i + win] * w))[band] ** 2) for i in range(0, len(a) - win, hop)]
    return np.asarray(e), hop / SR


def caption_credit_issues(caption_path, keys):
    """Media credits must sit in a 'Credits:' block at the very bottom of the caption, and cover every medium used.
    Pixabay/CC0/PD: creator named. CC BY: title, author, license, license link and source URL all present."""
    import media
    cr = media.load_credits()
    text = caption_path.read_text(encoding="utf-8")
    head, sep, block = text.rpartition("\nCredits:\n")
    if not sep:
        return ["no 'Credits:' block"], {}
    issues = ["credits block is not at the bottom (hashtags/text after it)"] if "#" in block else []
    issues += ["media credit above the credits block"] if re.search(r"^(Footage|Photos?|Image credits)\s*:", head, re.M) else []
    mix = {}
    for k in keys:
        m = cr.get(k)
        if not m:
            issues.append(f"{k}: no credit record")
            continue
        cls = "Pixabay" if m.get("via") == "Pixabay" else ("CC BY" if media.is_cc_by(m) else m["license"])
        mix[cls] = mix.get(cls, 0) + 1
        need = [media.clean_author(m["author"])]
        if m.get("via") == "Pixabay":
            need.append("Pixabay")
        elif media.is_cc_by(m):
            need += [m["title"], m["license"], media.cc_license_url(m["license"]), m["source"]]
        missing = [n for n in need if n not in block]
        if missing:
            issues.append(f"{k} ({cls}) missing in caption credits: {missing}")
    return issues, mix


def clip_change_levels(path, times):
    """Informational: 3-12 kHz level (dB, relative to the reel's voiced median) in +-0.35 s around each clip change."""
    e, dt = noise_band_db(path)
    L = 10 * np.log10(e + 1e-12)
    ref = np.median(L[int(2.5 / dt):int(23.5 / dt)])
    return [(t, float(np.mean(L[int((t - 0.35) / dt):int((t + 0.35) / dt)]) - ref)) for t in times]


def main():
    ok = True
    for p in sorted(PREVIEW.glob("*.png")):
        im = Image.open(p)
        a = np.asarray(im.convert("L"), dtype=float)
        blank = a.std() < 8
        good = im.size == (1080, 1350) and not blank
        ok &= good
        print(f"{'OK ' if good else 'BAD'} {p.name}: {im.size[0]}x{im.size[1]} std={a.std():.1f}")

    for p in sorted(PREVIEW.glob("*.mp4")):
        info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration", "-of", "json", str(p)]))
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        a = [s for s in info["streams"] if s["codec_type"] == "audio"]
        dur = float(info["format"]["duration"])
        log = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(p), "-vf", "blackdetect=d=0.04:pix_th=0.08:pic_th=0.97",
                              "-af", "silencedetect=n=-45dB:d=1.5", "-f", "null", "-"], capture_output=True, text=True).stderr
        blacks = [l for l in log.splitlines() if "black_start" in l]
        silences = [l.split("]")[-1].strip() for l in log.splitlines() if "silence_start" in l]
        loud = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(p), "-af", "ebur128", "-f", "null", "-"],
                              capture_output=True, text=True).stderr
        li = [l.strip() for l in loud.splitlines() if l.strip().startswith("I:")][-1:]
        sfx = audio_recipe_issues()
        levels = clip_change_levels(p, clip_changes()) if a else []
        good = (v["width"], v["height"]) == (1080, 1920) and abs(dur - 30) < 0.1 and a and not blacks and not sfx
        ok &= bool(good)
        print(f"{'OK ' if good else 'BAD'} {p.name}: {v['width']}x{v['height']} {v['codec_name']} {v['r_frame_rate']}fps "
              f"{dur:.2f}s audio={a[0]['codec_name'] if a else None} black_segments={len(blacks)} "
              f"long_silences={silences} loudness={li}")
        print(f"     transition SFX in audio recipe: {', '.join(sfx) if sfx else 'none'} "
              f"(layers: voice + {' + '.join(__import__('make_reel').AUDIO_BEDS)})")
        print("     3-12 kHz level at clip changes vs voiced median: " +
              ", ".join(f"{t:.1f}s {d:+.1f}dB" for t, d in levels))

    # captions: media credits only at the bottom, every medium credited (CC BY with full attribution)
    import media
    used = json.loads(media.POST_MEDIA.read_text(encoding="utf-8")) if media.POST_MEDIA.exists() else {}
    for cap in sorted(PREVIEW.glob("*_caption.txt")):
        keys = used.get(cap.name)
        if keys is None:
            issues, mix = [f"no media record for {cap.name} (re-render it)"], {}
        else:
            issues, mix = caption_credit_issues(cap, keys)
        ok &= not issues
        mix_s = ", ".join(f"{n} {c}" for c, n in sorted(mix.items(), key=lambda x: x[0] != "Pixabay"))
        print(f"{'OK ' if not issues else 'BAD'} {cap.name}: credits at bottom, {len(keys or [])} media credited "
              f"({mix_s or 'none'})" + ("" if not issues else "\n     " + "\n     ".join(issues)))
    print("ALL CHECKS PASSED" if ok else "CHECKS FAILED")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
