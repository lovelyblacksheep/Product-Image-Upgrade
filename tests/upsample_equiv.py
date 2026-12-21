"""Check: upsampler run once + pipeline without the upsampler step == the normal pipeline, per seed.

    python tests/upsample_equiv.py

Same inputs as an M1 thumbnail (mannequin + coat cutout), seeds 1 and 2. Reports whether the texts and the
images are identical, and the time saved. Writes output/upsample_equiv.json.
"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
import torch

import generate as g


def main():
    pipe = g.load_pipeline("flux3", True)
    nop = g.without_upsampler(pipe)
    man, _ = g.load_image(ROOT / "prepared" / "mannequins" / "front_hip.png")
    coat, _ = g.load_image(ROOT / "prepared" / "coats" / "brown_parka" / "front.png")   # the pilot's clean coat
    prompt = g.build_prompt((ROOT / "prompts" / "dress.txt").read_text(encoding="utf-8"), None)
    refs, size = [man, coat], (896, 1168)
    rep = {"seeds": {}}
    t = time.time()
    text = g.upsample_text(pipe, prompt, refs)
    rep["upsampler_seconds"] = round(time.time() - t, 1)
    for seed in (1, 2):
        torch.cuda.synchronize(); t = time.time()
        a, text_a = g.run_one(pipe, "flux3", True, prompt, refs, seed, size)
        torch.cuda.synchronize(); ta = time.time() - t; t = time.time()
        b, _ = g.run_one(nop, "flux3", False, text, refs, seed, size)
        torch.cuda.synchronize(); tb = time.time() - t
        da = np.asarray(a).astype(int) - np.asarray(b).astype(int)
        rep["seeds"][seed] = {"same_text": text_a == text, "identical_pixels": bool(np.all(da == 0)),
                              "max_abs_diff": int(np.abs(da).max()), "full_pipeline_s": round(ta, 1),
                              "reused_text_s": round(tb, 1)}
        print(seed, rep["seeds"][seed], flush=True)
    (ROOT / "output" / "upsample_equiv.json").write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
