"""CPU unit tests for the product folder workflow (no GPU, no server): names, intake, repeated SKUs, the
inbox's 60-second rule, cutout checks, soft edges, colour match, export to ready/ and status.
Uses a temporary appdata/, ready/ and inbox/; the real ones are not touched.
    python tests/test_workflow_unit.py
"""
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wf_test_"))
db.DATA = TMP / "appdata"
db.DB_PATH = db.DATA / "app.db"
db.DIRS = {k: db.DATA / k for k in db.DIRS}
db.READY = TMP / "ready"
db.INBOX = TMP / "inbox"
from app import colormatch, inbox, pipeline as pl, processing as proc, products_core as pc  # noqa: E402

FAILS = []


def check(ok, what, detail=""):
    print(("  ok: " if ok else "  FAIL: ") + what + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def jpg(w=1000, h=1300, color=(180, 40, 30), seed=0):
    rng = np.random.default_rng(seed)
    a = np.full((h, w, 3), 235, np.uint8)
    a[h // 6:h - h // 6, w // 5:w - w // 5] = color
    for k in range(4):                         # a different layout per seed (so sorting sees different photos)
        y, x = rng.integers(h // 5, h - h // 4), rng.integers(w // 4, w - w // 3)
        a[y:y + h // 10, x:x + w // 8] = rng.integers(0, 120, 3)
    a = np.clip(a.astype(int) + rng.integers(-6, 7, a.shape), 0, 255).astype(np.uint8)
    b = io.BytesIO()
    Image.fromarray(a).save(b, "JPEG", quality=92)
    return b.getvalue()


def test_names():
    print("names")
    cases = {"front.jpg": "front", "SKU123_back_2.JPG": "back", "detail-1.png": "close-up", "side.webp": "side",
             "s-l1600 (1).jpg": None, "front_back.jpg": None, "frontal.jpg": None, "DETAIL.jpeg": "close-up"}
    for n, v in cases.items():
        check(pl.view_from_name(n) == v, f"{n} -> {v}", pl.view_from_name(n))


def test_cutout():
    print("cutout: soft edges, holes, PNG, checks")
    h, w = 400, 300
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (20, 160, 40)                       # green background
    img[80:320, 60:240] = (200, 30, 30)          # red product
    a = np.zeros((h, w), np.float32)
    a[80:320, 60:240] = 1.0
    a[150:200, 120:180] = 0.0                    # a hole
    a[80:320, 58:60] = 0.5                       # soft edge
    a[100:300, 240:242] = 0.4
    a[60:80, 149:151] = 1.0                      # a thin part (2 px wide)
    pim = Image.fromarray(img)
    white, rgba, info = proc.place(pim, a, (600, 600), 0.06, 0.06, False, True)
    al = np.asarray(rgba)[..., 3]
    check(al.max() == 255 and ((al > 0) & (al < 255)).any(), "PNG keeps soft (half-transparent) edges")
    x0, y0, ww, hh = info["placed"]
    check(rgba.size == (600, 600) and white.size == (600, 600), "white JPEG and transparent PNG on the same canvas")
    hole = al[y0 + int((150 - 60) * hh / 260):y0 + int((200 - 60) * hh / 260),
              x0 + int((120 - 58) * ww / 184) + 3:x0 + int((180 - 58) * ww / 184) - 3]
    check(hole.size and hole.mean() < 30, "the hole stays transparent", hole.mean() if hole.size else "empty")
    thin = al[y0:y0 + int(15 * hh / 260), x0 + ww // 2 - 3:x0 + ww // 2 + 3]
    check(thin.max() > 128, "a 2-pixel-thin part is kept", thin.max())
    F = proc.estimate_foreground(img.astype(np.float32) / 255, a)
    full = a >= 0.999
    check(np.array_equal((F[full] * 255).round().astype(np.uint8), img[full]),
          "pixels with a full matte keep the photo's exact colours")
    edge = F[100:300, 240]
    check(edge[:, 1].mean() < 0.35, "the green background does not leak into soft edges",
          round(float(edge[:, 1].mean()), 3))
    ck = {"nearly_empty_fraction": 0.01, "edge_touch_fraction": 0.02, "low_contrast_delta_e": 12, "uncertain_edge_share": 0.25}
    check(not proc.cutout_flags(pim, a, ck), "a clean cutout has no flags", proc.cutout_flags(pim, a, ck))
    a2 = a.copy()
    a2[300:, 60:240] = 1
    check([f["code"] for f in proc.cutout_flags(pim, a2, ck)] == ["touches_edge"], "touching the bottom edge is flagged")
    a3 = np.zeros_like(a)
    a3[10:15, 10:15] = 1
    check(proc.cutout_flags(pim, a3, ck)[0]["code"] == "nearly_empty", "a nearly empty cutout is flagged")
    low = img.copy()
    low[80:320, 60:240] = (26, 150, 46)
    check("low_contrast" in [f["code"] for f in proc.cutout_flags(Image.fromarray(low), a, ck)],
          "low contrast (product close to the background colour) is flagged")


def test_colormatch():
    print("colour match")
    h, w = 600, 400
    a = np.zeros((h, w), np.float32)
    a[60:560, 80:320] = 1
    real = np.full((h, w, 3), 240, np.uint8)
    real[60:560, 80:320] = (150, 48, 35)
    thumb = np.full((h, w, 3), 200, np.uint8)
    thumb[60:560, 80:320] = (175, 70, 50)          # lighter coat, as FLUX tends to make it
    thumb[60:120, 170:230] = (250, 250, 250)      # white mannequin neck (inside the matte, above the torso box)
    m, rep = colormatch.match(Image.fromarray(thumb), a, Image.fromarray(real), a, {"max_dL": 8, "max_da": 6, "max_db": 6})
    out = np.asarray(m)
    check(rep["difference_after"] < rep["difference_before"], "the coat colour moves towards the real one",
          (rep["difference_before"], rep["difference_after"]))
    check(all(abs(x) <= l + 1e-9 for x, l in zip(rep["shift_applied"], rep["limits"])), "the shift stays within the limits")
    check(np.abs(out[60:120, 170:230].astype(int) - 250).max() <= 2, "the white mannequin is not recoloured")
    check(np.array_equal(out[:50], thumb[:50]), "the background is not changed")
    far = thumb.copy()
    far[60:560, 80:320] = (60, 120, 200)          # a blue coat vs a red real one
    _, rep2 = colormatch.match(Image.fromarray(far), a, Image.fromarray(real), a, {"max_dL": 8, "max_da": 6, "max_db": 6})
    check(rep2["limited"], "a difference over the limit is only partly corrected and reported")


def make_folder(base, name, files):
    d = base / name
    d.mkdir(parents=True)
    for n, data in files.items():
        (d / n).write_bytes(data)
    return d


def test_intake_and_status():
    print("intake, repeated SKUs, inbox, status, export")
    db.init()
    with db.connect() as c:
        c.execute("INSERT INTO mannequins(name, view, file, width, height, created) VALUES('front_hip','front','x.png',896,1168,0)")
        r = pl.ingest(c, "clothes", "COAT-1", [("front.jpg", jpg(seed=1)), ("detail_1.jpg", jpg(800, 800, seed=2)),
                                               ("broken.jpg", b"not a jpeg"), ("notes.txt", b"hello")], "test")
        pid = r["product_id"]
        ph = {x["orig_name"]: x for x in pl.photo_rows(c, pid)}
        check(set(ph) == {"front.jpg", "detail_1.jpg"}, "photos taken in; broken and non-photo files left out")
        check(ph["front.jpg"]["view"] == "front" and ph["detail_1.jpg"]["view"] == "close-up" and
              ph["front.jpg"]["view_source"] == "name", "views from the file names")
        fl = {f["code"] for f in pl.flags(c, pid)}
        check("broken_file" in fl, "broken file flagged")
        kinds = [t["kind"] for t in c.execute("SELECT kind FROM tasks WHERE ref_id=?", (pid,))]
        check(kinds == ["process"], "all named: no labeling (no FLUX), straight to background removal", kinds)
        check(pl.refresh(c, pid) == "waiting", "status waiting while queued")
        r2 = pl.ingest(c, "clothes", "COAT-2", [("IMG_1.jpg", jpg(seed=3)), ("IMG_2.jpg", jpg(seed=4, color=(20, 20, 200)))], "test")
        kinds = [t["kind"] for t in c.execute("SELECT kind FROM tasks WHERE ref_id=?", (r2["product_id"],))]
        check(kinds == ["label"], "unnamed clothes photos go to the labeling model", kinds)
        g = pl.ingest(c, "general", "MUG-1", [("a.jpg", jpg(seed=5)), ("b.jpg", jpg(seed=6, color=(30, 90, 200))),
                                              ("detail.jpg", jpg(seed=7, color=(90, 30, 20)))], "test")
        gv = {x["orig_name"]: x["view"] for x in pl.photo_rows(c, g["product_id"])}
        check(gv == {"a.jpg": "item", "b.jpg": "item", "detail.jpg": "close-up"}, "general: no labeling; detail keeps its name", gv)
        gk = [t["kind"] for t in c.execute("SELECT kind FROM tasks WHERE ref_id=?", (g["product_id"],))]
        check(gk == ["process"], "general goes straight to background removal")
        # repeated SKU, product not finished: new photos added, flagged
        r3 = pl.ingest(c, "clothes", "COAT-1", [("back.jpg", jpg(seed=8))], "test again")
        check(r3["action"] == "added" and "repeated_sku" in {f["code"] for f in pl.flags(c, pid)},
              "repeated SKU (not finished): new photos added and flagged")
        # simulate the worker for the general product (masks = the coloured box), then review -> approve -> export
        gid = g["product_id"]
        c.execute("UPDATE tasks SET status='done'")
        for x in pc.photos(c, gid):
            if pl.wants_cut("general", x):
                img, _ = proc.open_photo(db.abspath(x["file"]))
                a = (np.asarray(img).astype(int).sum(-1) < 600).astype(np.uint8) * 255
                out = pc.step_dir(c, gid, "cutout") / f"mask_{x['id']}.png"
                Image.fromarray(a).save(out)
                c.execute("UPDATE product_photos SET auto_mask=? WHERE id=?", (db.rel(out), x["id"]))
        for x in pc.photos(c, gid):
            pc.render(c, x)
        rows = {x["orig_name"]: x for x in pc.photos(c, gid)}
        check(rows["a.jpg"]["png"] and rows["b.jpg"]["png"] and not rows["detail.jpg"]["png"],
              "general: cut-out photos get a PNG; the close-up keeps its background")
        with Image.open(db.abspath(rows["a.jpg"]["processed"])) as im:
            check(im.size == (1600, 1600), "general canvas from the config (1600x1600)", im.size)
        check(pl.refresh(c, gid) == "needs_review", "general: needs review after processing")
        check(pc.approve_and_export(c, gid) == "exported", "approve -> exported automatically")
        ex = db.READY / "MUG-1"
        names = sorted(p.name for p in ex.iterdir())
        check(names == ["01_thumbnail.jpg", "02_photo.jpg", "03_closeup.jpg", "export.json", "originals", "png"],
              "ready/MUG-1: first photo = 01 thumbnail, then the rest", names)
        check(sorted(p.name for p in (ex / "png").iterdir()) == ["01_thumbnail.png", "02_photo.png"], "transparent PNGs exported")
        orig = {p.name: p.read_bytes() for p in (ex / "originals").iterdir()}
        check(orig.get("a.jpg") == jpg(seed=5), "originals exported byte for byte")
        # finished product: a new folder with the same SKU is held, nothing overwritten
        before = (ex / "export.json").read_text()
        r4 = pl.ingest(c, "general", "MUG-1", [("c.jpg", jpg(seed=9))], "again")
        check(r4["action"] == "held" and (ex / "export.json").read_text() == before and
              len(pl.photo_rows(c, gid)) == 3, "finished SKU sent again: held, nothing overwritten")
        r5 = pl.ingest(c, "general", "COAT-1", [("c.jpg", jpg(seed=10))], "wrong type")
        check(r5["action"] == "held", "same SKU as another type: held")
        # export conflict: ready/<SKU> belongs to another product
        (db.READY / "COAT-2").mkdir(parents=True)
        (db.READY / "COAT-2" / "export.json").write_text(json.dumps({"product_id": 9999}))
        try:
            pc.export_product(c, r2["product_id"])
            check(False, "export never overwrites another product's folder")
        except ValueError:
            check(True, "export never overwrites another product's folder")
        # missing front (clothes only)
        m = pl.ingest(c, "clothes", "COAT-3", [("detail.jpg", jpg(seed=11))], "test")
        c.execute("UPDATE tasks SET status='done' WHERE ref_id=?", (m["product_id"],))
        check(pl.refresh(c, m["product_id"]) == "problem" and "missing_front" in {f["code"] for f in pl.flags(c, m["product_id"])},
              "clothes without a front photo: problem, flagged")
        gm = pl.ingest(c, "general", "BAG-1", [("detail.jpg", jpg(seed=12))], "test")
        check("missing_front" not in {f["code"] for f in pl.flags(c, gm["product_id"])}, "general: no front-photo check")
        small = pl.ingest(c, "general", "PIN-1", [("a.jpg", jpg(500, 400, seed=13))], "test")
        check("low_resolution" in {f["code"] for f in pl.flags(c, small["product_id"])}, "low resolution flagged")
        # inbox: starts only after 60 s without changes; the folder is moved, bytes unchanged
        d = make_folder(db.INBOX / "general", "LAMP-1", {"lamp.jpg": jpg(seed=14)})
        check(inbox.scan(c) == [], "inbox: a new folder is not taken at once")
        check(inbox.scan(c) == [], "inbox: still not before 60 s")
        c.execute("UPDATE inbox_seen SET changed=changed-61")
        (d / "lamp2.jpg").write_bytes(jpg(seed=15))
        check(inbox.scan(c) == [], "inbox: a change restarts the 60 s")
        c.execute("UPDATE inbox_seen SET changed=changed-61")
        got = inbox.scan(c)
        check(len(got) == 1 and got[0]["action"] == "created", "inbox: taken after 60 s unchanged", got)
        done = list((db.INBOX / "_done" / "general").glob("LAMP-1__*"))
        check(len(done) == 1 and (done[0] / "lamp.jpg").read_bytes() == jpg(seed=14) and not d.exists(),
              "inbox folder moved to _done with its files unchanged")
        make_folder(db.INBOX / "general", ".incoming-X", {"x.jpg": jpg(seed=16)})
        c.execute("UPDATE inbox_seen SET changed=changed-61")
        check(inbox.scan(c) == [] and inbox.scan(c) == [], "inbox: hidden upload folders are ignored")


if __name__ == "__main__":
    try:
        test_names()
        test_cutout()
        test_colormatch()
        test_intake_and_status()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1 if FAILS else 0)
