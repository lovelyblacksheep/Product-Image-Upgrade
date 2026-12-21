"""Processing of the REAL product photos (no AI changes the pixels here).

- Cut-out photos (front / side / back for clothes; every photo for general products): the BiRefNet matte
  is used as it is (soft edges, holes and thin parts are kept; it is never thresholded). The product is
  centred on the type's canvas with the same margins for every product, and written twice: on white
  (JPEG) and on transparent (PNG).
- Edge colours: where the matte is partly transparent, the old background shines through the photo's
  pixels. Those edge pixels get an estimated foreground colour (blur-fusion, plain code), so no halo
  of the old background shows on white, black or green. Pixels with a full matte stay exactly the
  photo's own pixels.
- Close-ups: crop and resize only, background kept (unless you choose to cut one out).
- Never upscaled silently: a photo too small for the frame stays at its own size and is flagged.
- Colours are not changed; the ICC profile is kept in the JPEG (quality 95, no chroma subsampling).
"""
import numpy as np
from PIL import Image, ImageOps

# clothes canvas (the size FLUX's "large" thumbnail has, so 01 and 02 line up); other types set their own
CANVAS = (1280, 1664)
MARGIN_X = 0.07
MARGIN_Y = 0.05
WHITE = (255, 255, 255)
JPEG = dict(quality=95, subsampling=0, optimize=True)


def open_photo(path):
    """Photo after EXIF rotation, RGB, plus its ICC profile (kept for export)."""
    with Image.open(path) as im:
        icc = im.info.get("icc_profile")
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, WHITE + (255,))
            im = Image.alpha_composite(bg, rgba)
        return im.convert("RGB"), icc


def bbox(alpha: np.ndarray, thr=0.5):
    ys, xs = np.where(alpha >= thr)
    if len(xs) == 0:
        raise ValueError("The cutout is empty: nothing was kept. Fix the cutout with the brush.")
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


# ------------------------------------------------------------------ foreground colour at soft edges

def _box(x, r):
    """Mean over a (2r+1) square, clipped at the borders (integral image)."""
    H, W = x.shape[:2]
    pad = ((1, 0), (1, 0)) + ((0, 0),) * (x.ndim - 2)
    ii = np.pad(x.astype(np.float64), pad).cumsum(0).cumsum(1)
    y0, y1 = np.clip(np.arange(H) - r, 0, H), np.clip(np.arange(H) + r + 1, 0, H)
    x0, x1 = np.clip(np.arange(W) - r, 0, W), np.clip(np.arange(W) + r + 1, 0, W)
    s = ii[y1][:, x1] - ii[y0][:, x1] - ii[y1][:, x0] + ii[y0][:, x0]
    n = ((y1 - y0)[:, None] * (x1 - x0)[None, :]).astype(np.float64)
    if x.ndim == 3:
        n = n[..., None]
    return (s / n).astype(np.float32)


def _fusion(img, F, B, a, r):
    a3 = a[..., None]
    ba = _box(a, r)[..., None]
    bF = _box(F * a3, r) / (ba + 1e-5)
    bB = _box(B * (1 - a3), r) / ((1 - ba) + 1e-5)
    F = bF + a3 * (img - a3 * bF - (1 - a3) * bB)
    return np.clip(F, 0, 1), bB


def estimate_foreground(img: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Blur-fusion foreground estimate (Germer et al. 2020). img HxWx3 in [0,1]; where alpha == 1 the
    result equals img exactly."""
    F, B = _fusion(img, img, img, alpha, 90)
    F, _ = _fusion(img, F, B, alpha, 6)
    full = alpha >= 0.999
    F[full] = img[full]
    return F


# ------------------------------------------------------------------ cut out + centre

def place(img: Image.Image, alpha: np.ndarray, canvas=CANVAS, margin_x=MARGIN_X, margin_y=MARGIN_Y,
          allow_upscale=False, center=True):
    """Product on white (RGB) and on transparent (RGBA). With center: centred on `canvas` with the margins,
    never enlarged unless allowed. Without: the photo's own framing and size.
    Returns (white, rgba, info)."""
    x0, y0, x1, y1 = bbox(alpha)
    # work on the product plus a border (enough for the edge-colour estimate)
    pad = 100
    cx0, cy0 = max(0, x0 - pad), max(0, y0 - pad)
    cx1, cy1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
    rgb = np.asarray(img.crop((cx0, cy0, cx1, cy1))).astype(np.float32) / 255
    a = alpha[cy0:cy1, cx0:cx1].astype(np.float32)
    F = estimate_foreground(rgb, a)
    Fim = Image.fromarray((F * 255).round().clip(0, 255).astype(np.uint8), "RGB")
    aim = Image.fromarray((a * 255).round().clip(0, 255).astype(np.uint8), "L")
    info = {"coat_box": [x0, y0, x1, y1]}
    if center:
        # only the product box is placed (the border was just for the estimate)
        box = (x0 - cx0, y0 - cy0, x1 - cx0, y1 - cy0)
        Fim, aim = Fim.crop(box), aim.crop(box)
        W, H = canvas
        bw, bh = W * (1 - 2 * margin_x), H * (1 - 2 * margin_y)
        need = min(bw / (x1 - x0), bh / (y1 - y0))
        scale = need if (need <= 1 or allow_upscale) else 1.0
        info.update(scale=round(scale, 4), scale_needed=round(need, 4), upscaled=scale > 1,
                    too_small=need > 1 and not allow_upscale)
        if scale != 1:
            size = (max(1, round(Fim.width * scale)), max(1, round(Fim.height * scale)))
            Fim = Fim.resize(size, Image.Resampling.LANCZOS)
            aim = aim.resize(size, Image.Resampling.LANCZOS)
        px, py = (W - Fim.width) // 2, (H - Fim.height) // 2
        info["placed"] = [px, py, Fim.width, Fim.height]
        size, at = canvas, (px, py)
    else:
        info.update(scale=1.0, scale_needed=1.0, upscaled=False, too_small=False, centered=False)
        size, at = img.size, (cx0, cy0)
        info["placed"] = [cx0, cy0, Fim.width, Fim.height]
    white = Image.new("RGB", size, WHITE)
    white.paste(Fim, at, aim)
    rgba = Image.new("RGBA", size, (255, 255, 255, 0))
    layer = Fim.convert("RGBA")
    layer.putalpha(aim)
    rgba.paste(layer, at)
    return white, rgba, info


def standard_cutout(img: Image.Image, alpha: np.ndarray, allow_upscale=False, canvas=CANVAS,
                    margin_x=MARGIN_X, margin_y=MARGIN_Y):
    """Product on white, centred on the canvas with the margins. Returns (image, info)."""
    white, _, info = place(img, alpha, canvas, margin_x, margin_y, allow_upscale)
    return white, info


# ------------------------------------------------------------------ checks on a cutout

def _lab(rgb):
    from app.colormatch import rgb_to_lab
    return rgb_to_lab(rgb)


def cutout_flags(img: Image.Image, alpha: np.ndarray, checks: dict):
    """Problems a person should look at: product touching the photo edge, low contrast with the
    background, a nearly empty cutout. Returns a list of {code, msg}."""
    flags = []
    s = min(1.0, 1024 / max(img.size))
    if s < 1:
        size = (max(1, round(img.width * s)), max(1, round(img.height * s)))
        small = img.resize(size, Image.Resampling.BILINEAR)
        a = np.asarray(Image.fromarray((alpha * 255).astype(np.uint8)).resize(size, Image.Resampling.BILINEAR)) / 255.0
    else:
        small, a = img, alpha
    fg = a > 0.5
    share = float(fg.mean())
    if share < checks.get("nearly_empty_fraction", 0.01):
        flags.append({"code": "nearly_empty", "msg": f"Nearly empty cutout: the product covers only {share:.1%} of the photo."})
        return flags
    lim = checks.get("edge_touch_fraction", 0.02)
    sides = [n for n, edge in (("top", a[0, :]), ("bottom", a[-1, :]), ("left", a[:, 0]), ("right", a[:, -1]))
             if (edge > 0.5).mean() > lim]
    if sides:
        flags.append({"code": "touches_edge", "msg": "The product touches the photo edge (" + ", ".join(sides) +
                      "): part of it may be cut off in the photo."})
    core, bg = a > 0.95, a < 0.05
    rgb = np.asarray(small).astype(np.float32) / 255
    if core.sum() > 50 and bg.sum() > 50:
        lab = _lab(rgb)
        de = float(np.linalg.norm(np.median(lab[core], 0) - np.median(lab[bg], 0)))
        unsure = float(((a > 0.1) & (a < 0.9)).sum() / max(1, fg.sum()))
        why = []
        if de < checks.get("low_contrast_delta_e", 12):
            why.append(f"product and background colours are close (difference {de:.0f})")
        if unsure > checks.get("uncertain_edge_share", 0.25):
            why.append(f"{unsure:.0%} of the cutout is unsure (half-transparent)")
        if why:
            flags.append({"code": "low_contrast", "msg": "Low contrast: " + "; ".join(why) + ". Check the cutout."})
    return flags


# ------------------------------------------------------------------ close-ups

def default_crop(w, h, canvas=CANVAS):
    """The largest centred box with the canvas aspect."""
    ar = canvas[0] / canvas[1]
    if w / h > ar:
        cw, ch = round(h * ar), h
    else:
        cw, ch = w, round(w / ar)
    return [(w - cw) // 2, (h - ch) // 2, (w - cw) // 2 + cw, (h - ch) // 2 + ch]


def closeup(img: Image.Image, box=None, allow_upscale=False, canvas=CANVAS):
    """Crop (box in photo pixels, default: centred, canvas aspect) and shrink to the canvas if larger.
    No background removal. Smaller crops keep their own size unless you allow enlarging."""
    box = box or default_crop(img.width, img.height, canvas)
    x0, y0, x1, y1 = [int(v) for v in box]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(img.width, x1), min(img.height, y1)
    if x1 - x0 < 16 or y1 - y0 < 16:
        raise ValueError("The crop is too small.")
    crop = img.crop((x0, y0, x1, y1))
    need = min(canvas[0] / crop.width, canvas[1] / crop.height)
    scale = need if (need <= 1 or allow_upscale) else 1.0
    if scale != 1:
        crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                           Image.Resampling.LANCZOS)
    return crop, {"crop": [x0, y0, x1, y1], "scale": round(scale, 4), "scale_needed": round(need, 4),
                  "upscaled": scale > 1, "too_small": need > 1 and not allow_upscale}


def save_jpeg(img: Image.Image, path, icc=None):
    kw = dict(JPEG)
    if icc:
        kw["icc_profile"] = icc
    tmp = path.with_suffix(".part.jpg")
    img.save(tmp, "JPEG", **kw)
    tmp.replace(path)


def save_png(img: Image.Image, path, icc=None):
    kw = {"optimize": False, "compress_level": 6}
    if icc:
        kw["icc_profile"] = icc
    tmp = path.with_suffix(".part.png")
    img.save(tmp, "PNG", **kw)
    tmp.replace(path)


def mask_to_alpha(path):
    with Image.open(path) as m:
        return np.asarray(m.convert("L")).astype(np.float32) / 255
