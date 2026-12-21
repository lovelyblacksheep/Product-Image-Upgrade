"""Make clean coat photos for generation: the coat only, on plain white.

Masks only, no AI repainting: BiRefNet removes the background, and the erase
regions in prep_masks.json remove stands, dress forms, mannequin parts and
hands. Removed areas become white. ./input is only read; results go to
./prepared/coats/<coat>/front.png (same size as the original) with a JSON
record; the mask and a check image go to ./prepared/checks/. facts.txt is taken from
prepared/coats/<coat>/facts.txt if present, otherwise copied from ./input.

    python prepare_coats.py --coats brown_parka,grey_coat,black_puffer
"""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

import cutout

ROOT = Path(__file__).resolve().parent


def region_mask(rgb, region):
    H, W = rgb.shape[:2]
    poly = Image.new("L", (W, H), 0)
    ImageDraw.Draw(poly).polygon([tuple(p) for p in region["poly"]], fill=255)
    inside = np.asarray(poly) > 0
    r, g, b = [rgb[..., i].astype(np.int16) for i in range(3)]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    rule = region["rule"]
    if rule == "all":
        hit = np.ones_like(inside)
    elif rule == "light":
        hit = lum > region.get("min_lum", 110)
    elif rule == "wood":
        hit = (lum > 100) & (r - b > 35)
    elif rule == "form":      # cream dress form incl. its shaded side; brown fabric (r-b >= 30) is kept
        hit = (lum > 105) | ((lum > 65) & (r - b < 30))
    elif rule == "notdark":   # everything except dark parts (black knit cuffs)
        hit = lum > region.get("keep_below", 45)
    else:
        raise ValueError(rule)
    erase = inside & hit
    # grow by 2 px to take the anti-aliased edge, only into pixels that are not
    # dark (so thin black cords and cuffs stay), and never outside the polygon
    grown = np.asarray(Image.fromarray((erase * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))) > 0
    return grown & inside & (erase | (lum > 60))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coats", default="brown_parka,grey_coat,black_puffer")
    ap.add_argument("--out", default=str(ROOT / "prepared"))
    args = ap.parse_args()
    regions = json.loads((ROOT / "prep_masks.json").read_text())
    model = cutout.load_birefnet()
    for coat in args.coats.split(","):
        src = ROOT / "input" / "coats" / coat / "front.jpg"
        with Image.open(src) as im:
            img = ImageOps.exif_transpose(im).convert("RGB")
        rgb = np.asarray(img)
        alpha = cutout.alpha_matte(model, img)
        erase = np.zeros(rgb.shape[:2], bool)
        for reg in regions.get(coat, []):
            erase |= region_mask(rgb, reg)
        soft = np.asarray(Image.fromarray((erase * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)),
                          np.float32) / 255
        final = alpha * (1 - soft)
        out_dir = Path(args.out) / "coats" / coat
        out_dir.mkdir(parents=True, exist_ok=True)
        cutout.on_white(img, final).save(out_dir / "front.png")
        chk_dir = Path(args.out) / "checks"
        chk_dir.mkdir(parents=True, exist_ok=True)
        # kept out of the coat folder so generate.py never takes them for close-ups
        Image.fromarray((final * 255).round().astype(np.uint8)).save(chk_dir / f"{coat}_mask.png")
        # check image: removed pixels in magenta over the original
        chk = rgb.copy()
        chk[erase] = (255, 0, 255)
        chk[(alpha < 0.5) & ~erase] = (chk[(alpha < 0.5) & ~erase] * 0.35 + np.array([0, 200, 255]) * 0.65).astype(np.uint8)
        Image.fromarray(chk).save(chk_dir / f"{coat}_check.jpg", quality=92)
        facts_dst = out_dir / "facts.txt"
        facts_src = ROOT / "input" / "coats" / coat / "facts.txt"
        if not facts_dst.exists() and facts_src.exists():
            shutil.copy(facts_src, facts_dst)
        (out_dir / "front.json").write_text(json.dumps({
            "source": str(src.relative_to(ROOT)),
            "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
            "size": list(img.size),
            "method": "BiRefNet_HR-matting alpha x erase regions (prep_masks.json); removed areas set to white; no repainting",
            "erase_regions": regions.get(coat, []),
            "erased_pixels": int(erase.sum()),
        }, indent=2))
        print(f"{coat}: {img.size}, erased {int(erase.sum())} px by regions -> {out_dir / 'front.png'}")


if __name__ == "__main__":
    main()
