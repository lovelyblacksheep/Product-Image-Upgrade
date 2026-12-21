"""Measure hem height of each pilot image (in 1168-px units) relative to the mannequin crotch."""
import csv, json
import numpy as np
from PIL import Image
CROTCH = {"front_hip": 900, "front_relaxed": 840, "front_neck": 950}
out = {}
for r in csv.DictReader(open("output/pilot/review_key.csv")):
    im = Image.open(r["reviewed_file"]).convert("RGB")
    im = im.resize((896, 1168))
    a = np.asarray(im).astype(float)
    lum = a.mean(2)
    mx, mn = a.max(2), a.min(2)
    sat = (mx - mn) / np.maximum(mx, 1)
    coat = (lum < 85) | ((sat > 0.22) & (lum < 200)) if r["coat"] == "brown_parka" else (lum < 95)
    band = coat[:, 200:700]
    frac = band.mean(1)
    rows = np.where(frac > 0.35)[0]
    hem = int(rows.max()) if len(rows) else None
    out[r["id"]] = {"hem": hem, "below_crotch": None if hem is None else hem - CROTCH[r["pose"]],
                    "coat": r["coat"], "pose": r["pose"], "size": r["size"], "seed": r["seed"]}
json.dump(out, open("output/pilot/precheck_hem.json", "w"), indent=1)
for k, v in sorted(out.items(), key=lambda kv: (kv[1]["coat"], kv[1]["pose"], kv[1]["size"], int(kv[1]["seed"]))):
    print(f'{v["coat"]:13s} {v["pose"]:14s} {v["size"]:10s} s{v["seed"]} {k}  hem {v["hem"]}  below crotch {v["below_crotch"]}')
