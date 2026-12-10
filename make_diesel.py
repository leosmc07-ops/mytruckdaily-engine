"""Diesel price carousel: 4 slides 1080x1350 from the EIA weekly retail diesel API (+2 styles of slide 1)."""
import sys, json, datetime as dt
import requests
from PIL import Image, ImageDraw
from common import *
import make_news as base
from make_news import Canvas, s, W, H, M, label, chip, footer, top_bar, photo_bg, load_photo

TOTAL = 4
SRC = "Source: U.S. EIA, weekly retail on-highway diesel"
REGIONS = [("R10", "East Coast"), ("R20", "Midwest"), ("R30", "Gulf Coast"),
           ("R40", "Rocky Mountain"), ("R50", "West Coast"), ("SCA", "California")]


# ---------------- data ----------------
XLS_URL = "https://www.eia.gov/petroleum/gasdiesel/xls/psw18vwall.xls"   # public, no key


def load_data(test=False):
    """Weekly retail on-highway diesel (US + PADD regions) from EIA's public gasdiesel workbook."""
    import xlrd
    path = CACHE / "eia_psw18vwall.xls"
    if test and path.exists():
        pass
    else:
        r = requests.get(XLS_URL, headers=UA, timeout=60)
        r.raise_for_status()
        path.write_bytes(r.content)
    sh = xlrd.open_workbook(str(path)).sheet_by_name("Data 1")
    keys = sh.row_values(1)
    col = {k.replace("EMD_EPD2D_PTE_", "").replace("_DPG", ""): i for i, k in enumerate(keys) if k.startswith("EMD_")}
    rows = []
    for r in range(3, sh.nrows):
        v = sh.row_values(r)
        if not isinstance(v[0], float):
            continue
        d = xlrd.xldate.xldate_as_datetime(v[0], 0).date().isoformat()
        rows.append((d, v))
    def series(code, n):
        out = [(d, float(v[col[code]])) for d, v in rows if v[col[code]] not in ("", None)]
        return out[-n:]
    data = {"us": series("NUS", 110), "regions": {name: series(code, 2) for code, name in REGIONS},
            "source_file": XLS_URL}
    (CACHE / "eia_diesel.json").write_text(json.dumps(data, indent=1))
    return data


def fmt_date(iso, style="%b %d, %Y"):
    return dt.date.fromisoformat(iso).strftime(style).upper().replace(" 0", " ")


def stats(data):
    us = data["us"]
    last_d, last = us[-1]
    prev = us[-2][1]
    yr = next((v for d, v in reversed(us) if (dt.date.fromisoformat(last_d) - dt.date.fromisoformat(d)).days >= 364), us[0][1])
    win = us[-52:]
    hi = max(win, key=lambda r: r[1])
    lo = min(win, key=lambda r: r[1])
    wchg = last - prev
    # largest weekly move in the same direction since when?
    since = None
    for i in range(len(us) - 2, 0, -1):
        d = us[i][1] - us[i - 1][1]
        if (wchg < 0 and d <= wchg) or (wchg > 0 and d >= wchg):
            since = us[i][0]
            break
    return dict(date=last_d, last=last, wchg=wchg, ychg=last - yr, hi=hi, lo=lo, since=since, win=win)


def cents(v):
    """Unsigned change: 24.2¢ under a dollar, $1.86 from a dollar up."""
    return f"${abs(v):.2f}" if abs(v) >= 1 else f"{abs(v) * 100:.1f}¢"


# ---------------- chart primitives ----------------
def nice_ticks(lo, hi, n=5):
    import math
    span = hi - lo
    step = 10 ** math.floor(math.log10(span / n))
    for m in (1, 2, 2.5, 5, 10):
        if span / (step * m) <= n:
            step *= m
            break
    # first tick at/below lo, last tick at/above hi, so the whole series stays inside the chart box
    k0, k1 = math.floor(lo / step + 1e-9), math.ceil(hi / step - 1e-9)
    return [round(k * step, 4) for k in range(k0, k1 + 1)]


def line_chart(c, series, box, show_axes=True, fill=True, labels=True, width=5):
    x0, y0, x1, y1 = box
    vals = [v for _, v in series]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.12 or 0.1
    ticks = nice_ticks(lo - pad, hi + pad)
    vmin, vmax = ticks[0], ticks[-1]
    X = lambda i: x0 + (x1 - x0) * i / (len(series) - 1)
    Y = lambda v: y1 - (y1 - y0) * (v - vmin) / (vmax - vmin)
    fy = font("Inter", "Medium", s(22))
    if show_axes:
        for t in ticks:
            yy = Y(t)
            c.d.line((x0, yy, x1, yy), fill=(255, 255, 255, 28), width=s(1.5))
            lab = f"${t:.2f}"
            c.text((x1 + s(14), yy - s(13)), lab, fy, STEEL)
        # month labels (quarter starts + first point); drop any label that would collide with its neighbour
        seen, marks = set(), []
        for i, (d, _) in enumerate(series):
            dd = dt.date.fromisoformat(d)
            key = (dd.year, dd.month)
            if key in seen or dd.day > 7 or dd.month % 3 != 1 and i != 0:
                seen.add(key)
                continue
            seen.add(key)
            lab = dd.strftime("%b").upper() + (f" '{dd.strftime('%y')}" if dd.month == 1 or i == 0 else "")
            tw = c.d.textlength(lab, font=fy)
            marks.append((i, lab, min(max(X(i) - tw / 2, x0), x1 - tw), tw))
        if len(marks) > 1 and marks[0][0] == 0 and marks[0][2] + marks[0][3] + s(24) > marks[1][2]:
            marks.pop(0)                      # first-point label crowds the next quarter label: keep the quarter
        right = -1e9
        for i, lab, xx, tw in marks:
            if xx < right + s(24):
                continue
            c.text((xx, y1 + s(18)), lab, fy, STEEL)
            c.d.line((X(i), y1, X(i), y1 + s(8)), fill=(255, 255, 255, 60), width=s(1.5))
            right = xx + tw
    pts = [(X(i), Y(v)) for i, (_, v) in enumerate(series)]
    if fill:
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        mask = Image.new("L", (W, H), 0)
        ImageDraw.Draw(mask).polygon(pts + [(x1, y1), (x0, y1)], fill=255)
        grad = vgradient(W, int(y1 - min(p[1] for p in pts)) + 2, [(0, AMBER + (110,)), (1, AMBER + (0,))])
        layer.paste(grad, (0, int(min(p[1] for p in pts))))
        empty = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        c.paste(Image.composite(layer, empty, mask))
    c.d.line(pts, fill=AMBER, width=s(width), joint="curve")
    return pts, X, Y


def marker(c, x, y, r=9, fill=AMBER, ring=BLACK):
    c.d.ellipse((x - s(r + 4), y - s(r + 4), x + s(r + 4), y + s(r + 4)), fill=ring)
    c.d.ellipse((x - s(r), y - s(r), x + s(r), y + s(r)), fill=fill)


def change_pill(c, x, y, chg, suffix, size=26):
    down = chg < 0
    col = GREEN if down else RED
    f = font("Inter", "Bold", s(size))
    txt = f"{cents(chg)} {suffix}"
    tw = c.d.textlength(txt, font=f)
    h = s(size + 28)
    c.d.rounded_rectangle((x, y, x + tw + s(78), y + h), radius=h // 2, fill=col + (38,), outline=col + (140,), width=s(2))
    ax, ay = x + s(24), y + h / 2
    tri = [(ax, ay - s(9)), (ax + s(22), ay - s(9)), (ax + s(11), ay + s(9))] if down else \
          [(ax, ay + s(9)), (ax + s(22), ay + s(9)), (ax + s(11), ay - s(9))]
    c.d.polygon(tri, fill=col)
    c.text((x + s(58), y + (h - f.size) / 2 - s(3)), txt, f, WHITE)
    return tw + s(78), h


# ---------------- slides ----------------
def cover_a(st, photo):
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 170)), (0.3, (8, 8, 9, 90)), (0.55, (8, 8, 9, 200)), (1, (8, 8, 9, 252))]))
    top_bar(c, date="WEEK OF " + fmt_date(st["date"]))
    y = s(440)
    chip(c, M, y, "DIESEL WATCH")
    price = f"${st['last']:.3f}"
    size = s(230)
    while c.d.textlength(price, font=font("Inter", "Black", size)) + s(130) > W - 2 * M:
        size -= s(6)
    f = font("Inter", "Black", size)
    c.text((M - s(10), y + s(70)), price, f, WHITE)
    pb = c.boxes[-1][1]
    c.text((pb[2] + s(16), pb[3] - s(64)), "/gal", font("Inter", "SemiBold", s(44)), STEEL_L)
    c.text((M, pb[3] + s(26)), "U.S. average retail diesel", font("Inter", "Medium", s(34)), STEEL_L)
    py = pb[3] + s(100)
    w, _ = change_pill(c, M, py, st["wchg"], "vs. last week")
    change_pill(c, M + w + s(16), py, st["ychg"], "vs. 1 year")
    # 12-week sparkline
    sp = st["win"][-13:]
    ty = py + s(110)
    c.text((M, ty), "LAST 12 WEEKS", font("Montserrat", "Bold", s(18)), STEEL)
    pts, _, _ = line_chart(c, sp, (M, ty + s(50), W - M - s(14), H - s(170)), show_axes=False, fill=True, width=4)
    marker(c, *pts[-1], r=7)
    footer(c, 0, total=TOTAL, src_text="Source: U.S. EIA", ph=photo)
    return c


def cover_b(st):
    c = Canvas(Image.new("RGB", (W, H), BLACK))
    # faint engineering grid
    for gx in range(0, W, s(60)):
        c.d.line((gx, 0, gx, H), fill=(255, 255, 255, 9), width=1)
    for gy in range(0, H, s(60)):
        c.d.line((0, gy, W, gy), fill=(255, 255, 255, 9), width=1)
    top_bar(c, date="WEEK OF " + fmt_date(st["date"]))
    y = s(210)
    w = label(c, M, y, "DIESEL WATCH", AMBER, 22, 5)
    c.d.rectangle((M + w + s(18), y + s(4), M + w + s(20), y + s(22)), fill=STEEL)
    label(c, M + w + s(38), y, "EIA WEEKLY", STEEL, 22, 5)
    verb = "drops" if st["wchg"] < 0 else "jumps"
    head = f"Diesel {verb} {cents(st['wchg'])} in one week"
    hf, hl = fit_text(c.d, head, "Montserrat", "ExtraBold", W - 2 * M, 2, s(84), s(56))
    yb = c.lines(hl, hf, M, y + s(56), WHITE, 1.1, highlight={cents(st["wchg"]).lower()})
    if st["since"]:
        sub = f"Biggest weekly {'decline' if st['wchg'] < 0 else 'increase'} since {dt.date.fromisoformat(st['since']).strftime('%B %Y')}."
    else:
        sub = "U.S. average retail price, per gallon."
    c.text((M, yb + s(14)), sub, font("Inter", "Medium", s(32)), STEEL_L)
    # big price, right-aligned over the chart
    pf = font("Inter", "Black", s(150))
    price = f"${st['last']:.3f}"
    c.text((M - s(6), yb + s(90)), price, pf, AMBER)
    pb = c.boxes[-1][1]
    c.text((pb[2] + s(14), pb[3] - s(46)), "/gal", font("Inter", "SemiBold", s(36)), STEEL_L)
    # full-width area chart
    box = (M, pb[3] + s(90), W - M - s(110), H - s(200))
    pts, X, Y = line_chart(c, st["win"], box, show_axes=True)
    marker(c, *pts[-1])
    footer(c, 0, total=TOTAL, src_text="Source: U.S. EIA")
    return c


def chart_slide(st):
    c = Canvas(Image.new("RGB", (W, H), INK))
    top_bar(c, page=2, total=TOTAL)
    y = s(200)
    label(c, M, y, "52-WEEK TREND", AMBER, 22, 5)
    c.text((M, y + s(46)), "Diesel, U.S. average ($/gal)", font("Inter", "ExtraBold", s(56)), WHITE)
    # stat row
    sy = y + s(160)
    cols = [("LATEST", f"${st['last']:.3f}", fmt_date(st["date"], "%b %d")),
            ("52-WK HIGH", f"${st['hi'][1]:.3f}", fmt_date(st["hi"][0], "%b %d, %Y")),
            ("52-WK LOW", f"${st['lo'][1]:.3f}", fmt_date(st["lo"][0], "%b %d, %Y"))]
    cw = (W - 2 * M) / 3
    for i, (k, v, d) in enumerate(cols):
        x = M + i * cw
        if i:
            c.d.line((x - s(20), sy, x - s(20), sy + s(130)), fill=(255, 255, 255, 40), width=s(2))
        c.text((x, sy), k, font("Montserrat", "Bold", s(18)), STEEL)
        c.text((x, sy + s(32)), v, font("Inter", "ExtraBold", s(52)), AMBER if i == 0 else WHITE)
        c.text((x, sy + s(100)), d, font("Inter", "Medium", s(20)), STEEL)
    box = (M, sy + s(230), W - M - s(110), H - s(210))
    pts, X, Y = line_chart(c, st["win"], box)
    # direct labels: high, low, latest
    win = st["win"]
    for idx, txt in [(win.index(st["hi"]), "HIGH"), (win.index(st["lo"]), "LOW")]:
        px, py = pts[idx]
        marker(c, px, py, r=7, fill=WHITE, ring=INK)
        f = font("Montserrat", "Bold", s(18))
        tw = c.d.textlength(txt, font=f)
        ty = py - s(48) if txt == "HIGH" else py + s(20)
        c.text((min(max(px - tw / 2, M), box[2] - tw), ty), txt, f, WHITE)
    marker(c, *pts[-1])
    footer(c, 1, total=TOTAL, src_text=SRC)
    return c


def region_slide(st, data):
    c = Canvas(Image.new("RGB", (W, H), INK))
    top_bar(c, page=3, total=TOTAL)
    y = s(200)
    label(c, M, y, "BY REGION", AMBER, 22, 5)
    c.text((M, y + s(46)), "Where diesel costs most", font("Inter", "ExtraBold", s(56)), WHITE)
    c.text((M, y + s(124)), f"Retail $/gal, week of {dt.date.fromisoformat(st['date']).strftime('%b %d')}",
           font("Inter", "Medium", s(28)), STEEL_L)
    rows = sorted([(n, v[-1][1], (v[-1][1] - v[-2][1]) if len(v) > 1 else None) for n, v in data["regions"].items()],
                  key=lambda r: -r[1])
    rows.insert(next((i for i, r in enumerate(rows) if r[1] < st["last"]), len(rows)), ("U.S. average", st["last"], st["wchg"]))
    top = y + s(250)
    bottom = H - s(200)
    rh = (bottom - top) / len(rows)
    vmax = max(r[1] for r in rows)
    vmin = 0.0
    bx0, bx1 = M, W - M - s(200)
    fn = font("Inter", "SemiBold", s(28))
    fv = font("Inter", "ExtraBold", s(34))
    fc = font("Inter", "Medium", s(20))
    for i, (name, v, ch) in enumerate(rows):
        ry = top + i * rh
        us = name == "U.S. average"
        c.text((bx0, ry), name, fn, WHITE if not us else STEEL_L)
        by = ry + s(46)
        bw = (bx1 - bx0) * (v - vmin) / (vmax - vmin)
        c.d.rounded_rectangle((bx0, by, bx0 + s(4) + bw, by + s(30)), radius=s(4), fill=STEEL if us else AMBER)
        c.text((bx0 + bw + s(22), by - s(4)), f"${v:.3f}", fv, WHITE)
        if ch is not None:
            arrow = "▼" if ch < 0 else "▲"
            col = GREEN if ch < 0 else RED
            vt = c.d.textlength(f"${v:.3f}", font=fv)
            c.text((bx0 + bw + s(30) + vt, by + s(6)), f"{arrow} {cents(ch)}", fc, col)
    c.text((M, bottom + s(4)), "Arrows: change vs. last week.",
           font("Inter", "Regular", s(20)), STEEL)
    footer(c, 2, total=TOTAL, src_text=SRC)
    return c


def takeaway_slide(st, photo):
    c = Canvas(photo_bg(photo))
    c.paste(vgradient(W, H, [(0, (8, 8, 9, 225)), (1, (8, 8, 9, 250))]))
    top_bar(c, page=4, total=TOTAL)
    y = s(220)
    label(c, M, y, "WHAT IT MEANS", AMBER, 22, 5)
    c.text((M, y + s(46)), "For your fleet", font("Inter", "Black", s(84)), WHITE)
    down = st["wchg"] < 0
    pts = [
        ("Fuel surcharges", f"Most surcharge tables follow this EIA number, so next week's FSC resets {'lower' if down else 'higher'}."),
        ("Year over year", f"Diesel is {cents(st['ychg'])} {'cheaper' if st['ychg'] < 0 else 'pricier'} than a year ago at ${st['last']:.3f}/gal."),
        ("Owner-operators", "Cheaper pumps help margins, but surcharge pay falls too. Your net depends on your FSC terms." if down else
                            "Pump costs rise now, surcharges catch up a week later. Watch cash flow and fuel-card discounts."),
    ]
    yy = y + s(200)
    bf = font("Inter", "Medium", s(32))
    for i, (k, v) in enumerate(pts):
        c.text((M, yy), f"0{i + 1}", font("Inter", "Black", s(40)), AMBER)
        c.text((M + s(90), yy + s(4)), k, font("Inter", "Bold", s(36)), WHITE)
        lines = balance(c.d, v, bf, W - 2 * M - s(90))
        yy = c.lines(lines, bf, M + s(90), yy + s(60), STEEL_L, 1.36) + s(44)
    fb = font("Montserrat", "ExtraBold", s(28))
    t = f"FOLLOW  {CONTENT['brand']['handle'].upper()}  FOR WEEKLY DIESEL"
    tw = c.d.textlength(t, font=fb)
    by = H - s(260)
    c.d.rounded_rectangle((M, by, M + tw + s(70), by + s(84)), radius=s(42), fill=AMBER)
    c.text((M + s(35), by + s(26)), t, fb, BLACK)
    footer(c, 3, total=TOTAL, src_text=SRC, ph=photo)
    return c


def main(test=False):
    data = load_data(test)
    st = stats(data)
    print(f"  latest {st['date']}: ${st['last']:.3f} (w/w {st['wchg']*100:+.1f}c, y/y {st['ychg']*100:+.1f}c)")
    D = CONTENT["diesel"]
    p1 = load_photo(D["cover_photo"], "diesel:cover")
    p2 = load_photo(D["takeaway_photo"], "diesel:takeaway")
    print("  cover:", p1["credit"], "| takeaway:", p2["credit"])
    out = CACHE / "_test" if test else PREVIEW
    out.mkdir(exist_ok=True)
    cover_a(st, p1).save(out / "diesel_01_cover_styleA.png")
    cover_b(st).save(out / "diesel_01_cover_styleB.png")
    chart_slide(st).save(out / "diesel_02_trend.png")
    region_slide(st, data).save(out / "diesel_03_regions.png")
    takeaway_slide(st, p2).save(out / "diesel_04_takeaway.png")
    write_caption(out / "diesel_caption.txt", st)


def write_caption(path, st):
    import media
    d = dt.date.fromisoformat(st["date"]).strftime("%b %d, %Y")
    lines = [f"Diesel this week: ${st['last']:.3f}/gal", "",
             f"The U.S. average retail diesel price {'fell' if st['wchg'] < 0 else 'rose'} {cents(st['wchg'])} to "
             f"${st['last']:.3f}/gal (week of {d}), {cents(st['ychg'])} {'below' if st['ychg'] < 0 else 'above'} a year ago. "
             "Swipe for the 52-week trend and regional prices.", "",
             "#diesel #fuelprices #trucking #freight #owneroperator #truckers", "",
             f"Source: U.S. Energy Information Administration, weekly retail on-highway diesel prices ({XLS_URL})", ""]
    keys = ["diesel:cover", "diesel:takeaway"]
    lines += media.caption_credits(keys)          # media credits: bottom of the caption only
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if path.parent == PREVIEW:
        media.save_post_media(path.name, keys)
    print("saved", path.name)


if __name__ == "__main__":
    main(test="--test" in sys.argv)
