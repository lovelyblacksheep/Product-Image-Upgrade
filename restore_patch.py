"""Replace the AI-drawn round patch and small label on a generated image with
the real ones cut from the original coat photo.

Position, size, tilt and foreshortening come from an ellipse fitted to the
AI patch's red ring; the in-plane rotation is the one whose real patch best
matches the AI patch; lighting is matched from the fabric around each part.
A part is SKIPPED (left as generated) when it looks folded, cut off or
partly hidden: its outline is not a clean ellipse / rectangle, or it is
strongly foreshortened, or no good match is found.

The generated image is never changed; the result is written next to the
other restored files with a JSON report and a before/after crop.

    python restore_patch.py --photo input/coats/brown_parka/front.jpg \
        output/run3/flux3_pup_frontonly/brown_parka/front_smooth_01__seed2.png ...
"""
import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent

# Where the label sits in the coat photo, as a search window in fractions of
# the photo (left, top, right, bottom). brown_parka: lower-right pocket flap.
PHOTO_LABEL_WINDOW = {"brown_parka": (0.62, 0.66, 0.86, 0.78)}

# Skip thresholds
MIN_ELLIPSE_IOU = 0.90     # outline must be a clean ellipse (no fold / occlusion)
MIN_RING_COVERAGE = 0.90  # share of the ring's 36 sectors that show red (gaps = hidden/folded)
MIN_AXIS_RATIO = 0.60      # minor/major; lower = turned or folded too far
MIN_PATCH_NCC = 0.30
COVER = 1.06               # real patch drawn this much larger than the AI one
LABEL_COVER = 1.15


def lum(img):
    return cv2.cvtColor(img, cv2.COLOR_RGB2GRAY).astype(np.float32)


def red_disc(img, roi=None):
    """Largest red-ringed disc: (contour, filled mask) or (None, None)."""
    a = img.astype(np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = ((r > 130) & (r - g > 55) & (r - b > 40)).astype(np.uint8)
    if roi is not None:
        x0, y0, x1, y1 = roi
        keep = np.zeros_like(m)
        keep[y0:y1, x0:x1] = 1
        m &= keep
    # The ring is broken by white lettering and leaves: join its arcs with a
    # dilation sized to the image, take the biggest group, then outline the
    # group's original red pixels with their convex hull.
    k = max(7, int(round(img.shape[1] / 60)) | 1)
    grown = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(grown)
    if n < 2:
        return None, None
    big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    ys, xs = np.nonzero((lab == big) & (m > 0))
    if len(xs) < 50:
        return None, None
    c = cv2.convexHull(np.stack([xs, ys], 1).astype(np.int32).reshape(-1, 1, 2))
    if cv2.contourArea(c) < 300 or len(c) < 5:
        return None, None
    disc = np.zeros(m.shape, np.uint8)
    cv2.drawContours(disc, [c], -1, 1, -1)
    return c, disc


def ellipse_mask(shape, ell, scale=1.0):
    (cx, cy), (w, h), ang = ell
    m = np.zeros(shape[:2], np.uint8)
    cv2.ellipse(m, ((cx, cy), (w * scale, h * scale), ang), 1, -1)
    return m


def iou(a, b):
    return float((a & b).sum()) / max(1, float((a | b).sum()))


def ellipse_matrix(ell):
    """2x2 matrix mapping the unit circle onto the ellipse (no translation)."""
    (cx, cy), (w, h), ang = ell
    t = math.radians(ang)
    R = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return R @ np.diag([w / 2, h / 2])


def rot(deg):
    t = math.radians(deg)
    return np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])


def affine_photo_to_result(ell_p, ell_r, psi, cover):
    Mp, Mr = ellipse_matrix(ell_p), ellipse_matrix(ell_r) * cover
    L = Mr @ rot(psi) @ np.linalg.inv(Mp)
    cp, cr = np.array(ell_p[0]), np.array(ell_r[0])
    return np.hstack([L, (cr - L @ cp)[:, None]])


def prefilter(photo, scale):
    """Blur before shrinking so the warped patch has no aliasing."""
    if scale >= 1:
        return photo
    s = 0.45 / scale
    return cv2.GaussianBlur(photo, (0, 0), s)


def ring_stats(img, inner_mask, outer_mask):
    ring = (outer_mask > 0) & (inner_mask == 0)
    px = img[ring].astype(np.float32)
    return np.median(px, axis=0), ring


def shading_plane(img, ring):
    """Fit luminance = a + b*x + c*y on the ring; return a normalized plane image."""
    ys, xs = np.nonzero(ring)
    L = lum(img)[ys, xs]
    A = np.stack([np.ones_like(xs), xs, ys], 1).astype(np.float64)
    coef, *_ = np.linalg.lstsq(A, L, rcond=None)
    H, W = img.shape[:2]
    yy, xx = np.mgrid[0:H, 0:W]
    plane = coef[0] + coef[1] * xx + coef[2] * yy
    return (plane / max(1e-6, np.median(L))).astype(np.float32)


def composite(base, warped, alpha):
    a = alpha[..., None]
    return np.clip(base.astype(np.float32) * (1 - a) + warped * a, 0, 255).astype(np.uint8)


def light_match(photo, result, warped, inner_p, outer_p, inner_r, outer_r, region):
    """Per-channel gain from the fabric around the part, plus the result's
    shading gradient divided by the photo's (both measured on the fabric)."""
    med_p, ring_p = ring_stats(photo, inner_p, outer_p)
    med_r, ring_r = ring_stats(result, inner_r, outer_r)
    gain = med_r / np.maximum(med_p, 1)
    out = warped * gain[None, None, :]
    plane_r = shading_plane(result, ring_r)
    out *= plane_r[..., None] / max(1e-6, float(np.median(plane_r[region > 0])))
    return out, gain.tolist()


# ------------------------------------------------------------------ patch

def ring_coverage(img, ell, sectors=36):
    """Share of angular sectors of the outer ring band that contain red."""
    a = img.astype(np.int16)
    red = (a[..., 0] > 130) & (a[..., 0] - a[..., 1] > 55) & (a[..., 0] - a[..., 2] > 40)
    band = (ellipse_mask(img.shape, ell, 1.02) > 0) & (ellipse_mask(img.shape, ell, 0.80) == 0)
    ys, xs = np.nonzero(band & red)
    if len(xs) == 0:
        return 0.0
    ang = (np.degrees(np.arctan2(ys - ell[0][1], xs - ell[0][0])) + 360) % 360
    return len(np.unique((ang // (360 / sectors)).astype(int))) / sectors


def find_patch(img):
    c, disc = red_disc(img)
    if c is None:
        return None, {"skip": "no red-ringed patch found"}
    ell = cv2.fitEllipse(c)
    em = ellipse_mask(img.shape, ell)
    info = {
        "center": [round(ell[0][0], 1), round(ell[0][1], 1)],
        "axes": [round(ell[1][0], 1), round(ell[1][1], 1)],
        "angle": round(ell[2], 1),
        "ellipse_iou": round(iou(disc, em), 3),
        "ring_coverage": round(ring_coverage(img, ell), 3),
        "axis_ratio": round(min(ell[1]) / max(ell[1]), 3),
    }
    return ell, info


def patch_skip_reason(info):
    if info["ellipse_iou"] < MIN_ELLIPSE_IOU:
        return f"outline is not a clean ellipse (IoU {info['ellipse_iou']}): folded or partly hidden"
    if info["ring_coverage"] < MIN_RING_COVERAGE:
        return f"ring has gaps (coverage {info['ring_coverage']}): folded or partly hidden"
    if info["axis_ratio"] < MIN_AXIS_RATIO:
        return f"strongly foreshortened (axis ratio {info['axis_ratio']}): folded or turned away"
    return None


def restore_patch(photo, result, ell_p):
    ell_r, info = find_patch(result)
    if ell_r is None:
        return result, info
    reason = patch_skip_reason(info)
    if reason:
        info["skip"] = reason
        return result, info
    scale = (max(ell_r[1]) / max(ell_p[1]))
    src = prefilter(photo, scale)
    H, W = result.shape[:2]
    disc_r = ellipse_mask(result.shape, ell_r)
    target = lum(result)
    best = (-2, 0)
    for psi in range(-45, 46):
        A = affine_photo_to_result(ell_p, ell_r, psi, 1.0)
        w = cv2.warpAffine(lum(src), A, (W, H), flags=cv2.INTER_LINEAR)
        a, b = w[disc_r > 0], target[disc_r > 0]
        ncc = float(np.corrcoef(a, b)[0, 1])
        if ncc > best[0]:
            best = (ncc, psi)
    info["rotation_deg"], info["match_ncc"] = best[1], round(best[0], 3)
    if best[0] < MIN_PATCH_NCC:
        info["skip"] = f"no reliable match (NCC {best[0]:.2f})"
        return result, info
    A = affine_photo_to_result(ell_p, ell_r, best[1], COVER)
    warped = cv2.warpAffine(src.astype(np.float32), A, (W, H), flags=cv2.INTER_LINEAR)
    m_p = ellipse_mask(photo.shape, ell_p, 0.985)
    alpha = cv2.warpAffine(m_p.astype(np.float32), A, (W, H), flags=cv2.INTER_LINEAR)
    alpha = cv2.GaussianBlur(alpha, (0, 0), 0.8)
    covered = float((alpha[disc_r > 0] > 0.5).mean())
    info["ai_patch_covered"] = round(covered, 3)
    warped, gain = light_match(photo, result, warped,
                               ellipse_mask(photo.shape, ell_p, 1.12), ellipse_mask(photo.shape, ell_p, 1.45),
                               ellipse_mask(result.shape, ell_r, 1.15), ellipse_mask(result.shape, ell_r, 1.5),
                               disc_r)
    info["light_gain_rgb"] = [round(g, 3) for g in gain]
    info["replaced"] = True
    return composite(result, warped, alpha), info


# ------------------------------------------------------------------ label

def order_quad(pts):
    """Corners as tl, tr, br, bl with the long side horizontal."""
    pts = np.array(pts, np.float32)
    c = pts.mean(0)
    ang = np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0])
    pts = pts[np.argsort(ang)]                 # clockwise from left-ish
    tl = int(np.argmin(pts.sum(1)))
    pts = np.roll(pts, -tl, 0)                 # tl, tr, br, bl
    if np.linalg.norm(pts[1] - pts[0]) < np.linalg.norm(pts[3] - pts[0]):
        pts = np.roll(pts, -1, 0)              # make tl->tr the long side
    return pts


def find_label(img, window, expected_area=None):
    """Dark rectangular label in window (x0, y0, x1, y1): (quad, info) or (None, info)."""
    x0, y0, x1, y1 = [int(v) for v in window]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(img.shape[1], x1), min(img.shape[0], y1)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        return None, {"skip": "label search window is outside the image"}
    L = lum(crop)
    k = max(3, int(round(min(crop.shape[:2]) * 0.03)) | 1)
    cands = []
    # The label is near-black; fabric folds can be almost as dark. Try a
    # range of thresholds and keep the cleanest label-shaped rectangle.
    for thr in (22, 28, 34, 40, 46, 52):
        m = (L < thr).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cs:
            area = cv2.contourArea(c)
            if area < 40:
                continue
            (cx, cy), (w, h), a = cv2.minAreaRect(c)
            long_, short = max(w, h), min(w, h)
            if short < 3:
                continue
            aspect, rect = long_ / short, area / (w * h)
            if expected_area and not (0.4 * expected_area <= w * h <= 2.5 * expected_area):
                continue
            if 1.8 <= aspect <= 5.5 and rect >= 0.70:
                cands.append((rect * math.sqrt(area), c, aspect, rect, thr))
    if not cands:
        return None, {"skip": "no clean dark rectangle found: label hidden, folded or missing"}
    score, c, aspect, rect, thr = max(cands, key=lambda t: t[0])
    box = cv2.boxPoints(cv2.minAreaRect(c)) + np.array([x0, y0], np.float32)
    quad = order_quad(box)
    return quad, {"quad": quad.round(1).tolist(), "aspect": round(aspect, 2), "rectangularity": round(rect, 2),
                  "dark_threshold": thr}


def scale_quad(q, s):
    c = q.mean(0)
    return (q - c) * s + c


def quad_mask(shape, q):
    m = np.zeros(shape[:2], np.uint8)
    cv2.fillConvexPoly(m, q.round().astype(np.int32), 1)
    return m


def restore_label(photo, result, ell_p, ell_r, label_p):
    if ell_r is None:
        return result, {"skip": "patch not found, so the label cannot be located"}
    # Expected label position: same offset from the patch as in the photo,
    # measured in patch radii.
    rp, rr = max(ell_p[1]) / 2, max(ell_r[1]) / 2
    off = (label_p.mean(0) - np.array(ell_p[0])) / rp
    exp = np.array(ell_r[0]) + off * rr
    win = (exp[0] - 2.2 * rr, exp[1] - 1.6 * rr, exp[0] + 2.2 * rr, exp[1] + 1.6 * rr)
    area_p = np.linalg.norm(label_p[1] - label_p[0]) * np.linalg.norm(label_p[3] - label_p[0])
    quad_r, info = find_label(result, win, expected_area=area_p * (rr / rp) ** 2)
    info["search_window"] = [round(v) for v in win]
    if quad_r is None:
        return result, info
    ar_p = np.linalg.norm(label_p[1] - label_p[0]) / np.linalg.norm(label_p[3] - label_p[0])
    ar_r = np.linalg.norm(quad_r[1] - quad_r[0]) / np.linalg.norm(quad_r[3] - quad_r[0])
    info["aspect_photo_vs_result"] = [round(float(ar_p), 2), round(float(ar_r), 2)]
    if not (0.65 <= ar_r / ar_p <= 1.5):
        info["skip"] = "label shape differs too much from the real one: folded or partly hidden"
        return result, info
    dst = scale_quad(quad_r, LABEL_COVER)
    Hm = cv2.getPerspectiveTransform(label_p.astype(np.float32), dst.astype(np.float32))
    H, W = result.shape[:2]
    scale = np.linalg.norm(dst[1] - dst[0]) / np.linalg.norm(label_p[1] - label_p[0])
    src = prefilter(photo, scale)
    warped = cv2.warpPerspective(src.astype(np.float32), Hm, (W, H), flags=cv2.INTER_LINEAR)
    alpha = cv2.warpPerspective(quad_mask(photo.shape, label_p).astype(np.float32), Hm, (W, H))
    alpha = cv2.GaussianBlur(alpha, (0, 0), 0.7)
    region = quad_mask(result.shape, dst)
    warped, gain = light_match(photo, result, warped,
                               quad_mask(photo.shape, scale_quad(label_p, 1.3)),
                               quad_mask(photo.shape, scale_quad(label_p, 1.9)),
                               quad_mask(result.shape, scale_quad(dst, 1.25)),
                               quad_mask(result.shape, scale_quad(dst, 1.8)), region)
    info["light_gain_rgb"] = [round(g, 3) for g in gain]
    info["replaced"] = True
    return composite(result, warped, alpha), info


# ------------------------------------------------------------------ main

def before_after(before, after, boxes, path):
    tiles = []
    for (x0, y0, x1, y1) in boxes:
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(before.shape[1], int(x1)), min(before.shape[0], int(y1))
        b, a = before[y0:y1, x0:x1], after[y0:y1, x0:x1]
        s = 320 / max(1, b.shape[0])
        size = (max(1, int(b.shape[1] * s)), 320)
        tiles += [cv2.resize(b, size, interpolation=cv2.INTER_LANCZOS4),
                  np.full((320, 8, 3), 255, np.uint8),
                  cv2.resize(a, size, interpolation=cv2.INTER_LANCZOS4),
                  np.full((320, 24, 3), 255, np.uint8)]
    cv2.imwrite(str(path), cv2.cvtColor(np.hstack(tiles), cv2.COLOR_RGB2BGR))


def read_rgb(p):
    return cv2.cvtColor(cv2.imread(str(p), cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images", nargs="+")
    ap.add_argument("--photo", required=True, help="the coat's front.jpg")
    ap.add_argument("--out-dir", default=str(ROOT / "output" / "restored"))
    args = ap.parse_args()

    photo_path = Path(args.photo)
    coat = photo_path.parent.name
    photo = read_rgb(photo_path)
    ell_p, pinfo = find_patch(photo)
    if ell_p is None or patch_skip_reason(pinfo):
        raise SystemExit(f"cannot find a clean patch in the coat photo: {pinfo}")
    H, W = photo.shape[:2]
    lw = PHOTO_LABEL_WINDOW.get(coat)
    label_p, linfo = (None, {"skip": f"no label window set for {coat}"}) if lw is None else \
        find_label(photo, (lw[0] * W, lw[1] * H, lw[2] * W, lw[3] * H))
    print("photo patch:", pinfo, "\nphoto label:", linfo)

    out_dir = Path(args.out_dir) / coat
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in args.images:
        p = Path(p)
        before = read_rgb(p)
        after, patch_info = restore_patch(photo, before, ell_p)
        ell_r, _ = find_patch(before)
        if label_p is not None:
            after, label_info = restore_label(photo, after, ell_p, ell_r, label_p)
        else:
            label_info = {"skip": "label not found in the coat photo"}
        stem = p.stem + "__restored"
        out = out_dir / f"{stem}.png"
        cv2.imwrite(str(out), cv2.cvtColor(after, cv2.COLOR_RGB2BGR))
        boxes = []
        if ell_r is not None:
            (cx, cy), (w, h), _ = ell_r
            r = max(w, h)
            boxes.append((cx - r, cy - r, cx + r, cy + r))
        if "quad" in label_info:
            q = np.array(label_info["quad"])
            c, r = q.mean(0), np.linalg.norm(q[1] - q[0]) * 1.4
            boxes.append((c[0] - r, c[1] - r * 0.8, c[0] + r, c[1] + r * 0.8))
        if boxes:
            before_after(before, after, boxes, out_dir / f"{stem}__before_after.jpg")
        rep = {"source_image": str(p), "unchanged_original": str(p), "restored": str(out),
               "coat_photo": str(photo_path), "photo_patch": pinfo, "photo_label": linfo,
               "patch": patch_info, "label": label_info}
        (out_dir / f"{stem}.json").write_text(json.dumps(rep, indent=2))
        print(f"{p.name}: patch {'replaced' if patch_info.get('replaced') else 'SKIPPED: ' + patch_info.get('skip', '')}; "
              f"label {'replaced' if label_info.get('replaced') else 'SKIPPED: ' + label_info.get('skip', '')}")


if __name__ == "__main__":
    main()
