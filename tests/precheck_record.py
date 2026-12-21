"""Record my pre-check of the pilot (output/pilot/precheck.json) and print pass rates.
Not shown on review.html. Visual checks from the contact sheets and crops in
output/pilot/precheck_sheets/; length from precheck_hem.json; color from precheck_color.json."""
import csv, json
from collections import defaultdict
C = ["shape", "color", "length", "pockets", "hood/collar", "badge/patch", "added details", "mannequin"]
K = {"S": "shape", "C": "color", "L": "length", "P": "pockets", "H": "hood/collar", "B": "badge/patch", "A": "added details", "M": "mannequin"}
FAILS = {
 # grey_coat: badge must be one, on the viewer's right upper sleeve
 "97e7aa1e": ("L", "hem only ~70 px below crotch; mid-thigh needed"),
 "aec9a358": ("L", "hem ~65 px below crotch"),
 "0f80ebb5": ("B", "badge on viewer's left sleeve"),
 "9c2e59e1": ("LBH", "short; badge on viewer's left sleeve; front opened at the neck"),
 "ff2869bc": ("LB", "short; badge on viewer's left sleeve"),
 "57ef55a4": ("", ""),
 "5bb38d1e": ("B", "badges on both sleeves"),
 "e3293892": ("B", "badge on viewer's left sleeve"),
 "1abc5f0c": ("B", "badges on both sleeves"),
 "8ae10a0c": ("B", "badges on both sleeves"),
 "13a5c89f": ("B", "badges on both sleeves"),
 "b66d4554": ("BL", "badges on both sleeves; hem ~70 px below crotch"),
 "8189bd20": ("", ""),
 "e105ab11": ("B", "badges on both sleeves"),
 "812550d3": ("", ""),
 "23f4ceb1": ("BL", "badges on both sleeves; hem ~95 px below crotch"),
 "6559ad2a": ("BHM", "badges on both sleeves; front opened at the neck; trousers replaced by a stand pole"),
 "2f3246dd": ("", ""),
 "99b32049": ("BM", "badges on both sleeves; bare white legs instead of trousers"),
 "b944c2a0": ("BHM", "badge on viewer's left sleeve; front opened at the neck; trousers gone"),
 "792b5997": ("BM", "badges on both sleeves; stand pole instead of trousers"),
 "109509c6": ("BHM", "badges on both sleeves; front opened at the neck; stand pole instead of trousers"),
 "4e949353": ("M", "stand pole instead of trousers"),
 "4d7da61a": ("BM", "badges on both sleeves; stand pole instead of trousers"),
 # brown_parka: patch replaced by restore_patch.py in all 24; sleeve flap pocket must be on viewer's left only
 "ae3bf467": ("M", "stand pole instead of trousers"),
 "fb0c6949": ("", ""),
 "fd6b1173": ("", ""),
 "6213c519": ("M", "bare white legs instead of trousers"),
 "39937d90": ("M", "bare white legs instead of trousers"),
 "f0adb54a": ("M", "stand pole instead of trousers"),
 "192a81b2": ("M", "stand pole instead of trousers"),
 "4a8121ba": ("M", "stand pole instead of trousers"),
 "bef3a190": ("M", "stand pole instead of trousers"),
 "0f716ac8": ("PA", "extra flap pocket on the viewer's right sleeve"),
 "3cb2708e": ("PA", "extra flap pocket on the viewer's right sleeve"),
 "67be7579": ("M", "stand pole instead of trousers"),
 "bb8dc360": ("M", "bare white legs instead of trousers"),
 "047efaa6": ("", ""),
 "4c4aba02": ("M", "stand pole instead of trousers"),
 "c87007f3": ("", ""),
 "f0e64bd6": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "47479a2f": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "47a164b4": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "0ba2d997": ("PA", "sleeve flap pockets on both sleeves"),
 "0f026c10": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "52858ea4": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "78950d31": ("P", "sleeve flap pocket moved to the viewer's right sleeve"),
 "dc10c3b6": ("PA", "sleeve flap pockets on both sleeves"),
 # black_puffer: badge must be on the viewer's right upper sleeve
 "9bbeccf3": ("B", "badge on viewer's left sleeve"),
 "f8e0f1cd": ("L", "hem ~30 px below crotch (hip length, not upper thigh)"),
 "7dd61d9b": ("BL", "badge on viewer's left sleeve; hem at the crotch"),
 "91d94bfe": ("B", "badge on viewer's left sleeve"),
 "a539861c": ("BL", "badge on viewer's left sleeve; hem ~40 px below crotch"),
 "5cba7f0f": ("BL", "badge on viewer's left sleeve; hem ~40 px below crotch"),
 "d90c0e1c": ("B", "badge on viewer's left sleeve"),
 "8eea6054": ("B", "badge on viewer's left sleeve"),
 "8321d032": ("", ""), "5b236b6d": ("", ""), "88a2e3cb": ("", ""), "4e8ab164": ("", ""),
 "a4aac689": ("", ""), "9c83aca8": ("", ""), "cadcd89d": ("", "badge faint but on the correct sleeve"), "6d1855ed": ("", ""),
 "3b9d22a6": ("L", "hem ~20 px below crotch"),
 "84f67a2e": ("L", "hem ~30 px below crotch"),
 "16f21687": ("L", "hem ~30 px below crotch"),
 "9bcf42f6": ("L", "hem at the crotch"),
 "383c8ef6": ("B", "badge on viewer's left (raised) sleeve"),
 "7d1caa4f": ("C", "coat lighter than the photo (dE 11.8, limit 10)"),
 "94d24e78": ("L", "hem ~20 px below crotch"),
 "316c2292": ("B", "badges on both sleeves"),
}
BEST = {"grey_coat/front_hip": "57ef55a4", "grey_coat/front_relaxed": "812550d3", "grey_coat/front_neck": "2f3246dd",
        "brown_parka/front_hip": "fb0c6949", "brown_parka/front_relaxed": "c87007f3", "brown_parka/front_neck": "47479a2f",
        "black_puffer/front_hip": "f8e0f1cd", "black_puffer/front_relaxed": "a4aac689", "black_puffer/front_neck": "7d1caa4f"}
key = {r["id"]: r for r in csv.DictReader(open("output/pilot/review_key.csv"))}
hem = json.load(open("output/pilot/precheck_hem.json")); col = json.load(open("output/pilot/precheck_color.json"))
assert set(FAILS) == set(key), set(key) ^ set(FAILS)
imgs = {}
for i, r in key.items():
    f, note = FAILS[i]
    res = {c: "pass" for c in C}
    for ch in f: res[K[ch]] = "fail"
    imgs[i] = {"coat": r["coat"], "pose": r["pose"], "size": r["size"], "seed": int(r["seed"]),
               "patch_status": r["patch_status"], "results": res, "all_pass": not f, "note": note,
               "hem_px_at_1168": hem[i]["hem"], "color_dE": col[i]["dE"]}
def rate(sel):
    s = [v for v in imgs.values() if sel(v)]; n = sum(v["all_pass"] for v in s); return f"{n}/{len(s)}"
stats = {"by_coat": {c: rate(lambda v, c=c: v["coat"] == c) for c in ["brown_parka", "grey_coat", "black_puffer"]},
         "by_pose": {p: rate(lambda v, p=p: v["pose"] == p) for p in ["front_hip", "front_relaxed", "front_neck"]},
         "by_size": {s: rate(lambda v, s=s: v["size"] == s) for s in ["896x1168", "1280x1664"]},
         "overall": rate(lambda v: True),
         "per_criterion_fail": {c: sum(v["results"][c] == "fail" for v in imgs.values()) for c in C}}
pairs = defaultdict(int)
for v in imgs.values(): pairs[f'{v["coat"]}/{v["pose"]}'] += v["all_pass"]
stats["pairs_with_good_image"] = f"{sum(1 for n in pairs.values() if n)}/9"
stats["good_images_per_pair"] = dict(sorted(pairs.items()))
out = {"note": "My pre-check only, not your review. Pass = all 8 criteria pass.",
       "rules": {"crotch_y_at_1168": {"front_hip": 890, "front_relaxed": 880, "front_neck": 955},
                 "length": "px below crotch at 1168 height: grey (mid-thigh) >=100; brown (upper thigh, covers groin) 50-240; puffer (upper thigh) 40-200",
                 "color": "median Lab of torso patch vs cleaned photo, dE <= 10",
                 "badge/patch": "grey and puffer: exactly one badge, viewer's right upper sleeve; brown: round patch replaced by restore_patch.py (label noted separately)",
                 "mannequin": "white mannequin with plain light grey trousers; no stand pole, no bare legs"},
       "stats": stats, "best": BEST, "images": imgs}
json.dump(out, open("output/pilot/precheck.json", "w"), indent=1)
print(json.dumps(stats, indent=1))
