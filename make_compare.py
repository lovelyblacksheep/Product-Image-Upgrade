"""Build the test comparison for one run folder:
    output/compare.html, output/compare_brown.png, output/compare_grey.png

Each coat photo is shown beside every result for that coat, with zoomed crops
of collar/hood, chest, pockets, cuffs and hem (regions in crops.json, as
fractions, so they work at every output size). If <run>/judgments.json exists,
each result shows its pass/fail marks and the page shows the pass rate per
output size. Restored-patch images (<run>/restored) are shown before/after.
Works offline: only relative links to local files.

    python make_compare.py --run output/run3
"""
import argparse
import html
import json
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
CROP_DIR = OUT / "crops"
CFG = json.loads((ROOT / "crops.json").read_text(encoding="utf-8"))
REGIONS = CFG["regions"]
CRITERIA = ["shape", "color", "length", "pockets", "hood", "badge/patch", "added details"]
METHOD_LABEL = {
    "flux3_pup_frontonly": "flux3, upsampler ON, mannequin + front",
    "flux3_pup": "flux3, upsampler ON, + close-ups",
    "flux3_nopup": "flux3, upsampler OFF, + close-ups",
    "flux2": "flux2, + close-ups",
}


def crop(im, boxes, height=260):
    W, H = im.size
    tiles = []
    for l, t, r, b in boxes:
        c = im.crop((round(l * W), round(t * H), round(r * W), round(b * H)))
        tiles.append(c.resize((max(1, round(c.width * height / c.height)), height), Image.LANCZOS))
    out = Image.new("RGB", (sum(t.width for t in tiles) + 6 * (len(tiles) - 1), height), "white")
    x = 0
    for t in tiles:
        out.paste(t, (x, 0))
        x += t.width + 6
    return out


def rel(p):
    return html.escape("../" + Path(p).resolve().relative_to(ROOT).as_posix(), quote=True)


def key(d):
    return Path(d["output"]["path"]).as_posix()


def size_of(d):
    w, h = d["output"]["size"]
    return f"{w}x{h}"


def verdict_text(j):
    if not j:
        return ""
    marks = ", ".join(f"{c}: {'PASS' if j.get(c) == 'pass' else 'FAIL'}" for c in CRITERIA)
    return marks


def build_rows(coat, items, judg):
    photo = ROOT / items[0]["inputs"][1]["path"]
    sources = [(f"Coat photo ({photo.name})", photo, CFG["photo"][coat], None)]
    for d in items:
        label = f"{METHOD_LABEL.get(d['method'], d['method'])} | {size_of(d)} | seed {d['seed']}"
        sources.append((label, ROOT / d["output"]["path"], CFG["results"], judg.get(key(d))))
    (CROP_DIR / coat).mkdir(parents=True, exist_ok=True)
    rows = []
    for i, (label, path, boxes, j) in enumerate(sources):
        with Image.open(path) as im:
            im = im.convert("RGB")
            crops = {}
            for r in REGIONS:
                p = CROP_DIR / coat / f"{i:02d}_{r.replace('/', '-')}.jpg"
                crop(im, boxes[r]).save(p, quality=92)
                crops[r] = p
        rows.append((label, path, crops, j))
    return rows


def sheet(coat, rows, path):
    font, small = ImageFont.load_default(size=22), ImageFont.load_default(size=18)
    thumb_h, pad, label_h = 260, 12, 58
    imgs = []
    for label, full, crops, j in rows:
        with Image.open(full) as im:
            im = im.convert("RGB")
            t = im.resize((round(im.width * thumb_h / im.height), thumb_h), Image.LANCZOS)
        imgs.append((label, t, [Image.open(crops[r]) for r in REGIONS], j))
    col_w = [max(t.width for _, t, _, _ in imgs)] + \
        [max(c[i].width for _, _, c, _ in imgs) for i in range(len(REGIONS))]
    W = sum(col_w) + pad * (len(col_w) + 1)
    H = 84 + len(imgs) * (thumb_h + label_h + pad) + pad
    s = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(s)
    d.text((pad, 12), f"{coat}: coat photo vs results. Crops are fixed regions (crops.json).", fill="black", font=font)
    x = pad
    for i, name in enumerate(["full image"] + REGIONS):
        d.text((x, 54), name, fill=(90, 90, 90), font=small)
        x += col_w[i] + pad
    y = 84
    for k, (label, t, cs, j) in enumerate(imgs):
        d.text((pad, y), label, fill=(160, 0, 0) if k == 0 else "black", font=font)
        if j:
            x = pad
            for c in CRITERIA:
                ok = j.get(c) == "pass"
                txt = f"{c} {'PASS' if ok else 'FAIL'}   "
                d.text((x, y + 28), txt, fill=(0, 120, 0) if ok else (200, 0, 0), font=small)
                x += d.textlength(txt, font=small)
        y += label_h - 4
        x = pad
        for i, im in enumerate([t] + cs):
            s.paste(im, (x, y))
            x += col_w[i] + pad
        y += thumb_h + pad + 4
        d.line([(pad, y - pad // 2), (W - pad, y - pad // 2)], fill=(220, 220, 220), width=2)
    s.save(path, optimize=True)


def pass_table(results, judg):
    by = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    full = defaultdict(lambda: [0, 0])
    for d in results:
        j = judg.get(key(d))
        if not j:
            continue
        sz = size_of(d)
        allp = True
        for c in CRITERIA:
            ok = j.get(c) == "pass"
            by[sz][c][0] += ok
            by[sz][c][1] += 1
            allp &= ok
        full[sz][0] += allp
        full[sz][1] += 1
    if not by:
        return ""
    sizes = sorted(by)
    head = "<tr><th>criterion</th>" + "".join(f"<th>{s}</th>" for s in sizes) + "</tr>"
    rows = "".join("<tr><td>" + c + "</td>" + "".join(
        f"<td>{by[s][c][0]}/{by[s][c][1]} ({100 * by[s][c][0] / by[s][c][1]:.0f}%)</td>" for s in sizes) + "</tr>"
        for c in CRITERIA)
    rows += "<tr><td><b>all 7 pass</b></td>" + "".join(
        f"<td><b>{full[s][0]}/{full[s][1]} ({100 * full[s][0] / full[s][1]:.0f}%)</b></td>" for s in sizes) + "</tr>"
    return f"<section><h2>Pass rate per output size</h2><table>{head}{rows}</table></section>"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=str(OUT / "run3"))
    args = ap.parse_args()
    run = Path(args.run)
    judg_path = run / "judgments.json"
    judg = json.loads(judg_path.read_text(encoding="utf-8")) if judg_path.exists() else {}
    prompt_notes = judg.pop("_prompt_notes", {})

    groups, results = defaultdict(list), []
    for j in sorted(run.glob("*/*/*.json")):
        if j.parts[-3] in ("restored",):
            continue
        d = json.loads(j.read_text(encoding="utf-8"))
        groups[d["coat"]].append(d)
        results.append(d)

    parts = [pass_table(results, judg)]
    for coat, items in sorted(groups.items()):
        items.sort(key=lambda d: (d["output"]["size"][0], d["seed"]))
        rows = build_rows(coat, items, judg)
        sheet(coat, rows, OUT / f"compare_{coat.split('_')[0]}.png")
        head = "<tr><th>image</th>" + "".join(f"<th>{r}</th>" for r in REGIONS) + "</tr>"
        trs = []
        for k, (label, full, crops, j) in enumerate(rows):
            cls = ' class="photo"' if k == 0 else ""
            marks = ""
            if j:
                marks = "<div class=marks>" + " ".join(
                    f'<span class="{"p" if j.get(c) == "pass" else "f"}">{c}</span>' for c in CRITERIA) + "</div>"
                if j.get("notes"):
                    marks += f"<div class=notes>{html.escape(j['notes'])}</div>"
            cells = "".join(f'<td><a href="{rel(crops[r])}"><img class="crop" src="{rel(crops[r])}"></a></td>'
                            for r in REGIONS)
            trs.append(f'<tr{cls}><td><div class="lab">{html.escape(label)}</div>{marks}'
                       f'<a href="{rel(full)}"><img class="full" src="{rel(full)}"></a></td>{cells}</tr>')
        rewritten = {}
        for d in items:
            if d.get("rewritten_prompt"):
                rewritten.setdefault(d["rewritten_prompt"], []).append(f"{size_of(d)} s{d['seed']}")
        notes = prompt_notes.get(coat, [])
        pr = "".join(f"<details><summary>Upsampler rewritten prompt ({', '.join(v)})</summary>"
                     f"<p>{html.escape(t)}</p></details>" for t, v in rewritten.items())
        if notes:
            pr += "<p><b>Errors in the rewritten prompt(s):</b></p><ul>" + \
                "".join(f"<li>{html.escape(n)}</li>" for n in notes) + "</ul>"
        parts.append(f"<section><h2>{html.escape(coat)} (pose {html.escape(items[0]['pose'])})</h2>"
                     f"<p class=muted>Prompt sent: {html.escape(items[0]['prompt_sent'])}</p>{pr}"
                     f"<table>{head}{''.join(trs)}</table></section>")

    restored = sorted((run / "restored").glob("*/*__restored.json"))
    if restored:
        rows = []
        for j in restored:
            d = json.loads(j.read_text(encoding="utf-8"))
            ba = j.with_name(j.stem + "__before_after.jpg")
            st = lambda part: "replaced" if d[part].get("replaced") else "skipped: " + d[part].get("skip", "")
            rows.append(f"<div class=rest><p><b>{html.escape(Path(d['source_image']).name)}</b> | patch {html.escape(st('patch'))}"
                        f" | label {html.escape(st('label'))}</p>"
                        + (f'<a href="{rel(ba)}"><img class="ba" src="{rel(ba)}"></a>' if ba.exists() else "")
                        + f'<div class=row><figure><a href="{rel(ROOT / d["source_image"])}"><img class="full" '
                        f'src="{rel(ROOT / d["source_image"])}"></a><figcaption>before (kept)</figcaption></figure>'
                        f'<figure><a href="{rel(ROOT / d["restored"])}"><img class="full" src="{rel(ROOT / d["restored"])}">'
                        f"</a><figcaption>after restore_patch.py</figcaption></figure></div></div>")
        parts.append("<section><h2>Real patch and label restored (restore_patch.py)</h2>"
                     "<p>Before/after crops: left of each pair is before, right is after.</p>" + "".join(rows) + "</section>")

    mann = OUT / "smooth_mannequins"
    if mann.is_dir():
        figs = [f'<figure><img class="full" src="{rel(ROOT / "input/mannequins/front_01.jpg")}"><figcaption>original front_01</figcaption></figure>']
        for j in sorted(mann.glob("*.json")):
            d = json.loads(j.read_text(encoding="utf-8"))
            figs.append(f'<figure><img class="full" src="{rel(ROOT / d["output"]["path"])}">'
                        f'<figcaption>smooth, seed {d["seed"]}</figcaption></figure>')
        parts.append("<section><h2>Smooth mannequins</h2><p>Seed 3 was copied to input/mannequins/front_smooth_01.png "
                     "and used for every result above.</p><div class=row>" + "".join(figs) + "</div></section>")

    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Coat test comparison</title>
<style>
body{{font:14px system-ui,sans-serif;margin:16px;background:#f4f4f4;color:#222}}
section{{background:#fff;padding:12px 16px;margin:0 0 20px;border-radius:6px}}
table{{border-collapse:collapse}} td,th{{border-top:1px solid #ddd;padding:6px;vertical-align:top;text-align:left}}
tr.photo td{{background:#fff4f4}} .lab{{font-weight:600;margin-bottom:4px;max-width:300px}}
.marks span{{display:inline-block;margin:0 4px 4px 0;padding:1px 6px;border-radius:3px;font-size:12px;color:#fff}}
.marks .p{{background:#2a7a2a}} .marks .f{{background:#c0392b}} .notes{{max-width:300px;font-size:12px;color:#444;margin-bottom:4px}}
img.full{{height:300px}} img.crop{{height:200px}} img.ba{{max-width:100%;height:220px}}
.row{{display:flex;gap:10px;flex-wrap:wrap}} figure{{margin:0;text-align:center}} .muted{{color:#666}}
details p{{white-space:pre-wrap;max-width:1100px}} .rest{{border-top:1px solid #ddd;padding-top:8px}}
</style></head><body><h1>Coat test comparison</h1>
<p>Coat photo first (pink row), then each result. Green = pass, red = fail. Click any image for full size.</p>
{''.join(parts) or '<p>No results yet.</p>'}
</body></html>"""
    (OUT / "compare.html").write_text(page, encoding="utf-8")
    print("wrote", OUT / "compare.html", "and", ", ".join(p.name for p in OUT.glob("compare_*.png")))


if __name__ == "__main__":
    main()
