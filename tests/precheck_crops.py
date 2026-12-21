"""Upper-body crops (y 0-55%) of each image in a coat+pose group, 4 per row, for badge/collar checks."""
import csv, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
F = ImageFont.load_default(size=24)
coat, pose, y0, y1 = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
rows = [r for r in csv.DictReader(open("output/pilot/review_key.csv")) if r["coat"] == coat and r["pose"] == pose]
rows.sort(key=lambda r: (r["size"], int(r["seed"])))
TW = 640
tiles = []
for r in rows:
    im = Image.open(r["reviewed_file"]).convert("RGB")
    c = im.crop((0, int(im.height * y0), im.width, int(im.height * y1)))
    c = c.resize((TW, round(c.height * TW / c.width)), Image.LANCZOS)
    tiles.append((f"{r['id']} {r['size']} s{r['seed']}", c))
th = max(t.height for _, t in tiles)
sheet = Image.new("RGB", (4 * (TW + 6), 2 * (th + 30)), "white")
d = ImageDraw.Draw(sheet)
for i, (t, c) in enumerate(tiles):
    x, y = (i % 4) * (TW + 6), (i // 4) * (th + 30)
    sheet.paste(c, (x, y + 30)); d.text((x + 4, y + 2), t, fill=(200, 0, 0), font=F)
out = Path("output/pilot/precheck_sheets") / f"crop_{coat}__{pose}_{int(y0*100)}.jpg"
sheet.save(out, quality=90); print(out)
