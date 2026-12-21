"""output/best.png: one chosen image per coat and pose, beside the original coat.

Choices come from output/pilot/precheck.json ("best" maps "coat/pose" -> key id).

    python tests/make_best.py --run output/pilot --out output/best.png
"""
import argparse
import textwrap
import csv
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    FONT = ImageFont.load_default(size=22)
except TypeError:
    FONT = ImageFont.load_default()

ROOT = Path(__file__).resolve().parents[1]
COATS = ["brown_parka", "grey_coat", "black_puffer"]
POSES = ["front_hip", "front_relaxed", "front_neck"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="output/pilot")
    ap.add_argument("--out", default="output/best.png")
    ap.add_argument("--h", type=int, default=900)
    a = ap.parse_args()
    run = Path(a.run)
    key = {r["id"]: r for r in csv.DictReader(open(run / "review_key.csv", encoding="utf-8"))}
    pre = json.loads((run / "precheck.json").read_text(encoding="utf-8"))
    best = pre["best"]
    H = a.h
    fit = lambda im: im.resize((round(im.width * H / im.height), H), Image.LANCZOS)
    rows = []
    for coat in COATS:
        tiles = [("original photo", fit(Image.open(ROOT / "input" / "coats" / coat / "front.jpg").convert("RGB")))]
        for pose in POSES:
            rid = best.get(f"{coat}/{pose}")
            if rid:
                r = key[rid]
                tiles.append((f"{pose} · {r['size']} seed {r['seed']}" + (" · patch restored" if r["patch_status"] == "restored" else
                              " · patch NOT restored" if r["patch_status"] else "") +
                              ("" if pre["images"][rid]["all_pass"] else " · FAILS pre-check (least bad): " + pre["images"][rid]["note"]),
                              fit(Image.open(ROOT / r["reviewed_file"]).convert("RGB"))))
            else:
                tiles.append((f"{pose} · no usable image", Image.new("RGB", (round(H * 896 / 1168), H), (235, 235, 235))))
        rows.append((coat, tiles))
    W = max(sum(im.width + 10 for _, im in t) for _, t in rows) + 10
    sheet = Image.new("RGB", (W, len(rows) * (H + 90) + 10), "white")
    d = ImageDraw.Draw(sheet)
    y = 10
    for coat, tiles in rows:
        x = 10
        for i, (t, im) in enumerate(tiles):
            sheet.paste(im, (x, y + 80))
            text = (coat + " · " if i == 0 else "") + t
            lines = textwrap.wrap(text, width=max(20, im.width // 12))[:3]
            for k, line in enumerate(lines):
                d.text((x + 4, y + 4 + 25 * k), line, fill=(180, 0, 0) if "FAILS" in text and k else (0, 0, 0), font=FONT)
            x += im.width + 10
        y += H + 90
    sheet.save(a.out)
    print("wrote", a.out, sheet.size)


if __name__ == "__main__":
    main()
