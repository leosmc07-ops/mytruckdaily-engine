"""Synthesize an original, royalty-free 30s news bed (A minor, 100 BPM) + intro impact hit. No samples, no transition whooshes."""
import numpy as np, wave, subprocess, sys
from common import CACHE

SR = 44100
BPM = 100
BEAT = 60 / BPM
BAR = 4 * BEAT
DUR = 31.0
rng = np.random.default_rng(7)


def t_arr(d):
    return np.arange(int(d * SR)) / SR


def midi(n):
    return 440 * 2 ** ((n - 69) / 12)


def saw(f, d, harmonics=10):
    t = t_arr(d)
    out = np.zeros_like(t)
    for k in range(1, harmonics + 1):
        out += np.sin(2 * np.pi * f * k * t) / k * (0.85 ** k)
    return out


def env(n, a, r):
    e = np.ones(n)
    a, r = int(a * SR), int(r * SR)
    e[:a] = np.linspace(0, 1, a)
    e[-r:] *= np.linspace(1, 0, r)
    return e


def add(buf, sig, at):
    i = int(at * SR)
    j = min(len(buf), i + len(sig))
    if j > i:
        buf[i:j] += sig[: j - i]


def lowpass(x, cutoff):
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.zeros_like(x)
    acc = 0.0
    # vectorised enough for 30s via chunked python loop on reduced work
    for i in range(len(x)):
        acc = (1 - a) * x[i] + a * acc
        y[i] = acc
    return y


def main(out_music, out_impact):
    n = int(DUR * SR)
    pad, bass, drums, arp = (np.zeros(n) for _ in range(4))
    # Am - F - C - G  (voicings, MIDI)
    chords = [[57, 60, 64, 69], [53, 57, 60, 65], [48, 55, 60, 64], [55, 59, 62, 67]]
    roots = [45, 41, 48, 43]
    bars = int(DUR / BAR) + 1
    for b in range(bars):
        ci = b % 4
        t0 = b * BAR
        # pad: detuned saws, slow attack
        for note in chords[ci]:
            for det in (-0.08, 0.08):
                s_ = saw(midi(note + det), BAR + 0.4, 8) * 0.05
                add(pad, s_ * env(len(s_), 0.35, 0.5), t0)
        # bass: 8th-note pulse on root
        for k in range(8):
            d = BEAT / 2 * 0.9
            tt = t_arr(d)
            s_ = (np.sin(2 * np.pi * midi(roots[ci]) * tt) + 0.3 * np.sin(4 * np.pi * midi(roots[ci]) * tt))
            s_ *= np.exp(-tt * 5) * 0.32
            add(bass, s_ * env(len(s_), 0.005, 0.03), t0 + k * BEAT / 2)
        # arp: 16th plucks of chord tones (one octave up), from bar 2
        if b >= 1:
            seq = [0, 2, 1, 3, 2, 1, 3, 2]
            for k in range(16):
                note = chords[ci][seq[k % 8]] + 12
                tt = t_arr(0.35)
                s_ = (np.sin(2 * np.pi * midi(note) * tt) + 0.25 * np.sin(4 * np.pi * midi(note) * tt)) * np.exp(-tt * 14) * 0.07
                add(arp, s_, t0 + k * BEAT / 4)
        # drums from bar 1 (after intro)
        if b >= 1:
            for k in range(4):
                tb = t0 + k * BEAT
                tt = t_arr(0.4)
                kick = np.sin(2 * np.pi * (45 + 90 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 9) * 0.7
                if k in (0, 2):
                    add(drums, kick, tb)
                if k in (1, 3):
                    nz = rng.standard_normal(int(0.18 * SR))
                    tn = t_arr(0.18)
                    clap = nz * np.exp(-tn * 22) * 0.16
                    add(drums, clap, tb)
                for h in (0, 0.5):
                    nz = rng.standard_normal(int(0.05 * SR))
                    hat = np.diff(nz, prepend=0) * np.exp(-t_arr(0.05) * 70) * (0.05 if h else 0.035)
                    add(drums, hat, tb + h * BEAT)
    # sidechain pump on pad/arp keyed to beats
    tt = t_arr(DUR)
    phase = (tt % BEAT) / BEAT
    pump = 0.55 + 0.45 * np.clip(phase * 3, 0, 1)
    pump[tt < BAR] = 1.0
    mix = pad * pump + arp * pump * 0.9 + bass + drums
    # intro filter sweep feel: fade drums/arp handled by bar gating; master fades
    mix *= env(len(mix), 1.2, 2.5)
    mix /= np.max(np.abs(mix)) + 1e-9
    mix *= 0.89
    # stereo widen with tiny delay
    d = int(0.012 * SR)
    left = mix
    right = np.concatenate([np.zeros(d), mix[:-d]]) * 0.96 + mix * 0.04
    stereo = np.stack([left, right], axis=1)
    write_wav(out_music, stereo)

    # impact: sub drop + noise tail 1.5s
    tt = t_arr(1.5)
    boom = np.sin(2 * np.pi * (38 + 60 * np.exp(-tt * 8)) * tt) * np.exp(-tt * 2.5)
    tail = rng.standard_normal(len(tt)) * np.exp(-tt * 6) * 0.15
    tail = np.convolve(tail, np.ones(30) / 30, "same")
    im = boom + tail
    im /= np.max(np.abs(im)) + 1e-9
    write_wav(out_impact, np.stack([im * 0.8, im * 0.8], 1))


def write_wav(path, stereo):
    data = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


if __name__ == "__main__":
    main(CACHE / "music_raw.wav", CACHE / "impact.wav")
    # polish: gentle low-pass + room reverb via ffmpeg
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(CACHE / "music_raw.wav"), "-af",
                    "lowpass=f=9000,aecho=0.8:0.6:60|110:0.18|0.12,acompressor=threshold=-14dB:ratio=3,alimiter=limit=0.9",
                    str(CACHE / "music.wav")], check=True)
    print("music ok")
