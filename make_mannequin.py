"""Make mannequin variants from the original mannequin photos with FLUX 3
(upsampler on, one reference image). Results go to output/<out>/ for approval;
copy an approved one into input/mannequins yourself (or as instructed).

    python make_mannequin.py --prompt-file prompts/white_mannequin.txt --out white_mannequins --seeds 1,2
    python make_mannequin.py --prompt-file prompts/smooth_mannequin.txt --out smooth_mannequins \
        --pose front_01 --seeds 1-3
"""
import argparse
import json
import time
from pathlib import Path

import generate as g  # sets offline mode before any HF import

ROOT = g.ROOT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1,2")
    ap.add_argument("--prompt-file", default=str(ROOT / "prompts" / "white_mannequin.txt"))
    ap.add_argument("--out", default="white_mannequins", help="folder name under output/")
    ap.add_argument("--pose", default="front_01,front_02,front_03",
                    help="original mannequin file stems, comma separated")
    args = ap.parse_args()
    import torch
    prompt = " ".join(Path(args.prompt_file).read_text(encoding="utf-8").split())
    out_dir = ROOT / "output" / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    want = [x.strip() for x in args.pose.split(",")]
    poses = [p for p in g.list_images(ROOT / "input" / "mannequins") if p.stem in want]
    jobs = [(p, s) for p in poses for s in g.parse_seeds(args.seeds)
            if not (out_dir / f"{p.stem}__seed{s}.json").exists()]
    if not jobs:
        print("nothing to do"); return
    rec = json.loads((g.MODELS / "downloaded.json").read_text())
    pipe = g.load_pipeline("flux3", True)
    for p, seed in jobs:
        im, info = g.load_image(p)
        info.update(index=1, role="mannequin")
        torch.cuda.reset_peak_memory_stats(); t = time.time()
        img, rewritten = g.run_one(pipe, "flux3", True, prompt, [im], seed)
        secs = time.time() - t
        out = out_dir / f"{p.stem}__seed{seed}.png"
        img.save(out)
        out.with_suffix(".json").write_text(json.dumps({
            "method": "flux3_pup", "model_files": {"flux3": rec["flux3"], "upsampler": rec["flux3_pup"]},
            "prompt_file": args.prompt_file, "seed": seed, "settings": {"num_inference_steps": 16, "upsampler": True,
                                       "dtype": "bfloat16, vae float32"},
            "inputs": [info], "prompt_sent": prompt, "rewritten_prompt": rewritten,
            "output": {"path": str(out.relative_to(ROOT)), "size": list(img.size)},
            "generate_seconds": round(secs, 2),
            "peak_vram_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2)}, indent=2))
        print(f"{p.stem} seed {seed}: {secs:.1f}s {img.size}", flush=True)


if __name__ == "__main__":
    main()
