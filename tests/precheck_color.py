"""Median coat color (Lab) of each pilot image vs the original photo; torso patch only."""
import csv, json
import numpy as np
from PIL import Image, ImageCms
srgb = ImageCms.createProfile("sRGB"); lab = ImageCms.createProfile("LAB")
T = ImageCms.buildTransformFromOpenProfiles(srgb, lab, "RGB", "LAB")
def labmed(im, box, mask_fn=None):
    c = np.asarray(ImageCms.applyTransform(im.crop(box).convert("RGB"), T)).reshape(-1, 3).astype(float)
    rgb = np.asarray(im.crop(box).convert("RGB")).reshape(-1, 3).astype(float)
    if mask_fn is not None: c = c[mask_fn(rgb)]
    L = c[:, 0] * 100 / 255; a = np.where(c[:, 1] > 127, c[:, 1] - 256, c[:, 1]); b = np.where(c[:, 2] > 127, c[:, 2] - 256, c[:, 2])
    return np.array([np.median(L), np.median(a), np.median(b)])
def notwhite(rgb): return rgb.mean(1) < 200
def notbg(rgb):  # exclude light grey background / trousers / mannequin
    return rgb.mean(1) < 150
orig = {}
for coat in ["brown_parka", "grey_coat", "black_puffer"]:
    im = Image.open(f"prepared/coats/{coat}/front.png").convert("RGB")
    W, H = im.size
    orig[coat] = labmed(im, (int(W*.25), int(H*.4), int(W*.75), int(H*.7)), notwhite)
res = {}
for r in csv.DictReader(open("output/pilot/review_key.csv")):
    im = Image.open(r["reviewed_file"]).convert("RGB").resize((896, 1168))
    v = labmed(im, (300, 560, 600, 800), notbg)
    d = v - orig[r["coat"]]
    res[r["id"]] = {"lab": v.round(1).tolist(), "orig": orig[r["coat"]].round(1).tolist(),
                    "dE": round(float(np.linalg.norm(d)), 1), "dL": round(float(d[0]), 1)}
json.dump(res, open("output/pilot/precheck_color.json", "w"), indent=1)
for c, v in orig.items(): print("orig", c, v.round(1))
key = {r["id"]: r for r in csv.DictReader(open("output/pilot/review_key.csv"))}
for coat in orig:
    ds = sorted((v["dE"], v["dL"], k, key[k]["pose"], key[k]["size"], key[k]["seed"], v["lab"]) for k, v in res.items() if key[k]["coat"] == coat)
    for x in ds: print(coat, x)
