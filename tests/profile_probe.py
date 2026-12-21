"""Gate test for product profiles: can the local vision-language model read the photos?

Runs the real sort / read / merge code from app/profiles.py on every folder in input/coats
(read-only) with the FLUX 3 prompt upsampler (models/flux-3-image-klein-pup), loaded on its
own so the web app's worker can keep running. Writes output/profiles_probe/<product>.json.

    python tests/profile_probe.py [product ...]
"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import torch
from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration

from app import profiles as P

IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}
OUT = ROOT / "output" / "profiles_probe"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    folders = sorted(p for p in (ROOT / "input" / "coats").iterdir() if p.is_dir())
    if sys.argv[1:]:
        folders = [f for f in folders if f.name in sys.argv[1:]]
    t = time.time()
    mdir = ROOT / "models" / "flux-3-image-klein-pup"
    processor = AutoProcessor.from_pretrained(mdir)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(mdir, dtype=torch.bfloat16, device_map="cuda",
                                                            use_kernels=False).eval()  # offline: no Hub kernels
    print(f"model loaded in {time.time() - t:.0f}s", flush=True)

    summary = []
    for f in folders:
        t0 = time.time()
        photos = []
        for p in sorted(f.iterdir()):
            if p.suffix.lower() in IMG_EXT:
                photos.append({"file": p.name, "name": p.name, "path": p,
                               "sha256": P.sha256_bytes(p.read_bytes())})
        sorted_ = P.sort_photos(photos)
        sort_s = time.time() - t0
        prof = P.new_profile(f.name)
        notes = []
        for ph in sorted_:
            ph = {k: v for k, v in ph.items() if k != "path"}
            prof["photos"].append(ph)
            if ph["status"] != "kept":
                continue
            obs = P.read_photo(model, processor, P.open_rgb(f / ph["name"]))
            prof["observations"][ph["sha256"]] = obs
            ph["view"] = obs["view"]
            notes.append((ph["name"], obs, ph["width"] * ph["height"]))
            print(f"  {f.name}/{ph['name']}: {obs['view']} in {obs['seconds']}s "
                  f"({obs['read_size'][0]}x{obs['read_size'][1]}, {obs['tokens_in']} tokens)", flush=True)
        tm = time.time()
        prof["facts"] = P.merge_facts(notes)
        merge_s = round(time.time() - tm, 3)
        read_s = sum(o["seconds"] for _, o, _ in notes)
        prof["read"] = {"model": "flux-3-image-klein-pup", "seconds_sort": round(sort_s, 2),
                        "seconds_read": round(read_s, 1), "seconds_merge": merge_s,
                        "seconds_total": round(time.time() - t0, 1)}
        (OUT / f"{f.name}.json").write_text(json.dumps(prof, indent=2, ensure_ascii=False))
        summary.append({"product": f.name, "photos": len(sorted_), "read": len(notes),
                        "seconds_total": prof["read"]["seconds_total"], "seconds_read": round(read_s, 1),
                        "seconds_merge": merge_s})
        print(f"== {f.name}: {len(notes)} photos read, total {prof['read']['seconds_total']}s", flush=True)
        print("   facts:", P.facts_text(prof, include_unchecked=True), flush=True)
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
