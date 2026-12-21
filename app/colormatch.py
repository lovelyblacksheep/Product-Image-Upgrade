"""Match the coat colour of the approved FLUX thumbnail to the real front photo. Plain code, no model.

1. Both images: the coat area is the middle of the cutout (torso box inside the matte), where the coat
   fills the frame; the mannequin's head, hands and trousers are outside that box. Inside it, the typical
   coat colour is the median Lab colour of the pixels close to the box's median (so a patch, zip or
   shadow does not move it).
2. Shift = real - thumbnail, in Lab, each channel limited (max_dL, max_da, max_db). A larger difference
   is only partly corrected and flagged.
3. The shift is applied to the thumbnail's pixels that have the coat's colour (soft weight by colour
   distance, times the matte), so the white mannequin, the trousers and the background stay as they are.
"""
import numpy as np
from PIL import Image

# sRGB D65
_M = np.array([[0.4124564, 0.3575761, 0.1804375],
               [0.2126729, 0.7151522, 0.0721750],
               [0.0193339, 0.1191920, 0.9503041]], dtype=np.float64)
_MI = np.linalg.inv(_M)
_WHITE = np.array([0.95047, 1.0, 1.08883])


def rgb_to_lab(rgb):
    """rgb in [0,1], shape (..., 3) -> Lab."""
    c = np.asarray(rgb, dtype=np.float64)
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = lin @ _M.T / _WHITE
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    L = 116 * f[..., 1] - 16
    a = 500 * (f[..., 0] - f[..., 1])
    b = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], -1)


def lab_to_rgb(lab):
    lab = np.asarray(lab, dtype=np.float64)
    fy = (lab[..., 0] + 16) / 116
    fx = fy + lab[..., 1] / 500
    fz = fy - lab[..., 2] / 200
    f = np.stack([fx, fy, fz], -1)
    xyz = np.where(f > 6 / 29, f ** 3, 3 * (6 / 29) ** 2 * (f - 4 / 29)) * _WHITE
    lin = xyz @ _MI.T
    lin = np.clip(lin, 0, 1)
    c = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return np.clip(c, 0, 1)


def torso_box(alpha):
    ys, xs = np.where(alpha > 0.5)
    if len(xs) == 0:
        raise ValueError("The cutout is empty.")
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    w, h = x1 - x0, y1 - y0
    return int(x0 + 0.30 * w), int(y0 + 0.22 * h), int(x0 + 0.70 * w), int(y0 + 0.58 * h)


def coat_colour(img: Image.Image, alpha: np.ndarray):
    """Typical coat colour (Lab) and how many pixels it is based on."""
    x0, y0, x1, y1 = torso_box(alpha)
    rgb = np.asarray(img.convert("RGB").crop((x0, y0, x1, y1))).astype(np.float64) / 255
    a = alpha[y0:y1, x0:x1]
    lab = rgb_to_lab(rgb)[a > 0.95]
    if len(lab) < 100:
        raise ValueError("Too little of the coat is visible to measure its colour.")
    med = np.median(lab, 0)
    near = lab[np.linalg.norm(lab - med, axis=1) < 15]
    if len(near) >= 100:
        med = np.median(near, 0)
    return med, int(len(lab))


def match(thumb: Image.Image, alpha_t: np.ndarray, real: Image.Image, alpha_r: np.ndarray, limits: dict):
    """Returns (matched thumbnail RGB image, report)."""
    real_lab, n_r = coat_colour(real, alpha_r)
    th_lab, n_t = coat_colour(thumb, alpha_t)
    want = real_lab - th_lab
    lim = np.array([limits.get("max_dL", 8), limits.get("max_da", 6), limits.get("max_db", 6)], dtype=np.float64)
    shift = np.clip(want, -lim, lim)
    rgb = np.asarray(thumb.convert("RGB")).astype(np.float64) / 255
    lab = rgb_to_lab(rgb)
    dist = np.linalg.norm(lab - th_lab, axis=-1)
    w = np.exp(-(dist / 20.0) ** 2) * np.clip(alpha_t, 0, 1)
    out = lab_to_rgb(lab + w[..., None] * shift)
    matched = Image.fromarray((out * 255).round().clip(0, 255).astype(np.uint8), "RGB")
    after_lab, _ = coat_colour(matched, alpha_t)
    de = lambda x, y: round(float(np.linalg.norm(x - y)), 2)  # noqa: E731
    report = {
        "real_lab": [round(float(v), 2) for v in real_lab],
        "thumbnail_lab_before": [round(float(v), 2) for v in th_lab],
        "thumbnail_lab_after": [round(float(v), 2) for v in after_lab],
        "difference_before": de(real_lab, th_lab), "difference_after": de(real_lab, after_lab),
        "shift_wanted": [round(float(v), 2) for v in want], "shift_applied": [round(float(v), 2) for v in shift],
        "limits": [float(v) for v in lim], "limited": bool(np.any(np.abs(want) > lim)),
        "pixels_measured": {"real": n_r, "thumbnail": n_t},
        "note": "Lab colour difference (CIE76). Below about 2-3 is hard to see.",
    }
    return matched, report
