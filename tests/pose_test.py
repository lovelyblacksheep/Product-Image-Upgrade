"""M1 vs M3 pose-change test (decides how the thumbnail is made).

    python tests/pose_test.py                       # input/catalog_test, all on-mannequin products (up to 10)
    python tests/pose_test.py --source input/coats --limit 1 --seeds 1 --poses front_hip   # small dry run

For each product folder (read-only): photos are sorted by plain code, labeled by the upsampler model
(view + on a mannequin or not); products whose front photo is NOT on a mannequin/person are left out.
The best front photo = the largest photo labeled front.

M1 DRESS:       image 1 = posed mannequin, image 2 = BiRefNet cutout of the front photo on white; prompt
                prompts/dress.txt without facts.
M3 CHANGE POSE: image 1 = the original store photo (not cut out), image 2 = posed mannequin;
                prompt prompts/change_pose.txt (word for word as given).
Both: FLUX 3 + prompt upsampler (run once per product/method/pose, reused for both seeds), output
1280x1664 (the thumbnail size), mannequins from prepared/mannequins.

Output: output/m1m3/<product>/<method>__<pose>__seed<N>.png + .json (finished ones are skipped, so a
stopped run resumes), output/m1m3/run.json, output/review.html (blind: method hidden, original beside
each image; key in output/m1m3/review_key.csv) and output/m1_vs_m3.png.
"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
import argparse
import csv
import html
import json
import random
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw, ImageFont, ImageOps

import cutout
import generate as g
from app import profiles as P

SIZE = (1280, 1664)
OUT = ROOT / "output" / "m1m3"
NOTES = {}
TAG = ""   # --tag dry -> output/m1m3_dry, review_dry.html, m1_vs_m3_dry.png (a dry run never touches the real files)
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def prepare_product(folder, model, processor, labels_cache):
    photos = [{"file": p.name, "name": p.name, "path": p, "sha256": P.sha256_bytes(p.read_bytes())}
              for p in sorted(folder.iterdir()) if p.suffix.lower() in IMG_EXT]
    sorted_ = P.sort_photos(photos)
    rows = []
    for ph in sorted_:
        if ph["status"] != "kept":
            rows.append({"name": ph["name"], "status": "skipped", "reason": ph["reason"]})
            continue
        lab = labels_cache.get(ph["sha256"])
        if lab is None:
            lab = P.label_photo(model, processor, P.open_rgb(ph["path"]))
            labels_cache[ph["sha256"]] = lab
        rows.append({"name": ph["name"], "status": "kept", "view": lab["view"], "on_body": lab.get("on_body"),
                     "w": ph["width"], "h": ph["height"], "label_seconds": lab["seconds"]})
    fronts = [r for r in rows if r["status"] == "kept" and r["view"] == "front"]
    best = max(fronts, key=lambda r: r["w"] * r["h"]) if fronts else None
    return rows, best


def label_font(size):
    for f in ("DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="input/catalog_test")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--seeds", default="1,2")
    ap.add_argument("--poses", default="front_hip,front_relaxed")
    ap.add_argument("--tag", default="")
    ap.add_argument("--products", default="", help="use exactly these folders, in this order (flat ones included)")
    ap.add_argument("--m1-only", default="", help="folders that get M1 only (e.g. flat photos)")
    ap.add_argument("--size", choices=["standard", "large"], default="large")
    ap.add_argument("--notes", default="", help="e.g. black_parka=low-resolution source")
    args = ap.parse_args()
    global OUT, TAG, SIZE, NOTES
    SIZE = (896, 1168) if args.size == "standard" else (1280, 1664)
    NOTES = dict(x.split("=", 1) for x in args.notes.split(";") if "=" in x)
    if args.tag:
        TAG = "_" + args.tag
        OUT = ROOT / "output" / f"m1m3{TAG}"
    src = ROOT / args.source
    if not src.is_dir():
        sys.exit(f"{src} does not exist. Put the product folders there (one folder = one product) and run again.")
    seeds = g.parse_seeds(args.seeds)
    poses = [ROOT / "prepared" / "mannequins" / f"{p}.png" for p in args.poses.split(",")]
    for p in poses:
        if not p.exists():
            sys.exit(f"missing mannequin {p}")
    OUT.mkdir(parents=True, exist_ok=True)
    run_path = OUT / "run.json"
    run = json.loads(run_path.read_text()) if run_path.exists() else {"labels": {}, "products": {}, "upsampled": {}}

    print("loading FLUX 3 + upsampler ...", flush=True)
    t0 = time.time()
    pipe = g.load_pipeline("flux3", True)
    nop = g.without_upsampler(pipe)
    biref = cutout.load_birefnet()
    print(f"loaded in {time.time() - t0:.0f}s", flush=True)

    # 1. sort + label, keep products photographed on a mannequin (unless the products are named)
    chosen, left_out = [], []
    named = [x for x in args.products.split(",") if x]
    m1_only = {x for x in args.m1_only.split(",") if x}
    folders = [src / n for n in named] if named else sorted(p for p in src.iterdir() if p.is_dir())
    for folder in folders:
        rows, best = prepare_product(folder, pipe.prompt_upsampler, pipe.prompt_upsampler_processor, run["labels"])
        info = {"photos": rows, "best_front": best["name"] if best else None}
        if not best:
            info["left_out"] = "no photo labeled front"
        elif not best["on_body"] and not named:
            info["left_out"] = "front photo is not on a mannequin (flat or hanging)"
        info["flat"] = bool(best) and not best["on_body"]
        info["methods"] = ["m1"] if folder.name in m1_only else ["m1", "m3"]
        run["products"][folder.name] = info
        (left_out if "left_out" in info else chosen).append(folder)
        print(f"{folder.name}: best front {info['best_front']}" + (f" -> LEFT OUT: {info['left_out']}" if "left_out" in info else ""), flush=True)
        run_path.write_text(json.dumps(run, indent=2))
    chosen = chosen[: args.limit]
    print(f"{len(chosen)} product(s) in the test, {len(left_out)} left out", flush=True)

    # 2. generate
    dress = g.build_prompt((ROOT / "prompts" / "dress.txt").read_text(encoding="utf-8"), None)
    change = " ".join((ROOT / "prompts" / "change_pose.txt").read_text(encoding="utf-8").split())
    results = []
    for folder in chosen:
        best = run["products"][folder.name]["best_front"]
        orig, orig_info = g.load_image(folder / best)
        cut_path = OUT / folder.name / "m1_coat_cutout.png"
        cut_path.parent.mkdir(parents=True, exist_ok=True)
        if not cut_path.exists():
            a = cutout.alpha_matte(biref, orig)
            cutout.on_white(orig, a).save(cut_path)
        coat, coat_info = g.load_image(cut_path)
        for pose in poses:
            man, man_info = g.load_image(pose)
            for method in run["products"][folder.name]["methods"]:
                refs = [man, coat] if method == "m1" else [orig, man]
                infos = [dict(man_info, role="mannequin"), dict(coat_info, role="coat_cutout")] if method == "m1" \
                    else [dict(orig_info, role="store_photo_original"), dict(man_info, role="mannequin")]
                prompt = dress if method == "m1" else change
                ukey = f"{folder.name}|{method}|{pose.stem}"
                for seed in seeds:
                    out = OUT / folder.name / f"{method}__{pose.stem}__seed{seed}.png"
                    results.append({"product": folder.name, "method": method, "pose": pose.stem, "seed": seed,
                                    "file": out, "original": folder / best})
                    if out.exists() and out.with_suffix(".json").exists():
                        continue
                    up = run["upsampled"].get(ukey)
                    if up is None or up["prompt"] != prompt:
                        t = time.time()
                        text = g.upsample_text(pipe, prompt, refs)
                        up = {"prompt": prompt, "text": text, "seconds": round(time.time() - t, 1)}
                        run["upsampled"][ukey] = up
                        run_path.write_text(json.dumps(run, indent=2))
                    t = time.time()
                    img, _ = g.run_one(nop, "flux3", False, up["text"], refs, seed, SIZE)
                    secs = round(time.time() - t, 1)
                    img.save(out)
                    out.with_suffix(".json").write_text(json.dumps({
                        "product": folder.name, "method": method, "pose": pose.stem, "seed": seed, "size": list(SIZE),
                        "inputs": infos, "prompt_sent": prompt, "rewritten_prompt": up["text"],
                        "upsampler_seconds_once": up["seconds"], "generate_seconds": secs}, indent=2, ensure_ascii=False))
                    print(f"{ukey} seed {seed}: {secs}s", flush=True)
    run["size"] = list(SIZE)
    run_path.write_text(json.dumps(run, indent=2))
    make_review(results)
    make_sheet(results, [f for f in chosen if "m3" in run["products"][f.name]["methods"]], poses, seeds)
    print("DONE", flush=True)


def make_review(results):
    """Blind page: each image gets a random code; the method is only in review_key.csv."""
    keep_pilot_review()
    rdir = ROOT / "output" / f"review_img_m1m3{TAG}"
    if rdir.exists():
        shutil.rmtree(rdir)
    rdir.mkdir(parents=True)
    rng = random.Random(20261219)
    by_prod = {}
    for r in results:
        by_prod.setdefault(r["product"], []).append(r)
    key_rows, blocks = [], []
    codes = rng.sample(range(1000, 9999), len(results))
    i = 0
    for prod, rs in by_prod.items():
        rng.shuffle(rs)
        o = f"orig_{prod}.jpg"
        with Image.open(rs[0]["original"]) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(rdir / o, quality=92)
        cards = []
        for r in rs:
            code = f"img{codes[i]}"
            i += 1
            with Image.open(r["file"]) as im:
                im.convert("RGB").save(rdir / f"{code}.jpg", quality=92)
            key_rows.append({"code": code, "product": prod, "method": r["method"], "pose": r["pose"], "seed": r["seed"],
                             "file": str(r["file"].relative_to(ROOT))})
            cards.append(f'<div class="c"><div class="pair"><img src="{rdir.name}/{o}" title="original">'
                         f'<img src="{rdir.name}/{code}.jpg"></div><div class="k">{code} · pose {html.escape(r["pose"])}</div>'
                         f'<label><input type="radio" name="{code}" value="good">good</label> '
                         f'<label><input type="radio" name="{code}" value="bad">bad</label> '
                         f'<input class="n" data-code="{code}" placeholder="note"></div>')
        note = f" <small>({html.escape(NOTES[prod])})</small>" if prod in NOTES else ""
        blocks.append(f"<h2>{html.escape(prod)}{note}</h2><div class='g'>{''.join(cards)}</div>")
    with open(OUT / "review_key.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(key_rows[0]))
        w.writeheader()
        w.writerows(key_rows)
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Pose test review (blind)</title><style>
body{{font:14px system-ui,sans-serif;margin:16px;background:#f3f3f1}}.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(430px,1fr));gap:12px}}
.c{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:8px}}.pair{{display:flex;gap:6px}}
.pair img{{width:50%;height:300px;object-fit:contain;background:#eee;cursor:zoom-in}}.k{{font-size:12px;color:#555;margin:4px 0}}
.n{{width:100%;margin-top:4px}}</style></head><body>
<h1>Pose test review</h1><p>Left: the original store photo. Right: a generated thumbnail. The method is hidden;
codes are random. Your marks are saved in this browser; "Download marks" saves them as a CSV.
The key is in output/m1m3/review_key.csv.</p><button onclick="dl()">Download marks</button>
{''.join(blocks)}
<script>
const K='pose-review';const s=JSON.parse(localStorage.getItem(K)||'{{}}');
document.querySelectorAll('input[type=radio]').forEach(r=>{{if(s[r.name]&&s[r.name].v===r.value)r.checked=true;
r.onchange=()=>{{s[r.name]={{...(s[r.name]||{{}}),v:r.value}};localStorage.setItem(K,JSON.stringify(s));}};}});
document.querySelectorAll('.n').forEach(n=>{{const c=n.dataset.code;n.value=(s[c]||{{}}).n||'';
n.oninput=()=>{{s[c]={{...(s[c]||{{}}),n:n.value}};localStorage.setItem(K,JSON.stringify(s));}};}});
document.querySelectorAll('.pair img').forEach(i=>i.onclick=()=>window.open(i.src));
function dl(){{const rows=[['code','mark','note']];for(const[c,v]of Object.entries(s))rows.push([c,v.v||'',(v.n||'').replace(/"/g,"'")]);
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([rows.map(r=>r.map(x=>'"'+x+'"').join(',')).join('\\n')],{{type:'text/csv'}}));
a.download='pose_review_marks.csv';a.click();}}
</script></body></html>"""
    (ROOT / "output" / f"review{TAG}.html").write_text(page, encoding="utf-8")


def keep_pilot_review():
    """output/review.html and output/review_img/ hold the pilot's blind review: move them, unchanged, to
    output/pilot/ (same relative layout, so the page still works) before this test writes review.html."""
    old, imgs = ROOT / "output" / "review.html", ROOT / "output" / "review_img"
    if TAG or not old.exists() or "Pose test review" in old.read_text(encoding="utf-8", errors="ignore")[:400]:
        return
    dst = ROOT / "output" / "pilot"
    dst.mkdir(parents=True, exist_ok=True)
    if imgs.exists() and not (dst / "review_img").exists():
        shutil.move(str(imgs), str(dst / "review_img"))
    shutil.move(str(old), str(dst / "review_pilot.html"))
    print("pilot review moved to output/pilot/review_pilot.html", flush=True)


def make_sheet(results, chosen, poses, seeds):
    """output/m1_vs_m3.png: per product two rows (M1, M3), each: real front photo, then every result
    (pose x seed). Tiles are large enough to see pockets and logos."""
    th = 640
    tw = round(th * SIZE[0] / SIZE[1])
    cols = [(p.stem, s) for p in poses for s in seeds]
    font, small = label_font(30), label_font(22)
    gap, left = 10, 20
    W = left + (len(cols) + 1) * (tw + gap)
    H = 40 + len(chosen) * (2 * (th + 44) + 80)
    sheet = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(sheet)
    idx = {(r["product"], r["method"], r["pose"], r["seed"]): r for r in results}
    y = 20
    for folder in chosen:
        d.text((left, y), folder.name, fill="black", font=font)
        y += 46
        orig = next(r for r in results if r["product"] == folder.name)["original"]
        for m in ("m1", "m3"):
            tiles = [("real front photo", orig)] + [(f"{m.upper()} {p} seed {s}", idx[(folder.name, m, p, s)]["file"])
                                                    for p, s in cols]
            for j, (lab, path) in enumerate(tiles):
                x = left + j * (tw + gap)
                d.text((x, y), lab, fill=(150, 40, 20) if m == "m3" and j else "black", font=small)
                with Image.open(path) as im:
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((tw, th), Image.Resampling.LANCZOS)
                    sheet.paste(im, (x + (tw - im.width) // 2, y + 30 + (th - im.height) // 2))
            y += th + 44
        y += 50 - 44 + 10
    sheet.save(ROOT / "output" / f"m1_vs_m3{TAG}.png")

if __name__ == "__main__":
    main()
