"""Product types, their steps (config/pipeline.json), intake of a product folder, flags and status.

Status (one of): waiting, processing, needs_review, approved, exported, problem.
  waiting      in the queue for the worker
  processing   the worker is on it now
  needs_review done; a person has to look (clothes: pick a thumbnail; general: approve)
  approved     approved; export follows (automatic unless turned off)
  exported     written to ready/<SKU>/
  problem      it cannot go on without you: an error, no usable photo, no front photo (clothes), ...
"""
import json
import re
import time
from pathlib import Path

from app import db, profiles
from app.common import BadUpload, check_image, safe_name

CONFIG = db.ROOT / "config" / "pipeline.json"
TYPES = ("clothes", "general")
STATUSES = ("waiting", "processing", "needs_review", "approved", "exported", "problem")
FINISHED = ("approved", "exported")
BLOCKING = {"missing_front", "no_photos", "export_conflict", "no_mannequin", "error"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif"}
NAME_VIEWS = {"front": "front", "side": "side", "back": "back", "detail": "close-up"}

_cfg = {"mtime": None, "data": None}


def config():
    """config/pipeline.json, read again when it changes."""
    m = CONFIG.stat().st_mtime
    if _cfg["mtime"] != m:
        _cfg["data"] = json.loads(CONFIG.read_text(encoding="utf-8"))
        _cfg["mtime"] = m
    return _cfg["data"]


def type_cfg(t):
    return config()["types"][t]


def step(t, name):
    """The step's settings if it is on for this type, else None."""
    s = type_cfg(t)["steps"].get(name)
    return s if s and s.get("on") else None


def canvas(t):
    c = type_cfg(t)
    return tuple(c["canvas"]), c["margin_x"], c["margin_y"]


def checks():
    return config()["checks"]


def view_from_name(name: str):
    """front / side / back / close-up when the file name says so (front.jpg, SKU_back_2.jpg, detail-1.png)."""
    words = set(re.split(r"[^a-z]+", Path(name).stem.lower()))
    hits = {NAME_VIEWS[w] for w in words if w in NAME_VIEWS}
    return hits.pop() if len(hits) == 1 else None


def cut_views(t):
    return ("front", "side", "back") if t == "clothes" else ("item", "front", "side", "back")


def wants_cut(ptype, ph):
    """Does this photo get its background removed?"""
    if not step(ptype, "background_removal") or ph["status"] != "kept":
        return False
    if ph["view"] in cut_views(ptype):
        return True
    if ph["view"] == "close-up":
        if ph.get("cut") is not None:
            return bool(ph["cut"])
        return step(ptype, "background_removal").get("closeups", "keep") == "cut"
    return False


# ------------------------------------------------------------------ intake

def add_event(c, typ, sku, action, detail, pid=None):
    c.execute("INSERT INTO inbox_events(time, type, sku, action, detail, product_id) VALUES(?,?,?,?,?,?)",
              (db.now(), typ, sku, action, detail, pid))


def resort(c, pid, ptype):
    """Sorting (plain code). With the sort step off every readable photo is kept."""
    rows = [dict(r) for r in c.execute("SELECT * FROM product_photos WHERE product_id=?", (pid,))]
    forced = {r["id"]: r["keep_user"] for r in rows if r["keep_user"] is not None}
    auto = [r for r in rows if r["id"] not in forced]
    res = profiles.sort_photos([{"id": r["id"], "file": r["file"], "name": r["orig_name"],
                                 "path": db.abspath(r["file"]), "sha256": r["sha256"]} for r in auto])
    sort_on = bool(step(ptype, "sort"))
    for d in res:
        st, why = (d["status"], d["reason"]) if sort_on else ("kept", None)
        c.execute("UPDATE product_photos SET width=?, height=?, dhash=?, status=?, reason=? WHERE id=?",
                  (d["width"], d["height"], d["dhash"], st, why, d["id"]))
    for i, keep in forced.items():
        c.execute("UPDATE product_photos SET status=?, reason=? WHERE id=?",
                  ("kept" if keep else "skipped", "kept by you" if keep else "skipped by you", i))
    folder = product_folder(c, pid) / "sort"
    folder.mkdir(exist_ok=True)
    (folder / "sort.json").write_text(json.dumps(
        [dict(id=r["id"], name=r["orig_name"], status=r["status"], reason=r["reason"])
         for r in c.execute("SELECT id, orig_name, status, reason FROM product_photos WHERE product_id=?", (pid,))],
        indent=1))


def product_folder(c, pid) -> Path:
    return db.abspath(c.execute("SELECT folder FROM products WHERE id=?", (pid,)).fetchone()["folder"])


def ingest(c, ptype, sku, files, source):
    """One product folder. files = [(file name, bytes)]. Never changes a finished product.
    Returns {"product_id", "action": created|added|held, "detail"}."""
    if ptype not in TYPES:
        raise ValueError(f"Unknown product type '{ptype}'. Use clothes or general.")
    sku = clean_sku(sku)
    old = c.execute("SELECT * FROM products WHERE name=?", (sku,)).fetchone()
    flags = []
    if old:
        st = refresh(c, old["id"])
        if st in FINISHED:
            msg = f"SKU {sku} is already {st.replace('_', ' ')}; the new folder was not used, so nothing was overwritten."
            add_event(c, ptype, sku, "held", msg, old["id"])
            return {"product_id": old["id"], "action": "held", "detail": msg}
        if (old["type"] or "clothes") != ptype:
            msg = f"SKU {sku} already exists as {old['type']}; the new folder ({ptype}) was not used."
            add_event(c, ptype, sku, "held", msg, old["id"])
            return {"product_id": old["id"], "action": "held", "detail": msg}
        pid = old["id"]
        ing = json.loads(old["ingest_flags"] or "[]")
    else:
        pid = c.execute("INSERT INTO products(name, folder, status, type, source, created, updated) "
                        "VALUES(?,?,?,?,?,?,?)", (sku, "", "waiting", ptype, source, db.now(), db.now())).lastrowid
        folder = db.DIRS["products"] / f"p{pid}"
        folder.mkdir(parents=True, exist_ok=True)
        c.execute("UPDATE products SET folder=? WHERE id=?", (db.rel(folder), pid))
        ing = []
    folder = product_folder(c, pid)
    have = {x["sha256"] for x in c.execute("SELECT sha256 FROM product_photos WHERE product_id=?", (pid,))}
    added, broken, ignored = 0, [], []
    for name, data in files:
        ext = Path(name).suffix.lower()
        if ext not in IMAGE_EXT:
            ignored.append(name)
            continue
        try:
            fmt, _ = check_image(data, name)
        except BadUpload as e:
            broken.append(f"{name}: {e}")
            continue
        sha = profiles.sha256_bytes(data)
        if sha in have:
            continue
        have.add(sha)
        dst = folder / safe_name("photo", fmt)
        dst.write_bytes(data)
        view = view_from_name(name) if step(ptype, "names") else None
        c.execute("INSERT INTO product_photos(product_id, file, orig_name, sha256, status, view, view_source) "
                  "VALUES(?,?,?,?,'kept',?,?)", (pid, db.rel(dst), name, sha, view, "name" if view else None))
        added += 1
    if broken:
        ing.append({"code": "broken_file", "msg": "Broken or unreadable file(s) left out: " + "; ".join(broken)})
    if ignored:
        ing.append({"code": "ignored_file", "msg": "Not photos, left out: " + ", ".join(ignored), "info": True})
    if old:
        ing.append({"code": "repeated_sku", "msg": f"SKU sent again ({source}); {added} new photo(s) added."})
    c.execute("UPDATE products SET ingest_flags=?, updated=? WHERE id=?", (json.dumps(ing), db.now(), pid))
    resort(c, pid, ptype)
    if ptype == "general":
        # no view labeling: every photo is a product photo unless its name says detail/front/side/back
        c.execute("UPDATE product_photos SET view='item', view_source='general' WHERE product_id=? AND view IS NULL",
                  (pid,))
    write_labels(c, pid)
    queue_work(c, pid)
    action = "added" if old else "created"
    detail = f"{added} photo(s)" + (f", {len(broken)} broken" if broken else "") + (", SKU repeated" if old else "")
    add_event(c, ptype, sku, action, detail, pid)
    refresh(c, pid)
    return {"product_id": pid, "action": action, "detail": detail, "photos_added": added}


def clean_sku(s):
    s = re.sub(r"[^\w\-.]", "_", (s or "").strip())[:80].strip("._")
    if not s:
        raise ValueError("The folder name (SKU) is empty after removing unusual characters.")
    return s


def write_labels(c, pid):
    folder = product_folder(c, pid) / "label"
    folder.mkdir(exist_ok=True)
    rows = c.execute("SELECT id, orig_name, status, view, view_source, label_seconds FROM product_photos "
                     "WHERE product_id=?", (pid,)).fetchall()
    (folder / "labels.json").write_text(json.dumps([dict(r) for r in rows], indent=1))


def queue_work(c, pid):
    """Label (clothes, photos the name says nothing about) or go straight to background removal."""
    from app import products_core as pc
    p = c.execute("SELECT type FROM products WHERE id=?", (pid,)).fetchone()
    need = c.execute("SELECT COUNT(*) FROM product_photos WHERE product_id=? AND status='kept' AND view IS NULL",
                     (pid,)).fetchone()[0]
    if need and p["type"] == "clothes" and step("clothes", "label"):
        pc.queue_task(c, "label", pid)
    else:
        pc.queue_task(c, "process", pid)


# ------------------------------------------------------------------ flags and status

def photo_rows(c, pid):
    return [db.row(r) for r in c.execute("SELECT * FROM product_photos WHERE product_id=?", (pid,))]


def flags(c, pid):
    """All flags of a product: [{code, msg, photo?, info?}]. Codes in BLOCKING make the status 'problem'."""
    p = db.row(c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone())
    out = list(json.loads(p.get("ingest_flags") or "[]"))
    ph = photo_rows(c, pid)
    kept = [r for r in ph if r["status"] == "kept"]
    lim = checks()["min_short_side"]
    if not kept:
        out.append({"code": "no_photos", "msg": "No usable photo in this folder."})
    for r in kept:
        info = r["proc_info"] if isinstance(r["proc_info"], dict) else {}
        why = []
        if r["width"] and min(r["width"], r["height"]) < lim:
            why.append(f"short side under {lim} px")
        if info.get("too_small"):
            why.append(f"too small for the frame, needs ×{info['scale_needed']:.2f}; kept at its own size, not enlarged")
        if why:
            out.append({"code": "low_resolution", "photo": r["id"],
                        "msg": f"Low resolution: {r['orig_name']} is {r['width']}×{r['height']} (" + "; ".join(why) + ")."})
        for f in info.get("flags", []):
            out.append(dict(f, photo=r["id"], msg=f"{r['orig_name']}: {f['msg']}"))
    labeled = all(r["view"] for r in kept)
    if p["type"] == "clothes" and kept and labeled and not any(r["view"] == "front" for r in kept):
        out.append({"code": "missing_front", "msg": "No front photo. Label one photo as front (one click), "
                                                    "or name a file front.jpg."})
    if p["type"] == "clothes" and kept and not labeled and not step("clothes", "label"):
        out.append({"code": "needs_label", "msg": "Labeling is off and some file names say no view: label them."})
    rep = json.loads(p.get("thumb_report") or "{}")
    if (rep.get("color") or {}).get("limited"):
        out.append({"code": "color_limit", "msg": "The thumbnail's coat colour differed more than the limit; "
                                                  "it was only partly corrected. Compare it with the real photo."})
    if p.get("export_error"):
        code = "export_conflict" if "another product" in p["export_error"] else "export_error"
        out.append({"code": code, "msg": "Export: " + p["export_error"]})
    if p.get("error"):
        out.append({"code": "error", "msg": p["error"]})
    for name in config().get("later", {}):
        if type_cfg(p["type"])["steps"].get(name, {}).get("on"):
            out.append({"code": "not_available", "msg": f"Step '{name}' is not available yet; it was skipped.",
                        "info": True})
    return out


def _busy(c, pid):
    """('running'|'queued'|None) for any work on this product."""
    st = set()
    for r in c.execute("SELECT status FROM tasks WHERE ref_id=? AND kind IN ('label','process','thumbfinish') "
                       "AND status IN ('queued','running')", (pid,)):
        st.add(r["status"])
    for r in c.execute("SELECT t.status FROM tasks t JOIN coats co ON co.id=t.ref_id WHERE t.kind='cutout' "
                       "AND co.product_id=? AND t.status IN ('queued','running')", (pid,)):
        st.add(r["status"])
    for r in c.execute("SELECT i.status FROM images i JOIN jobs j ON j.id=i.job_id JOIN products p "
                       "ON p.thumb_job_id=j.id WHERE p.id=? AND i.status IN ('queued','running') "
                       "AND j.status IN ('queued','running')", (pid,)):
        st.add(r["status"])
    return "running" if "running" in st else "queued" if st else None


def refresh(c, pid):
    """Work out the status from the state, store it with the flags, and return it."""
    p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        return None
    fl = flags(c, pid)
    busy = _busy(c, pid)
    if busy == "running":
        st = "processing"
    elif busy == "queued":
        st = "waiting"
    elif any(f["code"] in BLOCKING for f in fl):
        st = "problem"
    elif p["approved"] and p["exported"] and p["exported"] >= p["approved"]:
        st = "exported"
    elif p["approved"]:
        st = "approved"
    else:
        st = "needs_review"
    c.execute("UPDATE products SET status=?, flags=? WHERE id=?", (st, json.dumps(fl), pid))
    return st


def refresh_all(c, only_open=True):
    q = "SELECT id FROM products" + (" WHERE status NOT IN ('exported')" if only_open else "")
    for r in c.execute(q).fetchall():
        refresh(c, r["id"])


def unapprove(c, pid):
    """A change after approval: back to review (the export in ready/ stays until the next export)."""
    c.execute("UPDATE products SET approved=NULL, updated=? WHERE id=?", (db.now(), pid))


def clothes_waiting(c):
    """Is any clothes work queued that needs FLUX (labeling or thumbnails)?"""
    if c.execute("SELECT 1 FROM tasks t JOIN products p ON p.id=t.ref_id WHERE t.kind='label' "
                 "AND t.status IN ('queued','running') LIMIT 1").fetchone():
        return True
    return bool(c.execute("SELECT 1 FROM images i JOIN jobs j ON j.id=i.job_id WHERE i.status IN ('queued','running') "
                          "AND j.status IN ('queued','running') LIMIT 1").fetchone())


def now_str():
    return time.strftime("%Y%m%d-%H%M%S")
