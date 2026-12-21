"""Load each model from ./models with the network disabled and report load
time and GPU memory. Loads one model at a time and frees it before the next.

    python check_models.py                 # all
    python check_models.py flux2 cutout
"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

import gc
import sys
import time
from pathlib import Path

import torch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def load_cutout():
    from transformers import AutoModelForImageSegmentation
    m = AutoModelForImageSegmentation.from_pretrained(
        str(ROOT / "models" / "BiRefNet_HR-matting"), trust_remote_code=True)
    return m.to("cuda").eval()


def main(names):
    from generate import load_pipeline
    loaders = {
        "flux3_pup": lambda: load_pipeline("flux3", True),
        "flux3_nopup": lambda: load_pipeline("flux3", False),
        "flux2": lambda: load_pipeline("flux2", False),
        "cutout": load_cutout,
    }
    for name in names:
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        t = time.time()
        obj = loaders[name]()
        torch.cuda.synchronize()
        print(f"OK {name:12s} load {time.time() - t:6.1f}s  "
              f"weights on GPU {torch.cuda.memory_allocated() / 2**30:5.1f} GiB", flush=True)
        del obj
        gc.collect()
        torch.cuda.empty_cache()


if __name__ == "__main__":
    main(sys.argv[1:] or ["flux3_pup", "flux3_nopup", "flux2", "cutout"])
