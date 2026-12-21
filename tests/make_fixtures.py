"""Make synthetic test patterns to check generate.py's plumbing (ordering,
EXIF rotation, image limits, back-view rules, resume). These are geometric
patterns, not coat photos, and they are written to tests/fixtures, never to
./input. Results from them say nothing about coat accuracy."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "fixtures"


def pattern(size, color, label):
    im = Image.new("RGB", size, (235, 235, 235))
    d = ImageDraw.Draw(im)
    w, h = size
    d.rectangle([w * 0.3, h * 0.1, w * 0.7, h * 0.9], fill=color)
    d.text((10, 10), label, fill=(0, 0, 0))
    return im


def main():
    m, c = OUT / "mannequins", OUT / "coats"
    for p in (m, c / "patA", c / "patB"):
        p.mkdir(parents=True, exist_ok=True)
    # Portrait mannequin stored sideways with EXIF orientation 6 (rotate 90 CW
    # on display): generate.py must output a portrait image.
    side = pattern((1280, 960), (90, 90, 90), "front_01 stored sideways")
    exif = Image.Exif()
    exif[0x0112] = 6
    side.save(m / "front_01.jpg", exif=exif.tobytes(), quality=92)
    pattern((768, 1024), (60, 60, 60), "back_01").save(m / "back_01.jpg", quality=92)
    pattern((800, 1000), (30, 60, 140), "patA front").save(c / "patA" / "front.jpg")
    pattern((800, 1000), (30, 60, 140), "patA back").save(c / "patA" / "back.jpg")
    for i in range(1, 5):  # 4 front close-ups: flux2 must drop 2 of them
        pattern((400, 400), (30, 60, 140), f"closeup {i}").save(c / "patA" / f"detail_{i}.jpg")
    pattern((400, 400), (30, 60, 140), "back closeup").save(c / "patA" / "back_detail_1.jpg")
    pattern((800, 1000), (150, 40, 40), "patB front only").save(c / "patB" / "front.jpg")
    print("fixtures in", OUT)


if __name__ == "__main__":
    main()
