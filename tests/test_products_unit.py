"""CPU unit tests for sorting and the real-photo processing.

    python tests/test_products_unit.py

Sorting is tested on a temporary copy of input/coats/red_coat plus three copies made from one of its
photos (a 300 px thumbnail, a re-saved JPEG, an exact copy): test fixtures for the duplicate code only,
written to a temp folder, never to ./input.
"""
import io
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import processing as proc, profiles as P

ok = 0


def check(cond, what):
    global ok
    if not cond:
        raise AssertionError(what)
    ok += 1
    print("  ok:", what)


def test_sort():
    print("sorting")
    src = ROOT / "input" / "coats" / "red_coat"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        for p in src.iterdir():
            shutil.copy(p, td / p.name)
        base = Image.open(src / "s-l1600.jpg").convert("RGB")
        base.resize((300, 300), Image.Resampling.LANCZOS).save(td / "thumb_small.jpg", quality=90)
        base.save(td / "resaved.jpg", quality=70)
        shutil.copy(src / "s-l1600.jpg", td / "zz_exact_copy.jpg")
        shutil.copy(ROOT / "input" / "coats" / "black_puffer" / "detail_1.jpg", td / "puffer_crop.jpg")
        Image.new("RGB", (150, 180), "red").save(td / "tiny.jpg")
        photos = [{"file": p.name, "name": p.name, "path": p, "sha256": P.sha256_bytes(p.read_bytes())}
                  for p in sorted(td.iterdir())]
        res = {d["name"]: d for d in P.sort_photos(photos)}
        for n, d in res.items():
            print(f"    {n:22s} {d['status']:8s} {d['reason'] or ''}")
        check(res["thumb_small.jpg"]["status"] == "skipped" and "thumbnail of" in res["thumb_small.jpg"]["reason"],
              "300 px copy is skipped as a thumbnail of the big photo")
        check(res["resaved.jpg"]["status"] == "skipped" and "near-duplicate" in res["resaved.jpg"]["reason"],
              "re-saved JPEG is skipped as a near-duplicate")
        check(res["zz_exact_copy.jpg"]["status"] == "skipped" and "exact copy" in res["zz_exact_copy.jpg"]["reason"],
              "exact copy is skipped")
        check(res["tiny.jpg"]["status"] == "skipped" and "thumbnail" in res["tiny.jpg"]["reason"],
              "150 px image is skipped as a thumbnail")
        check(all(res[n]["status"] == "kept" for n in ("s-l1600.jpg", "s-l1600 (1).jpg", "s-l1600 (2).jpg",
                                                         "s-l1600 (3).jpg", "s-l1600 (4).jpg", "puffer_crop.jpg")),
              "the 5 real red_coat photos and an unrelated crop are kept")
        # limit of 8
        for i in range(6):
            Image.fromarray(np.random.RandomState(i).randint(0, 255, (600, 500, 3), dtype=np.uint8)).save(td / f"n{i}.png")
        photos = [{"file": p.name, "name": p.name, "path": p, "sha256": P.sha256_bytes(p.read_bytes())}
                  for p in sorted(td.iterdir())]
        res = P.sort_photos(photos)
        check(sum(d["status"] == "kept" for d in res) == 8 and
              any("over the 8-photo limit" in (d["reason"] or "") for d in res), "at most 8 photos are kept")


def test_processing():
    print("processing")
    rng = np.random.RandomState(0)
    img = Image.fromarray(rng.randint(0, 255, (1500, 1000, 3), dtype=np.uint8))
    a = np.zeros((1500, 1000), np.float32)
    a[200:1400, 300:800] = 1.0
    out, info = proc.standard_cutout(img, a)
    check(out.size == proc.CANVAS, "cutout is on the standard canvas")
    check(not info["upscaled"] and info["too_small"], "a coat smaller than the frame is NOT enlarged and is flagged")
    x, y, w, h = info["placed"]
    src = np.asarray(img)[200:1400, 300:800]
    dst = np.asarray(out)[y:y + h, x:x + w]
    check(info["scale"] == 1 and np.array_equal(src, dst), "inside the mask the pixels are the photo's own pixels (no colour change)")
    check(abs((x + w / 2) - proc.CANVAS[0] / 2) <= 1 and abs((y + h / 2) - proc.CANVAS[1] / 2) <= 1, "centred")
    check(np.all(np.asarray(out)[:y] == 255), "white background")
    big = img.resize((3000, 4500))
    a2 = np.zeros((4500, 3000), np.float32)
    a2[300:4200, 600:2400] = 1
    out2, info2 = proc.standard_cutout(big, a2)
    x, y, w, h = info2["placed"]
    check(info2["scale"] < 1 and abs(y - proc.CANVAS[1] * proc.MARGIN_Y) <= 1, "a big coat is shrunk to the standard top/bottom margin")
    out3, info3 = proc.standard_cutout(img, a, allow_upscale=True)
    check(info3["upscaled"] and not info3["too_small"], "enlarged only when allowed")
    c, ci = proc.closeup(Image.new("RGB", (1600, 1600), (200, 10, 10)))
    check(abs(c.width / c.height - proc.CANVAS[0] / proc.CANVAS[1]) < 0.01 and c.getpixel((5, 5)) == (200, 10, 10),
          "close-up: centred crop with the canvas aspect, colour unchanged")
    c2, ci2 = proc.closeup(Image.new("RGB", (400, 500), (1, 2, 3)))
    check(c2.height == 500 and c2.width <= 400 and ci2["too_small"] and not ci2["upscaled"],
          f"a small close-up is cropped to the canvas aspect but keeps its own size, not enlarged ({c2.size})")
    with tempfile.TemporaryDirectory() as td:
        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        pth = Path(td) / "x.jpg"
        proc.save_jpeg(out, pth, icc)
        with Image.open(pth) as im:
            check(im.info.get("icc_profile") == icc, "the photo's ICC colour profile is kept in the JPEG")


if __name__ == "__main__":
    test_sort()
    test_processing()
    print(f"ALL PASSED ({ok} checks)")
