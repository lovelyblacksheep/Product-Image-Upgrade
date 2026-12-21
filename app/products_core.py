"""Product pipeline shared by the web server and the worker.

Clothes: FLUX makes ONLY the thumbnail (versions of the best front photo on one posed mannequin; you approve
one, which is then cut out onto the same white canvas and colour-matched to the real photo). General
products: no FLUX at all; the first photo is the thumbnail. Every other exported photo is the real photo:
background removed and centred (white JPEG + transparent PNG), or cropped/shrunk (close-ups).
Originals are never changed. Each step writes into its own folder under appdata/products/p<N>/.
"""
import json
import shutil
import zipfile
from pathlib import Path

from app import db, pipeline as pl, processing as proc

POSE_VIEWS = ("front", "side", "back")
EXPORT_VIEWS = ("front", "side", "back", "close-up", "item")      # 'other' photos are not exported
GROUP = {"front": 0, "item": 0, "side": 1, "back": 2, "close-up": 3, "other": 4}
METHODS = {"m1": "M1 dress: clean coat cutout + posed mannequin",
           "m3": "M3 change pose: original store photo + posed mannequin"}
SETTINGS = {"thumb_method": "m1", "thumb_mannequin": "", "thumb_auto": "0"}


def setting(c, k):
    r = c.execute("SELECT v FROM kv WHERE k=?", (f"setting_{k}",)).fetchone()
    return r["v"] if r else SETTINGS[k]


def set_setting(c, k, v):
    c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES(?, ?)", (f"setting_{k}", str(v)))


def photos(c, pid, kept_only=False):
    q = "SELECT * FROM product_photos WHERE product_id=?" + (" AND status='kept'" if kept_only else "")
    rows = [db.row(r) for r in c.execute(q, (pid,))]
    return sorted(rows, key=lambda r: (r["status"] != "kept", GROUP.get(r["view"] or "other", 5),
                                       r["ord"] if r["ord"] is not None else 1e9, r["orig_name"].lower()))


def default_order(c, pid):
    """Unless you reordered: fronts largest first, then side, back, close-ups, other; by name inside."""
    if c.execute("SELECT order_user FROM products WHERE id=?", (pid,)).fetchone()["order_user"]:
        return
    rows = [db.row(r) for r in c.execute("SELECT * FROM product_photos WHERE product_id=?", (pid,))]
    general = c.execute("SELECT type FROM products WHERE id=?", (pid,)).fetchone()["type"] == "general"
    rows.sort(key=lambda r: (r["status"] != "kept", 0 if general and r["view"] != "close-up" else
                             GROUP.get(r["view"] or "other", 5),
                             -(r["width"] or 0) * (r["height"] or 0) if r["view"] == "front" else 0,
                             r["orig_name"].lower()))
    for i, r in enumerate(rows):
        c.execute("UPDATE product_photos SET ord=? WHERE id=?", (i, r["id"]))


def best_front(c, pid):
    f = [r for r in photos(c, pid, kept_only=True) if r["view"] == "front"]
    return f[0] if f else None


def ptype(c, pid):
    return c.execute("SELECT type FROM products WHERE id=?", (pid,)).fetchone()["type"]


def step_dir(c, pid, name):
    d = pl.product_folder(c, pid) / name
    d.mkdir(exist_ok=True)
    return d


def render(c, ph):
    """Make the processed version of one real photo (CPU only). Cut-out photos need their BiRefNet mask.
    Writes center/<id>.jpg (white) and center/<id>.png (transparent) for cut-out photos, center/<id>.jpg
    for close-ups (background kept)."""
    t = ptype(c, ph["product_id"])
    size, mx, my = pl.canvas(t)
    if ph["status"] != "kept" or ph["view"] not in EXPORT_VIEWS:
        c.execute("UPDATE product_photos SET processed=NULL, png=NULL, proc_info=NULL WHERE id=?", (ph["id"],))
        return
    img, icc = proc.open_photo(db.abspath(ph["file"]))
    out = step_dir(c, ph["product_id"], "center") / f"{ph['id']}.jpg"
    png = None
    center = bool(pl.step(t, "center"))
    if pl.wants_cut(t, ph):
        m = ph["mask"] or ph["auto_mask"]
        if not m:
            return  # the worker makes the mask first
        alpha = proc.mask_to_alpha(db.abspath(m))
        white, rgba, info = proc.place(img, alpha, size, mx, my, bool(ph["allow_upscale"]), center)
        info["mask"] = "yours" if ph["mask"] else "automatic"
        info["flags"] = proc.cutout_flags(img, alpha, pl.checks())
        im = white
        png = out.with_suffix(".png")
        proc.save_png(rgba, png, icc)
    elif ph["view"] == "close-up" or not center:
        crop = ph["crop"] if isinstance(ph["crop"], list) else None
        if center or crop:
            im, info = proc.closeup(img, crop, bool(ph["allow_upscale"]), size)
        else:
            im, info = img, {"scale": 1.0, "too_small": False, "upscaled": False}
        info["background"] = "kept"
    else:
        # background removal is off: the whole photo fitted on the canvas, background kept
        im, info = proc.closeup(img, [0, 0, img.width, img.height], bool(ph["allow_upscale"]), size)
        info["background"] = "kept (background removal is off)"
    proc.save_jpeg(im, out, icc)
    info["size"] = list(im.size)
    c.execute("UPDATE product_photos SET processed=?, png=?, proc_info=? WHERE id=?",
              (db.rel(out), db.rel(png) if png else None, json.dumps(info), ph["id"]))


def needs_mask(c, pid):
    t = ptype(c, pid)
    return [r for r in photos(c, pid, kept_only=True) if pl.wants_cut(t, r) and not r["auto_mask"]]


def queue_task(c, kind, ref):
    if not c.execute("SELECT 1 FROM tasks WHERE kind=? AND ref_id=? AND status IN ('queued','running')",
                     (kind, ref)).fetchone():
        c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES(?, ?, ?)", (kind, ref, db.now()))


def front_coat(c, pid):
    """A coat row for the best front photo (M1 needs its cutout). Re-used while that photo stays the same."""
    f = best_front(c, pid)
    if not f:
        raise ValueError("This product has no photo labeled front.")
    name = c.execute("SELECT name FROM products WHERE id=?", (pid,)).fetchone()["name"]
    old = c.execute("SELECT * FROM coats WHERE product_id=? AND original=? ORDER BY id DESC LIMIT 1",
                    (pid, f["file"])).fetchone()
    if old and old["cutout_status"] != "error":
        return old["id"]
    cid = c.execute("INSERT INTO coats(name, original, width, height, product_id, cutout_status, created) "
                    "VALUES(?,?,?,?,?,'queued',?)", (name, f["file"], f["width"], f["height"], pid, db.now())).lastrowid
    c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('cutout', ?, ?)", (cid, db.now()))
    return cid


def mannequin_by_name(c, name):
    r = c.execute("SELECT id FROM mannequins WHERE name=? AND archived=0 AND pending=0 ORDER BY id LIMIT 1",
                  (name,)).fetchone()
    return r["id"] if r else None


def make_thumbnail_job(c, pid, mannequin_id, method, facts="", versions=4, first_seed=1, size="large"):
    if method not in METHODS:
        raise ValueError("Unknown thumbnail method.")
    m = c.execute("SELECT * FROM mannequins WHERE id=?", (mannequin_id,)).fetchone()
    if not m or m["archived"] or m["pending"]:
        raise ValueError("Choose an available mannequin for the thumbnail.")
    cid = front_coat(c, pid)
    jid = c.execute("INSERT INTO jobs(coat_id, details, facts, size, versions, mannequin_ids, method, product_id, "
                    "created) VALUES(?,?,?,?,?,?,?,?,?)",
                    (cid, json.dumps({}), facts or "", size, versions, json.dumps([mannequin_id]), method, pid,
                     db.now())).lastrowid
    for s in range(first_seed, first_seed + versions):
        c.execute("INSERT INTO images(job_id, mannequin_id, seed, created) VALUES(?,?,?,?)",
                  (jid, mannequin_id, s, db.now()))
    c.execute("UPDATE products SET thumb_job_id=?, thumb_image_id=NULL, thumb_choice=NULL, thumb_final=NULL, "
              "thumb_png=NULL, thumb_before=NULL, thumb_report=NULL, approved=NULL, updated=? WHERE id=?",
              (jid, db.now(), pid))
    return jid


def more_versions(c, pid, n):
    """'Make n more' on the same job (next seeds), when every finished version was rejected."""
    p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p["thumb_job_id"]:
        raise ValueError("There are no versions yet.")
    ims = c.execute("SELECT * FROM images WHERE job_id=?", (p["thumb_job_id"],)).fetchall()
    if any(i["status"] in ("queued", "running") for i in ims):
        raise ValueError("Versions are still being made.")
    if any(i["decision"] != "rejected" for i in ims if i["status"] == "done"):
        raise ValueError("Reject the current versions first; 'make more' is for when none is good.")
    j = c.execute("SELECT * FROM jobs WHERE id=?", (p["thumb_job_id"],)).fetchone()
    man = json.loads(j["mannequin_ids"])[0]
    first = max(i["seed"] for i in ims) + 1
    for s in range(first, first + n):
        c.execute("INSERT INTO images(job_id, mannequin_id, seed, created) VALUES(?,?,?,?)", (j["id"], man, s, db.now()))
    c.execute("UPDATE jobs SET versions=versions+?, status='queued' WHERE id=?", (n, j["id"]))
    return j["id"]


def auto_thumbnail(c, pid):
    """Clothes, after the real photos are processed: the first versions, as set in the config."""
    st = pl.step("clothes", "thumbnail")
    p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not st or p["type"] != "clothes" or p["thumb_job_id"] or not best_front(c, pid):
        return None
    man = mannequin_by_name(c, st["mannequin"])
    if not man:
        c.execute("UPDATE products SET error=? WHERE id=?",
                  (f"The mannequin '{st['mannequin']}' named in config/pipeline.json is not in the library.", pid))
        return None
    return make_thumbnail_job(c, pid, man, st["method"], "", st["versions"], 1, st["size"])


# ------------------------------------------------------------------ export

def export_plan(c, pid):
    """[(filename, jpg source, kind, png source or None)] in the export order.
    Clothes: 01 thumbnail, 02 front, then side, back, close-ups. General: 01 = first photo, then the rest."""
    p = db.row(c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone())
    kept = [r for r in photos(c, pid, kept_only=True) if r["view"] in EXPORT_VIEWS]
    plan, missing = [], [r["orig_name"] for r in kept if not r["processed"]]
    done = [r for r in kept if r["processed"]]
    ab = lambda x: db.abspath(x) if x else None  # noqa: E731
    if p["type"] == "general":
        if done:
            f = done.pop(0)
            plan.append(("01_thumbnail.jpg", ab(f["processed"]), f"first photo ({f['orig_name']})", ab(f["png"])))
    else:
        front = next((r for r in kept if r["view"] == "front"), None)
        thumb = None
        if p["thumb_image_id"] and p["thumb_choice"] != "real":
            if p["thumb_final"]:
                thumb = ("approved FLUX thumbnail, cut out" + (" and colour-matched" if pl.step("clothes", "color_match")
                                                               else ""), ab(p["thumb_final"]), ab(p["thumb_png"]))
            elif not pl.step("clothes", "thumbnail_cutout"):
                im = c.execute("SELECT file FROM images WHERE id=? AND status='done'", (p["thumb_image_id"],)).fetchone()
                if im:
                    thumb = ("approved FLUX thumbnail", ab(im["file"]), None)
        if thumb:
            plan.append(("01_thumbnail.jpg", thumb[1], thumb[0], thumb[2]))
        elif front and front["processed"]:
            plan.append(("01_thumbnail.jpg", ab(front["processed"]), "real front photo (no FLUX thumbnail)",
                         ab(front["png"])))
    n, count = 2, {}
    for r in done:
        v = r["view"].replace("-", "")
        v = "photo" if v == "item" else v
        count[v] = count.get(v, 0) + 1
        name = f"{n:02d}_{v}{'' if count[v] == 1 else '_' + str(count[v])}.jpg"
        plan.append((name, ab(r["processed"]), f"real photo ({r['orig_name']})", ab(r["png"])))
        n += 1
    return plan, missing


class ExportError(ValueError):
    """Export refused (nothing to export, or ready/<SKU> belongs to another product). Stored in export_error."""


def export_product(c, pid):
    """Write ready/<SKU>/: numbered JPEGs (white), png/ (transparent cutouts), originals/ (byte copies),
    export.json. A folder there that belongs to another product is never overwritten."""
    from PIL import Image
    p = db.row(c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone())
    plan, missing = export_plan(c, pid)
    if not plan:
        msg = "Nothing to export yet: no processed photos."
        c.execute("UPDATE products SET export_error=? WHERE id=?", (msg, pid))
        raise ExportError(msg)
    dest = db.READY / p["name"]
    if dest.exists():
        try:
            owner = json.loads((dest / "export.json").read_text()).get("product_id")
        except (OSError, ValueError):
            owner = None
        if owner != pid:
            msg = f"ready/{p['name']}/ already holds another product; it was not overwritten."
            c.execute("UPDATE products SET export_error=? WHERE id=?", (msg, pid))
            raise ExportError(msg)
    tmp = dest.with_name(dest.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "originals").mkdir(parents=True)
    report = []
    for name, src, kind, png in plan:
        if src.suffix.lower() in (".jpg", ".jpeg"):
            shutil.copyfile(src, tmp / name)             # already our JPEG: copied byte for byte
        else:
            with Image.open(src) as im:
                proc.save_jpeg(im.convert("RGB"), tmp / name, im.info.get("icc_profile"))
        entry = {"file": name, "source": kind}
        if png:
            (tmp / "png").mkdir(exist_ok=True)
            shutil.copyfile(png, tmp / "png" / (Path(name).stem + ".png"))
            entry["png"] = "png/" + Path(name).stem + ".png"
        report.append(entry)
    for r in photos(c, pid):
        shutil.copyfile(db.abspath(r["file"]), tmp / "originals" / r["orig_name"])   # unchanged bytes
    (tmp / "export.json").write_text(json.dumps({
        "product_id": pid, "sku": p["name"], "type": p["type"], "files": report, "not_processed_yet": missing,
        "flags": json.loads(p["flags"] or "[]"), "thumbnail": json.loads(p["thumb_report"] or "{}"),
        "exported": db.now()}, indent=2))
    old = dest.with_name(dest.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if dest.exists():
        dest.rename(old)
    tmp.rename(dest)
    shutil.rmtree(old, ignore_errors=True)
    c.execute("UPDATE products SET exported=?, export_error=NULL, export_dir=? WHERE id=?",
              (db.now(), f"ready/{p['name']}", pid))
    return dest, report, missing


def approve_and_export(c, pid):
    """Mark approved; export now when the export step is on and automatic."""
    c.execute("UPDATE products SET approved=?, updated=? WHERE id=?", (db.now(), db.now(), pid))
    st = pl.step(ptype(c, pid), "export")
    if st and st.get("auto", True):
        try:
            export_product(c, pid)
        except ExportError:
            pass   # the reason is stored in export_error and shown as a flag
    return pl.refresh(c, pid)


def zip_dirs(dirs, base):
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for d in dirs:
            for f in sorted(Path(d).rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(base).as_posix())
    return buf.getvalue()
