"""Dress a mannequin in a real coat with FLUX 3 Image Klein or FLUX.2 klein 4B.

Input layout (./input is only read, never written):
    input/mannequins/<pose>.jpg          poses; names starting with "back_" are back views
    input/coats/<coat>/front.jpg         coat front (required)
    input/coats/<coat>/back.jpg          coat back (optional; back poses are skipped without it)
    input/coats/<coat>/<other>.jpg       close-ups, used in filename order;
                                         close-ups named "back_*" go with back poses only

Reference order sent to the model:
    image 1 = mannequin, image 2 = coat front (back.jpg for back poses), images 3+ = close-ups
    limit: flux2 4 images, flux3 10 images (extra close-ups are dropped and listed in the JSON)

Examples:
    python generate.py --model flux3 --upsampler on  --coat all --pose all --seeds 1-4
    python generate.py --model flux3 --upsampler off --coat coat01 --pose front_01 --seeds 1,2
    python generate.py --model flux2 --coat all --pose all --seeds 1-4

Results: output/<method>/<coat>/<pose>__seed<N>.png and .json
    method = flux3_pup | flux3_nopup | flux2
Finished images (PNG + JSON present) are skipped, so an interrupted batch resumes.
"""
import os

# Load only from ./models; never reach the network.
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import argparse
import datetime as dt
import hashlib
import json
import platform
import sys
import time
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "models"
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}

MODEL_CFG = {
    # From the model cards: FLUX 3 Image Klein distilled = 16 steps, no guidance,
    # VAE in float32; FLUX.2 klein 4B = 4 steps, guidance 1.0.
    "flux3": dict(dir="flux-3-image-klein", max_refs=10, steps=16, guidance=None),
    "flux2": dict(dir="FLUX.2-klein-4B", max_refs=4, steps=4, guidance=1.0),
}


# ---------------------------------------------------------------- inputs

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def list_images(folder: Path):
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXT)


def find_named(folder: Path, stem: str):
    for p in list_images(folder):
        if p.stem.lower() == stem:
            return p
    return None


def load_image(path: Path):
    """Open read-only, apply EXIF rotation, flatten to RGB. No resizing here:
    the pipelines only downscale (to about 1 MP); nothing is upscaled."""
    with Image.open(path) as im:
        exif_orientation = im.getexif().get(0x0112, 1)
        original_size = im.size
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            im = Image.alpha_composite(bg, rgba)
        im = im.convert("RGB")
        im.load()
    info = {
        "path": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
        "sha256": sha256(path),
        "file_size": list(original_size),
        "exif_orientation": exif_orientation,
        "size_after_exif": list(im.size),
    }
    return im, info


def plan_jobs(input_dir: Path, coats_arg: str, poses_arg: str):
    """Yield (coat, pose_path, ref_paths, roles, dropped_reason_list) and skip notes."""
    mann_dir, coat_root = input_dir / "mannequins", input_dir / "coats"
    if not mann_dir.is_dir() or not coat_root.is_dir():
        sys.exit(f"expected {mann_dir} and {coat_root}; see the docstring for the layout")
    poses = list_images(mann_dir)
    coats = sorted(p for p in coat_root.iterdir() if p.is_dir())
    if poses_arg != "all":
        want = {s.strip() for s in poses_arg.split(",")}
        poses = [p for p in poses if p.stem in want]
        missing = want - {p.stem for p in poses}
        if missing:
            sys.exit(f"pose(s) not found in {mann_dir}: {sorted(missing)}")
    if coats_arg != "all":
        want = {s.strip() for s in coats_arg.split(",")}
        coats = [c for c in coats if c.name in want]
        missing = want - {c.name for c in coats}
        if missing:
            sys.exit(f"coat(s) not found in {coat_root}: {sorted(missing)}")
    if not poses or not coats:
        sys.exit("no mannequin poses or coats found")

    for coat in coats:
        front, back = find_named(coat, "front"), find_named(coat, "back")
        if front is None:
            print(f"SKIP coat {coat.name}: no front.jpg")
            continue
        closeups = [p for p in list_images(coat) if p.stem.lower() not in ("front", "back")]
        for pose in poses:
            is_back = pose.stem.lower().startswith("back_")
            if is_back:
                if back is None:
                    print(f"SKIP {coat.name}/{pose.stem}: back pose but coat has no back.jpg "
                          "(the back of a coat is never invented)")
                    continue
                main, extra = back, [p for p in closeups if p.stem.lower().startswith("back_")]
                main_role = "coat_back"
            else:
                main, extra = front, [p for p in closeups if not p.stem.lower().startswith("back_")]
                main_role = "coat_front"
            yield coat.name, pose, is_back, [(pose, "mannequin"), (main, main_role)] + \
                [(p, "closeup") for p in extra]


def parse_seeds(text: str):
    seeds = []
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            seeds.extend(range(int(a), int(b) + 1))
        elif part:
            seeds.append(int(part))
    return seeds


def build_prompt(template: str, facts: str | None, closeup_suffix: str | None = None) -> str:
    """The prompt sent to the model: the template as one paragraph, the
    close-up sentence when close-ups are sent, and {facts} filled in (or the
    'Coat facts:' sentence dropped when there are no facts)."""
    prompt = " ".join(template.split())
    if closeup_suffix:
        prompt = f"{prompt} {' '.join(closeup_suffix.split())}"
    if "{facts}" in prompt:
        if facts and facts.strip():
            prompt = prompt.replace("{facts}", " ".join(facts.split()))
        else:
            prompt = " ".join(prompt.replace("Coat facts: {facts}", "").replace("{facts}", "").split())
    return prompt


# ---------------------------------------------------------------- models

def load_pipeline(model: str, upsampler: bool):
    import torch
    path = str(MODELS / MODEL_CFG[model]["dir"])
    if model == "flux3":
        from diffusers import ModularPipeline
        if upsampler:
            pipe = ModularPipeline.from_pretrained(path)
        else:
            # As in the model card: remove the upsampler step so the prompt is
            # encoded as written (and the 9B upsampler is never loaded).
            blocks = ModularPipeline.from_pretrained(path).blocks
            blocks.sub_blocks.pop("prompt_upsampler")
            pipe = blocks.init_pipeline(path)
        pipe.load_components(dtype={"vae": torch.float32, "default": torch.bfloat16})
        pipe.to("cuda")
    else:
        from diffusers import Flux2KleinPipeline
        pipe = Flux2KleinPipeline.from_pretrained(path, torch_dtype=torch.bfloat16)
        pipe.to("cuda")
    return pipe


def upsample_text(pipe, prompt, images):
    """The FLUX 3 prompt upsampler on its own: exactly the call the pipeline's
    prompt_upsampler step makes (greedy decoding, so the text depends only on the
    prompt and the images, never on the seed). Run once, reuse for every seed."""
    from diffusers.modular_pipelines.flux3.prompt_upsampler import prepare_references, upsample_prompt
    return upsample_prompt(pipe.prompt_upsampler, pipe.prompt_upsampler_processor,
                           request=prompt, images=prepare_references(images))


def without_upsampler(pipe):
    """A second FLUX 3 pipeline without the upsampler step that shares the loaded
    weights of `pipe` (no extra GPU memory). Give it an already upsampled prompt."""
    from diffusers import ModularPipeline
    path = str(MODELS / MODEL_CFG["flux3"]["dir"])
    blocks = ModularPipeline.from_pretrained(path).blocks
    blocks.sub_blocks.pop("prompt_upsampler")
    nop = blocks.init_pipeline(path)
    nop.update_components(**{n: getattr(pipe, n) for n in nop.component_names})
    return nop


def run_one(pipe, model, upsampler, prompt, images, seed, size=None):
    """size = (width, height) or None for the pipeline default (the first
    reference's size after the pipeline's own downscale to about 1 MP)."""
    import torch
    cfg = MODEL_CFG[model]
    hw = {} if size is None else {"width": size[0], "height": size[1]}
    if model == "flux3":
        out = pipe(prompt=prompt, image=images, num_inference_steps=cfg["steps"],
                   generator=torch.Generator().manual_seed(seed),
                   output=["images", "prompt"] if upsampler else "images", **hw)
        if upsampler:
            return out["images"][0], out["prompt"]
        return out[0], None
    out = pipe(image=images, prompt=prompt, num_inference_steps=cfg["steps"],
               guidance_scale=cfg["guidance"], **hw,
               generator=torch.Generator(device="cuda").manual_seed(seed))
    return out.images[0], None


# ---------------------------------------------------------------- main

def atomic_write_bytes(path: Path, data: bytes):
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, choices=list(MODEL_CFG))
    ap.add_argument("--coat", default="all", help="coat folder name(s), comma separated, or 'all'")
    ap.add_argument("--pose", default="all", help="mannequin file stem(s), comma separated, or 'all'")
    ap.add_argument("--seeds", default="1", help="e.g. 1,2 or 1-4")
    ap.add_argument("--upsampler", choices=["on", "off"], default=None,
                    help="flux3 only: run the FLUX 3 prompt upsampler (default on, as the model card advises)")
    ap.add_argument("--closeups", choices=["on", "off"], default="on",
                    help="send the coat's close-ups as images 3+ (off = mannequin + coat photo only)")
    ap.add_argument("--size", default=None,
                    help="output WIDTHxHEIGHT, multiples of 16 (e.g. 1280x1664); default: the mannequin's "
                         "size after the pipeline's downscale to about 1 MP. Inputs are never resized for this.")
    ap.add_argument("--input-dir", default=str(ROOT / "input"))
    ap.add_argument("--output-dir", default=str(ROOT / "output"))
    ap.add_argument("--prompt-file", default=str(ROOT / "prompts" / "dress.txt"))
    args = ap.parse_args()

    if args.model == "flux2" and args.upsampler == "on":
        sys.exit("--upsampler on is only for flux3 (FLUX.2 klein has no prompt upsampler)")
    upsampler = args.model == "flux3" and args.upsampler != "off"
    method = args.model if args.model == "flux2" else ("flux3_pup" if upsampler else "flux3_nopup")
    if args.closeups == "off":
        method += "_frontonly"
    cfg = MODEL_CFG[args.model]
    size = None
    if args.size:
        size = tuple(int(v) for v in args.size.lower().split("x"))
        if len(size) != 2 or any(v % 16 for v in size):
            sys.exit("--size must be WIDTHxHEIGHT with both multiples of 16")

    prompt_path = Path(args.prompt_file)
    suffix_path = prompt_path.parent / "closeups_suffix.txt"
    # Line breaks in the files are only for editing; send one paragraph.
    base_prompt = " ".join(prompt_path.read_text(encoding="utf-8").split())
    closeup_suffix = " ".join(suffix_path.read_text(encoding="utf-8").split())
    seeds = parse_seeds(args.seeds)
    out_root = Path(args.output_dir) / method
    input_dir = Path(args.input_dir).resolve()

    # Build the job list first so nothing loads if there is no work.
    jobs = []
    for coat, pose, is_back, refs in plan_jobs(input_dir, args.coat, args.pose):
        if args.closeups == "off":
            refs = refs[:2]
        used, dropped = refs[: cfg["max_refs"]], refs[cfg["max_refs"]:]
        for seed in seeds:
            tag = f"__{size[0]}x{size[1]}" if size else ""
            out_png = out_root / coat / f"{pose.stem}__seed{seed}{tag}.png"
            if out_png.exists() and out_png.with_suffix(".json").exists():
                print(f"done already: {out_png.relative_to(out_root.parent)}")
                continue
            jobs.append((coat, pose, is_back, used, dropped, seed, out_png))
    if not jobs:
        print("nothing to do")
        return

    import torch
    import diffusers
    import transformers
    downloaded = json.loads((MODELS / "downloaded.json").read_text())
    key = args.model
    model_rec = dict(downloaded.get(key, {}))
    if upsampler:
        model_rec["upsampler"] = downloaded.get("flux3_pup")

    print(f"loading {method} from {MODELS / cfg['dir']} ...", flush=True)
    t0 = time.time()
    torch.cuda.reset_peak_memory_stats()
    pipe = load_pipeline(args.model, upsampler)
    load_s = time.time() - t0
    load_peak = torch.cuda.max_memory_allocated() / 2**30
    print(f"loaded in {load_s:.1f}s, {load_peak:.1f} GiB allocated", flush=True)

    for i, (coat, pose, is_back, used, dropped, seed, out_png) in enumerate(jobs, 1):
        images, infos = [], []
        for n, (p, role) in enumerate(used, 1):
            im, info = load_image(p)
            info.update(index=n, role=role)
            if im.width * im.height < 1024 * 1024 * 0.9:
                info["note"] = "smaller than the ~1 MP working size; used as is, not upscaled"
            images.append(im)
            infos.append(info)
        if dropped:
            print(f"  note: {len(dropped)} close-up(s) dropped, {args.model} takes at most {cfg['max_refs']} images")

        has_closeups = any(r == "closeup" for _, r in used)
        facts_path = input_dir / "coats" / coat / "facts.txt"
        facts = " ".join(facts_path.read_text(encoding="utf-8").split()) if facts_path.exists() else None
        if "{facts}" in base_prompt and not facts:
            print(f"  warning: no {facts_path.name} for {coat}; 'Coat facts' left out of the prompt")
        prompt = build_prompt(base_prompt, facts, closeup_suffix if has_closeups else None)

        torch.cuda.reset_peak_memory_stats()
        torch.cuda.synchronize()
        t1 = time.time()
        image, rewritten = run_one(pipe, args.model, upsampler, prompt, images, seed, size)
        torch.cuda.synchronize()
        gen_s = time.time() - t1
        peak_alloc = torch.cuda.max_memory_allocated() / 2**30
        peak_res = torch.cuda.max_memory_reserved() / 2**30

        out_png.parent.mkdir(parents=True, exist_ok=True)
        tmp_png = out_png.with_suffix(".png.part")
        image.save(tmp_png, format="PNG")
        os.replace(tmp_png, out_png)
        meta = {
            "method": method,
            "model": args.model,
            "model_files": model_rec,
            "coat": coat,
            "pose": pose.stem,
            "back_view": is_back,
            "seed": seed,
            "settings": {
                "num_inference_steps": cfg["steps"],
                "guidance_scale": cfg["guidance"],
                "upsampler": upsampler,
                "dtype": "bfloat16" + (", vae float32" if args.model == "flux3" else ""),
                "quantization": None,
                "offload": False,
                "max_reference_images": cfg["max_refs"],
                "generator": "cpu" if args.model == "flux3" else "cuda",
            },
            "inputs": infos,
            "dropped_inputs": [{"path": str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p),
                                "role": r, "reason": f"over the {cfg['max_refs']}-image limit"}
                               for p, r in dropped],
            "prompt_file": str(prompt_path),
            "closeups": args.closeups,
            "closeup_suffix_added": has_closeups,
            "facts_file": str(facts_path.relative_to(ROOT)) if facts and facts_path.is_relative_to(ROOT) else None,
            "facts": facts,
            "requested_size": list(size) if size else None,
            "prompt_sent": prompt,
            "rewritten_prompt": rewritten,
            "output": {"path": str(out_png.relative_to(ROOT)) if out_png.is_relative_to(ROOT) else str(out_png),
                       "size": list(image.size)},
            "time": {
                "finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "generate_seconds": round(gen_s, 2),
                "pipeline_load_seconds": round(load_s, 1),
            },
            "vram": {"peak_allocated_gib": round(peak_alloc, 2), "peak_reserved_gib": round(peak_res, 2),
                     "after_load_gib": round(load_peak, 2)},
            "env": {"gpu": torch.cuda.get_device_name(0), "torch": torch.__version__,
                    "diffusers": diffusers.__version__, "transformers": transformers.__version__,
                    "python": platform.python_version()},
        }
        atomic_write_bytes(out_png.with_suffix(".json"),
                           json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8"))
        print(f"[{i}/{len(jobs)}] {method} {coat}/{pose.stem} seed {seed}: "
              f"{gen_s:.1f}s, peak {peak_alloc:.1f} GiB alloc / {peak_res:.1f} GiB reserved", flush=True)


if __name__ == "__main__":
    main()
