"""Contact sheets for my own pre-check of the pilot (not part of the review page).

One sheet per coat + pose: the original coat, then all 8 images (4 seeds x 2 sizes),
each labelled with its key id, using the same file the review page shows.

    python tests/precheck_sheets.py --run output/pilot --out output/pilot/precheck_sheets
"""
import argparse
import csv
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    FONT = ImageFont.load_default(size=22)
except TypeError:
    FONT = ImageFont.load_default()

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="output/pilot")
    ap.add_argument("--out", default="output/pilot/precheck_sheets")
    ap.add_argument("--h", type=int, default=760)
    a = ap.parse_args()
    run, out = Path(a.run), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(open(run / "review_key.csv", encoding="utf-8")))
    groups = {}
    for r in rows:
        groups.setdefault((r["coat"], r["pose"]), []).append(r)
    H = a.h
    for (coat, pose), rs in sorted(groups.items()):
        rs.sort(key=lambda r: (r["size"], int(r["seed"])))
        tiles = [("original", Image.open(ROOT / "input" / "coats" / coat / "front.jpg").convert("RGB"))]
        for r in rs:
            tiles.append((f"{r['id']} {r['size']} s{r['seed']} {r['patch_status']}",
                          Image.open(ROOT / r["reviewed_file"]).convert("RGB")))
        scaled = [(t, im.resize((round(im.width * H / im.height), H), Image.LANCZOS)) for t, im in tiles]
        # two rows: original + 896 row, original + 1280 row
        per = (len(scaled) - 1) // 2
        rows_ = [[scaled[0]] + scaled[1:1 + per], [scaled[0]] + scaled[1 + per:]]
        W = max(sum(im.width + 6 for _, im in rr) for rr in rows_)
        sheet = Image.new("RGB", (W, 2 * (H + 26)), "white")
        d = ImageDraw.Draw(sheet)
        y = 0
        for rr in rows_:
            x = 0
            for t, im in rr:
                sheet.paste(im, (x, y + 24))
                d.text((x + 4, y + 4), t, fill=(200, 0, 0), font=FONT)
                x += im.width + 6
            y += H + 26
        sheet.save(out / f"{coat}__{pose}.jpg", quality=90)
        print("wrote", out / f"{coat}__{pose}.jpg")


if __name__ == "__main__":
    main()
