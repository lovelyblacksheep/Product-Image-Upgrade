"""Draw the detected patch ellipse and label quad on images, for checking restore_patch.py."""
import sys
from pathlib import Path
import cv2, numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import restore_patch as rp
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
photo = rp.read_rgb(sys.argv[2])
for p in sys.argv[2:]:
    im = rp.read_rgb(p)
    ell, info = rp.find_patch(im)
    vis = im.copy()
    if ell is not None:
        cv2.ellipse(vis, ell, (0, 255, 0), 2)
    print(Path(p).name, info)
    cv2.imwrite(str(out / (Path(p).stem + "_dbg.jpg")), cv2.cvtColor(vis, cv2.COLOR_RGB2BGR))

# label search window debug for each result image
lw = rp.PHOTO_LABEL_WINDOW["brown_parka"]
H, W = photo.shape[:2]
qp, _ = rp.find_label(photo, (lw[0]*W, lw[1]*H, lw[2]*W, lw[3]*H))
ellp, _ = rp.find_patch(photo)
for p in sys.argv[3:]:
    im = rp.read_rgb(p); ell, _ = rp.find_patch(im)
    rpp, rr = max(ellp[1])/2, max(ell[1])/2
    exp = np.array(ell[0]) + (qp.mean(0) - np.array(ellp[0])) / rpp * rr
    x0, y0, x1, y1 = [int(v) for v in (exp[0]-2.2*rr, exp[1]-1.6*rr, exp[0]+2.2*rr, exp[1]+1.6*rr)]
    crop = im[y0:y1, x0:x1]
    L = rp.lum(crop); print(Path(p).name, "window", (x0,y0,x1,y1), "lum p6", np.percentile(L,6), "min", L.min())
    cv2.imwrite(str(out / (Path(p).stem + "_labelwin.jpg")), cv2.cvtColor(crop, cv2.COLOR_RGB2BGR))
