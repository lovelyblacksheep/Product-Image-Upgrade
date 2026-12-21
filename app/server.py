"""Web server for the coat pipeline (no GPU work here; the worker does that).

    uvicorn app.server:app --host 127.0.0.1 --port 7860
"""
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

import cutout
from app import db, inbox, pipeline as pl, processing, products_core as pc, profiles
from app.common import MIN_SHORT_SIDE, SECONDS, BadUpload, check_image, large_size, safe_name

STATIC = Path(__file__).resolve().parent / "static"
REJECT_REASONS = ["shape", "color", "length", "pockets", "hood/collar", "logo", "added details", "mannequin"]
COAT_FILES = {f"{p}{k}" for p in ("", "side_", "back_") for k in ("original", "auto_mask", "mask", "prepared")}
SIDE_PREFIX = {"front": "", "side": "side_", "back": "back_"}
PHOTO_VIEWS = ("front", "side", "back", "close-up", "other", "item")

app = FastAPI(title="Coat pipeline", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.on_event("startup")
def startup():
    db.init()
    seed_library()
    with db.connect() as c:
        pl.refresh_all(c, only_open=False)


def seed_library():
    """First start: add the pilot's mannequins to the library."""
    with db.connect() as c:
        if c.execute("SELECT COUNT(*) FROM mannequins").fetchone()[0]:
            return
        for p in sorted((ROOT / "prepared" / "mannequins").glob("*.png")):
            dst = db.DIRS["mannequins"] / safe_name("mannequin", "PNG")
            dst.write_bytes(p.read_bytes())
            with Image.open(dst) as im:
                w, h = im.size
            c.execute("INSERT INTO mannequins(name, view, file, width, height, source, created) "
                      "VALUES(?,?,?,?,?,'pilot',?)", (p.stem, "front", db.rel(dst), w, h, db.now()))


class Plain(Exception):
    def __init__(self, msg, code=400):
        self.msg, self.code = msg, code


@app.exception_handler(Plain)
def plain_handler(request: Request, e: Plain):
    return JSONResponse({"error": e.msg}, status_code=e.code)


@app.exception_handler(BadUpload)
def upload_handler(request: Request, e: BadUpload):
    return JSONResponse({"error": str(e)}, status_code=400)


@app.exception_handler(Exception)
def any_handler(request: Request, e: Exception):
    return JSONResponse({"error": f"The server hit an unexpected problem ({type(e).__name__}). "
                                  "Nothing was lost; please try again."}, status_code=500)


async def read_upload(f: UploadFile, what: str) -> bytes:
    data = await f.read(30 * 1024 * 1024 + 1)
    check_image(data, what)  # raises BadUpload with a plain message
    return data


def get(c, table, id_):
    r = db.row(c.execute(f"SELECT * FROM {table} WHERE id=?", (id_,)).fetchone())
    if not r:
        raise Plain(f"That {table[:-1]} does not exist (id {id_}).", 404)
    return r


def clean_name(s: str, fallback: str) -> str:
    s = re.sub(r"[^\w\s\-().,]", "", (s or "").strip())[:80]
    return s or fallback


# ------------------------------------------------------------------ pages

@app.get("/")
def page_new():
    return FileResponse(STATIC / "new.html")


@app.get("/results")
def page_results():
    return FileResponse(STATIC / "results.html")


@app.get("/library")
def page_library():
    return FileResponse(STATIC / "library.html")


@app.get("/review/clothes")
def page_review_clothes():
    return FileResponse(STATIC / "review_clothes.html")


@app.get("/review/general")
def page_review_general():
    return FileResponse(STATIC / "review_general.html")


@app.get("/products")
def page_products():
    return FileResponse(STATIC / "products.html")


# ------------------------------------------------------------------ status

@app.get("/api/status")
def status():
    with db.connect() as c:
        hb = c.execute("SELECT v FROM kv WHERE k='worker_heartbeat'").fetchone()
        q = c.execute("SELECT jobs.size, COUNT(*) n FROM images JOIN jobs ON jobs.id=images.job_id "
                      "WHERE images.status IN ('queued','running') AND jobs.status IN ('queued','running') "
                      "GROUP BY jobs.size").fetchall()
    backlog = sum(r["n"] * SECONDS.get(r["size"], 30) for r in q)
    age = time.time() - float(hb["v"]) if hb else None
    return {"worker_alive": age is not None and age < 120, "worker_heartbeat_age": age,
            "queued_images": sum(r["n"] for r in q), "backlog_seconds": backlog, "seconds_per_image": SECONDS}


# ------------------------------------------------------------------ coats

@app.post("/api/coats")
async def create_coat(file: UploadFile = File(...), back: UploadFile | None = File(None),
                      side: UploadFile | None = File(None), name: str = Form("")):
    data = await read_upload(file, "coat photo")
    fmt, size = check_image(data, "coat photo")
    orig = db.DIRS["uploads"] / safe_name("coat", fmt)
    orig.write_bytes(data)
    back_rel, bsize = None, (None, None)
    if back is not None and back.filename:
        bdata = await read_upload(back, "back photo")
        bfmt, bsize = check_image(bdata, "back photo")
        bp = db.DIRS["uploads"] / safe_name("coatback", bfmt)
        bp.write_bytes(bdata)
        back_rel = db.rel(bp)
    side_rel, ssize = None, (None, None)
    if side is not None and side.filename:
        sdata = await read_upload(side, "side photo")
        sfmt, ssize = check_image(sdata, "side photo")
        sp = db.DIRS["uploads"] / safe_name("coatside", sfmt)
        sp.write_bytes(sdata)
        side_rel = db.rel(sp)
    nm = clean_name(name or Path(file.filename or "").stem, "coat")
    with db.connect() as c:
        cur = c.execute("INSERT INTO coats(name, original, back_original, side_original, width, height, back_width, "
                        "back_height, side_width, side_height, cutout_status, created) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?, 'queued', ?)",
                        (nm, db.rel(orig), back_rel, side_rel, size[0], size[1], bsize[0], bsize[1],
                         ssize[0], ssize[1], db.now()))
        cid = cur.lastrowid
        c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('cutout', ?, ?)", (cid, db.now()))
    warn = []
    if min(size) < MIN_SHORT_SIDE:
        warn.append(f"The coat photo's short side is {min(size)} px (under {MIN_SHORT_SIDE} px). Small details "
                    "such as logos and labels may come out wrong. A larger photo is better.")
    if bsize[0] and min(bsize) < MIN_SHORT_SIDE:
        warn.append(f"The back photo's short side is {min(bsize)} px (under {MIN_SHORT_SIDE} px).")
    if ssize[0] and min(ssize) < MIN_SHORT_SIDE:
        warn.append(f"The side photo's short side is {min(ssize)} px (under {MIN_SHORT_SIDE} px).")
    return {"coat_id": cid, "name": nm, "width": size[0], "height": size[1], "warnings": warn}


@app.get("/api/coats/{cid}")
def coat_info(cid: int):
    with db.connect() as c:
        r = get(c, "coats", cid)
    r["has_back"] = bool(r["back_original"])
    r["has_side"] = bool(r.get("side_original"))
    r["warnings"] = []
    if min(r["width"], r["height"]) < MIN_SHORT_SIDE:
        r["warnings"].append(f"The coat photo's short side is {min(r['width'], r['height'])} px "
                             f"(under {MIN_SHORT_SIDE} px). Small details may come out wrong.")
    return r


@app.get("/api/coats/{cid}/file/{kind}")
def coat_file(cid: int, kind: str):
    if kind not in COAT_FILES:
        raise Plain("Unknown file.", 404)
    with db.connect() as c:
        r = get(c, "coats", cid)
    if not r.get(kind):
        raise Plain("That file is not ready yet.", 404)
    return FileResponse(db.abspath(r[kind]), headers={"Cache-Control": "no-store"})


@app.post("/api/coats/{cid}/mask")
async def save_mask(cid: int, side: str = Form("front"), mask: UploadFile = File(...)):
    """Save the brush-edited mask and rebuild the clean coat on white. The upload is never changed."""
    if side not in SIDE_PREFIX:
        raise Plain("side must be front, side or back.")
    pre = SIDE_PREFIX[side]
    with db.connect() as c:
        r = get(c, "coats", cid)
    if not r[f"{pre}original"]:
        raise Plain(f"This coat has no {side} photo.")
    data = await mask.read(30 * 1024 * 1024 + 1)
    check_image(data, "mask")
    with Image.open(db.abspath(r[f"{pre}original"])) as im:
        img = ImageOps.exif_transpose(im).convert("RGB")
    with Image.open(io.BytesIO(data)) as m:
        m = m.convert("RGBA")
        alpha = np.asarray(m.getchannel("A")).astype(np.float32) / 255 if m.getextrema()[3][0] < 255 \
            else np.asarray(m.convert("L")).astype(np.float32) / 255
        if m.size != img.size:
            raise Plain(f"The mask is {m.size[0]}x{m.size[1]} but the photo is {img.size[0]}x{img.size[1]}.")
    mp = db.DIRS["coats"] / f"coat{cid}_{pre}mask.png"
    Image.fromarray((alpha * 255).round().astype(np.uint8)).save(mp)
    prepared = db.DIRS["coats"] / f"coat{cid}_{pre}prepared.png"
    cutout.on_white(img, alpha).save(prepared)
    with db.connect() as c:
        c.execute(f"UPDATE coats SET {pre}mask=?, {pre}prepared=? WHERE id=?", (db.rel(mp), db.rel(prepared), cid))
    return {"ok": True}


# ------------------------------------------------------------------ mannequins

@app.get("/api/mannequins")
def list_mannequins(archived: int = 0):
    with db.connect() as c:
        rows = c.execute("SELECT * FROM mannequins WHERE (archived=0 OR ?) ORDER BY pending DESC, id",
                         (archived,)).fetchall()
        tasks = c.execute("SELECT * FROM tasks WHERE kind='white' AND status IN ('queued','running','error') "
                          "ORDER BY id DESC").fetchall()
    return {"mannequins": [db.row(r) for r in rows], "white_tasks": [db.row(t) for t in tasks]}


@app.post("/api/mannequins")
async def upload_mannequin(file: UploadFile = File(...), name: str = Form(""), view: str = Form("front")):
    if view not in ("front", "side", "back"):
        raise Plain("View must be front, side or back.")
    data = await read_upload(file, "mannequin photo")
    fmt, size = check_image(data, "mannequin photo")
    p = db.DIRS["mannequins"] / safe_name("mannequin", fmt)
    p.write_bytes(data)
    nm = clean_name(name or Path(file.filename or "").stem, "mannequin")
    with db.connect() as c:
        cur = c.execute("INSERT INTO mannequins(name, view, file, width, height, source, created) "
                        "VALUES(?,?,?,?,?,'upload',?)", (nm, view, db.rel(p), size[0], size[1], db.now()))
    warn = [] if min(size) >= MIN_SHORT_SIDE else [f"This photo's short side is {min(size)} px; results will be small."]
    return {"id": cur.lastrowid, "warnings": warn}


@app.get("/api/mannequins/{mid}/file")
def mannequin_file(mid: int):
    with db.connect() as c:
        r = get(c, "mannequins", mid)
    return FileResponse(db.abspath(r["file"]))


@app.patch("/api/mannequins/{mid}")
async def edit_mannequin(mid: int, request: Request):
    body = await request.json()
    with db.connect() as c:
        get(c, "mannequins", mid)
        if "name" in body:
            c.execute("UPDATE mannequins SET name=? WHERE id=?", (clean_name(body["name"], "mannequin"), mid))
        if "view" in body:
            if body["view"] not in ("front", "side", "back"):
                raise Plain("View must be front, side or back.")
            c.execute("UPDATE mannequins SET view=? WHERE id=?", (body["view"], mid))
        if "archived" in body:
            c.execute("UPDATE mannequins SET archived=? WHERE id=?", (1 if body["archived"] else 0, mid))
    return {"ok": True}


@app.post("/api/mannequins/{mid}/crop")
async def crop_mannequin(mid: int, request: Request):
    """Crop to a box in image pixels. The old file is kept; nothing is enlarged."""
    b = await request.json()
    with db.connect() as c:
        r = get(c, "mannequins", mid)
    with Image.open(db.abspath(r["file"])) as im:
        im = ImageOps.exif_transpose(im)
        W, H = im.size
        x, y = max(0, int(b["x"])), max(0, int(b["y"]))
        w, h = min(W - x, int(b["w"])), min(H - y, int(b["h"]))
        if w < 64 or h < 64:
            raise Plain("The crop is too small (under 64 px).")
        out = im.crop((x, y, x + w, y + h))
        p = db.DIRS["mannequins"] / safe_name("mannequin", "PNG")
        out.save(p)
    with db.connect() as c:
        c.execute("UPDATE mannequins SET file=?, width=?, height=? WHERE id=?", (db.rel(p), w, h, mid))
    return {"ok": True, "width": w, "height": h}


@app.post("/api/mannequins/{mid}/white")
def white_version(mid: int):
    with db.connect() as c:
        get(c, "mannequins", mid)
        cur = c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('white', ?, ?)", (mid, db.now()))
    return {"task_id": cur.lastrowid}


@app.post("/api/mannequins/{mid}/approve")
def approve_mannequin(mid: int):
    with db.connect() as c:
        get(c, "mannequins", mid)
        c.execute("UPDATE mannequins SET pending=0 WHERE id=?", (mid,))
    return {"ok": True}


@app.post("/api/mannequins/{mid}/discard")
def discard_mannequin(mid: int):
    with db.connect() as c:
        r = get(c, "mannequins", mid)
        if not r["pending"]:
            raise Plain("Only a version waiting for approval can be discarded; archive others instead.")
        c.execute("UPDATE mannequins SET pending=0, archived=1 WHERE id=?", (mid,))
    return {"ok": True}


# ------------------------------------------------------------------ jobs

def add_images(c, job_id, mannequin_ids, seeds_per_mannequin):
    for mid, seeds in zip(mannequin_ids, seeds_per_mannequin):
        for s in seeds:
            c.execute("INSERT INTO images(job_id, mannequin_id, seed, created) VALUES(?,?,?,?)",
                      (job_id, mid, s, db.now()))


@app.post("/api/jobs")
async def create_job(request: Request):
    b = await request.json()
    with db.connect() as c:
        coat = get(c, "coats", int(b.get("coat_id", 0)))
        if coat["cutout_status"] != "ready" or not coat["prepared"]:
            raise Plain("The coat cutout is not ready yet. Wait for it to appear, then generate.")
        mids = [int(m) for m in b.get("mannequin_ids", [])]
        if not mids:
            raise Plain("Choose at least one mannequin.")
        skipped = []
        for m in list(mids):
            mm = get(c, "mannequins", m)
            if mm["pending"] or mm["archived"]:
                raise Plain(f"Mannequin '{mm['name']}' is not available.")
            view = mm["view"] if mm["view"] in SIDE_PREFIX else "front"
            if not coat.get(f"{SIDE_PREFIX[view]}original"):
                # match views: a side pose needs a side photo, a back pose a back photo; never invented
                skipped.append({"mannequin": mm["name"], "reason": f"no {view} photo of this coat"})
                mids.remove(m)
        if not mids:
            raise Plain("None of the chosen mannequins can be used: " +
                        "; ".join(f"{s['mannequin']}: {s['reason']}" for s in skipped) + ".")
        versions = int(b.get("versions", 4))
        if not 1 <= versions <= 8:
            raise Plain("Versions per pose must be 1 to 8.")
        size = b.get("size", "standard")
        if size not in ("standard", "large"):
            raise Plain("Size must be standard or large.")
        facts = (b.get("facts") or "").strip()
        if len(facts) > 2000:
            raise Plain("The coat facts are too long (over 2000 characters).")
        cur = c.execute("INSERT INTO jobs(coat_id, details, facts, size, versions, mannequin_ids, parent_id, created) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (coat["id"], json.dumps(b.get("details") or {}), facts, size, versions, json.dumps(mids),
                         b.get("parent_id"), db.now()))
        jid = cur.lastrowid
        start = int(b.get("first_seed", 1))
        add_images(c, jid, mids, [range(start, start + versions)] * len(mids))
    return {"job_id": jid, "skipped": skipped}


def job_view(c, jid):
    job = get(c, "jobs", jid)
    coat = get(c, "coats", job["coat_id"])
    imgs = [db.row(r) for r in c.execute("SELECT * FROM images WHERE job_id=? ORDER BY mannequin_id, seed", (jid,))]
    mans = {r["id"]: db.row(r) for r in c.execute(
        f"SELECT * FROM mannequins WHERE id IN ({','.join('?' * len(job['mannequin_ids']))})", job["mannequin_ids"])}
    for im in imgs:
        im.pop("meta", None)
        im["mannequin_name"] = mans.get(im["mannequin_id"], {}).get("name", "?")
        im["mannequin_view"] = mans.get(im["mannequin_id"], {}).get("view", "front")
    ahead = c.execute("SELECT COUNT(DISTINCT images.job_id) FROM images JOIN jobs ON jobs.id=images.job_id "
                      "WHERE images.status IN ('queued','running') AND jobs.status IN ('queued','running') "
                      "AND images.job_id < ?", (jid,)).fetchone()[0]
    ahead_imgs = c.execute("SELECT COUNT(*) FROM images JOIN jobs ON jobs.id=images.job_id "
                           "WHERE images.status IN ('queued','running') AND jobs.status IN ('queued','running') "
                           "AND images.job_id < ?", (jid,)).fetchone()[0]
    left = sum(1 for i in imgs if i["status"] in ("queued", "running"))
    job["coat"] = {k: coat[k] for k in ("id", "name", "width", "height")}
    job["coat"]["has_back"] = bool(coat["back_original"])
    job["coat"]["has_side"] = bool(coat.get("side_original"))
    job["images"] = imgs
    job["queue_jobs_ahead"] = ahead
    job["eta_seconds"] = (ahead_imgs + left) * SECONDS.get(job["size"], 30) if left else 0
    job["counts"] = {s: sum(1 for i in imgs if i["status"] == s)
                     for s in ("queued", "running", "done", "error", "cancelled")}
    job["approved"] = sum(1 for i in imgs if i["decision"] == "approved")
    job["check_logo"] = bool((job["details"] or {}).get("badge"))
    job["reject_reasons"] = REJECT_REASONS
    return job


@app.get("/api/jobs")
def list_jobs(q: str = ""):
    with db.connect() as c:
        rows = c.execute("SELECT jobs.*, coats.name AS coat_name FROM jobs JOIN coats ON coats.id=jobs.coat_id "
                         "WHERE coats.name LIKE ? ORDER BY jobs.id DESC LIMIT 200", (f"%{q}%",)).fetchall()
        out = []
        for r in rows:
            d = db.row(r)
            d["done"] = c.execute("SELECT COUNT(*) FROM images WHERE job_id=? AND status='done'", (d["id"],)).fetchone()[0]
            d["total"] = c.execute("SELECT COUNT(*) FROM images WHERE job_id=?", (d["id"],)).fetchone()[0]
            d["approved"] = c.execute("SELECT COUNT(*) FROM images WHERE job_id=? AND decision='approved'",
                                      (d["id"],)).fetchone()[0]
            out.append(d)
    return {"jobs": out}


@app.get("/api/jobs/{jid}")
def get_job(jid: int):
    with db.connect() as c:
        return job_view(c, jid)


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: int):
    with db.connect() as c:
        get(c, "jobs", jid)
        c.execute("UPDATE jobs SET status='cancelled' WHERE id=? AND status IN ('queued','running')", (jid,))
        n = c.execute("UPDATE images SET status='cancelled' WHERE job_id=? AND status='queued'", (jid,)).rowcount
    return {"ok": True, "cancelled_images": n,
            "note": "The image being made right now (if any) finishes first."}


@app.post("/api/jobs/{jid}/more")
async def more(jid: int, request: Request):
    b = await request.json() if (await request.body()) else {}
    n = int(b.get("n", 4))
    if not 1 <= n <= 8:
        raise Plain("You can add 1 to 8 images per pose at a time.")
    with db.connect() as c:
        job = get(c, "jobs", jid)
        seeds = []
        for mid in job["mannequin_ids"]:
            top = c.execute("SELECT COALESCE(MAX(seed),0) FROM images WHERE job_id=? AND mannequin_id=?",
                            (jid, mid)).fetchone()[0]
            seeds.append(range(top + 1, top + 1 + n))
        add_images(c, jid, job["mannequin_ids"], seeds)
        c.execute("UPDATE jobs SET status='queued' WHERE id=?", (jid,))
    return {"ok": True}


@app.post("/api/jobs/{jid}/repeat")
def repeat(jid: int):
    """Same coat, mannequins, details, facts, size and count; new seeds after the old ones."""
    with db.connect() as c:
        job = get(c, "jobs", jid)
        top = c.execute("SELECT COALESCE(MAX(seed),0) FROM images WHERE job_id=?", (jid,)).fetchone()[0]
        cur = c.execute("INSERT INTO jobs(coat_id, details, facts, size, versions, mannequin_ids, parent_id, created) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (job["coat_id"], json.dumps(job["details"]), job["facts"], job["size"], job["versions"],
                         json.dumps(job["mannequin_ids"]), jid, db.now()))
        nj = cur.lastrowid
        add_images(c, nj, job["mannequin_ids"], [range(top + 1, top + 1 + job["versions"])] * len(job["mannequin_ids"]))
    return {"job_id": nj}


# ------------------------------------------------------------------ images

@app.get("/api/images/{iid}/file")
def image_file(iid: int):
    with db.connect() as c:
        r = get(c, "images", iid)
    if not r["file"]:
        raise Plain("This image is not ready.", 404)
    return FileResponse(db.abspath(r["file"]))


@app.get("/api/images/{iid}/meta")
def image_meta(iid: int):
    with db.connect() as c:
        r = get(c, "images", iid)
    return r["meta"] or {}


@app.post("/api/images/{iid}/decision")
async def decide(iid: int, request: Request):
    b = await request.json()
    d = b.get("decision")
    if d not in ("approved", "rejected", None):
        raise Plain("Decision must be approved or rejected.")
    reasons = [r for r in b.get("reasons", []) if r in REJECT_REASONS]
    with db.connect() as c:
        r = get(c, "images", iid)
        if r["status"] != "done":
            raise Plain("Only finished images can be approved or rejected.")
        c.execute("UPDATE images SET decision=?, reasons=? WHERE id=?",
                  (d, json.dumps(reasons if d == "rejected" else []), iid))
        if d == "approved" and not r["matte"] and not c.execute(
                "SELECT 1 FROM tasks WHERE kind='matte' AND ref_id=? AND status IN ('queued','running')", (iid,)).fetchone():
            c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('matte', ?, ?)", (iid, db.now()))
    return {"ok": True}


def finished_image(c, iid, fmt):
    r = get(c, "images", iid)
    if r["decision"] != "approved":
        raise Plain("Only approved images can be downloaded.")
    if not r["matte"]:
        raise Plain("The background cutout for this image is still being made. Try again in a few seconds.", 409)
    with Image.open(db.abspath(r["file"])) as im:
        img = im.convert("RGB")
    with Image.open(db.abspath(r["matte"])) as m:
        alpha = np.asarray(m.convert("L")).astype(np.float32) / 255
    buf = io.BytesIO()
    if fmt == "png":
        cutout.with_alpha(img, alpha).save(buf, "PNG")
    else:
        cutout.on_white(img, alpha).save(buf, "JPEG", quality=95)
    return r, buf.getvalue()


@app.get("/api/images/{iid}/download")
def download(iid: int, fmt: str = "png"):
    if fmt not in ("png", "jpg"):
        raise Plain("Format must be png or jpg.")
    with db.connect() as c:
        r, data = finished_image(c, iid, fmt)
    name = f"job{r['job_id']}_img{iid}_seed{r['seed']}.{fmt}"
    return Response(data, media_type="image/png" if fmt == "png" else "image/jpeg",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/jobs/{jid}/download.zip")
def download_zip(jid: int):
    with db.connect() as c:
        get(c, "jobs", jid)
        ids = [r["id"] for r in c.execute("SELECT id FROM images WHERE job_id=? AND decision='approved'", (jid,))]
        if not ids:
            raise Plain("No approved images in this job yet.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for iid in ids:
                for fmt in ("png", "jpg"):
                    r, data = finished_image(c, iid, fmt)
                    z.writestr(f"job{jid}_img{iid}_seed{r['seed']}.{fmt}", data)
                z.writestr(f"job{jid}_img{iid}_settings.json", json.dumps(r["meta"], indent=2))
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="job{jid}_approved.zip"'})


# ------------------------------------------------------------------ products (one folder = one product)

def _product_name(rel: str) -> str:
    """The product is the folder a file sits in: 'catalog/red_coat/1.jpg' and 'red_coat/1.jpg' -> red_coat."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    return parts[-2] if len(parts) >= 2 else "product"


def _resort(c, pid):
    pl.resort(c, pid, pc.ptype(c, pid))


def _queue_label(c, pid):
    pl.queue_work(c, pid)
    pl.refresh(c, pid)


@app.post("/api/products")
async def upload_products(files: list[UploadFile] = File(...), paths: list[str] = Form([]),
                          ptype: str = Form("clothes")):
    """A folder upload from the page. Each folder is one product (folder name = SKU); a folder of product
    folders works too. Same rules as the inbox: a finished product is never overwritten."""
    if ptype not in pl.TYPES:
        raise Plain("Choose the product type: clothes or general.")
    groups = {}
    for i, f in enumerate(files):
        rel = (paths[i] if i < len(paths) and paths[i] else f.filename) or "photo"
        data = await f.read(30 * 1024 * 1024 + 1)
        groups.setdefault(_product_name(rel), []).append((Path(rel).name, data))
    out = []
    with db.connect() as c:
        for name, items in groups.items():
            try:
                r = pl.ingest(c, ptype, name, items, "upload " + time.strftime("%Y-%m-%d %H:%M"))
            except ValueError as e:
                r = {"product_id": None, "action": "held", "detail": str(e)}
            out.append(dict(r, name=name))
    return {"products": out, "ignored": []}


def _refresh(c, pid):
    """After a change: back to review if it was approved; re-render what can be rendered now (CPU); queue
    BiRefNet for photos that now need a cutout."""
    pl.unapprove(c, pid)
    if c.execute("SELECT 1 FROM tasks WHERE kind='label' AND ref_id=? AND status IN ('queued','running')",
                 (pid,)).fetchone():
        pl.refresh(c, pid)
        return
    for ph in pc.photos(c, pid):
        try:
            pc.render(c, ph)
        except ValueError as e:
            raise Plain(str(e)) from None
    if pc.needs_mask(c, pid):
        pc.queue_task(c, "process", pid)
    pl.refresh(c, pid)


def _product_view(c, pid):
    p = get(c, "products", pid)
    photos = []
    for r in pc.photos(c, pid):
        for k in ("file", "label_raw", "dhash", "auto_mask"):
            r.pop(k, None)
        r["has_mask"] = bool(r.pop("mask", None))
        r["processed"] = bool(r["processed"])
        r["png"] = bool(r.get("png"))
        photos.append(r)
    views = {}
    for v in ("front", "side", "back"):
        cand = [x for x in photos if x["status"] == "kept" and x["view"] == v]
        views[v] = max(cand, key=lambda x: x["width"] * x["height"])["id"] if cand else None
    coat = c.execute("SELECT id FROM coats WHERE product_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    whole = [x for x in photos if x["status"] == "kept" and x["view"] in ("front", "side", "back")]
    thumbs = []
    if p.get("thumb_job_id"):
        j = c.execute("SELECT method, status, mannequin_ids FROM jobs WHERE id=?", (p["thumb_job_id"],)).fetchone()
        for im in c.execute("SELECT id, seed, status, error, decision FROM images WHERE job_id=? ORDER BY seed",
                            (p["thumb_job_id"],)):
            thumbs.append(dict(im))
        p["thumb_method"] = j["method"] if j else None
        p["thumb_mannequin_id"] = json.loads(j["mannequin_ids"])[0] if j else None
        p["thumb_job_status"] = j["status"] if j else None
    bf = pc.best_front(c, pid)
    if p["type"] == "general":
        bf = next((r for r in pc.photos(c, pid, kept_only=True) if r["view"] in pc.EXPORT_VIEWS), None)
    plan, missing = pc.export_plan(c, pid)
    p.update(thumbs=thumbs, best_front_id=bf["id"] if bf else None,
             export_plan=[{"file": f, "source": k, "png": bool(g)} for f, _, k, g in plan], export_missing=missing)
    p["flags"] = json.loads(p.get("flags") or "[]")
    p["thumb_report"] = json.loads(p.get("thumb_report") or "{}")
    for k in ("ingest_flags", "thumb_final", "thumb_png", "thumb_before"):
        p["has_" + k] = bool(p.pop(k, None))
    p["blocking"] = [f for f in p["flags"] if f["code"] in pl.BLOCKING]
    p.update(photos=photos, views=views, coat_id=coat["id"] if coat else None,
             on_mannequin=None if not whole or any(x["on_body"] is None for x in whole)
             else all(x["on_body"] for x in whole))
    return p


@app.get("/api/products")
def list_products(q: str = "", status: str = "", type: str = ""):
    with db.connect() as c:
        out = []
        sql, args = "SELECT id FROM products WHERE name LIKE ?", [f"%{q}%"]
        if status:
            sql += " AND status=?"
            args.append(status)
        if type:
            sql += " AND type=?"
            args.append(type)
        for r in c.execute(sql + " ORDER BY id DESC", args).fetchall():
            v = _product_view(c, r["id"])
            v["counts"] = {"total": len(v["photos"]), "kept": sum(1 for x in v["photos"] if x["status"] == "kept")}
            out.append(v)
        counts = {s: 0 for s in pl.STATUSES}
        for r in c.execute("SELECT status, COUNT(*) n FROM products GROUP BY status"):
            counts[r["status"]] = r["n"]
    return {"products": out, "status_counts": counts}


@app.get("/api/products/{pid}")
def get_product(pid: int):
    with db.connect() as c:
        return _product_view(c, pid)


@app.get("/api/products/{pid}/photos/{phid}/file")
def product_photo_file(pid: int, phid: int):
    with db.connect() as c:
        r = c.execute("SELECT file FROM product_photos WHERE id=? AND product_id=?", (phid, pid)).fetchone()
    if not r:
        raise Plain("That photo does not exist.", 404)
    return FileResponse(db.abspath(r["file"]), headers={"Cache-Control": "max-age=3600"})


@app.post("/api/products/{pid}/photos/{phid}")
async def update_product_photo(pid: int, phid: int, request: Request):
    """One-click corrections: {"view": "back"} sets the label; {"keep": true|false} overrides the sorting."""
    b = await request.json()
    with db.connect() as c:
        r = c.execute("SELECT * FROM product_photos WHERE id=? AND product_id=?", (phid, pid)).fetchone()
        if not r:
            raise Plain("That photo does not exist.", 404)
        if "view" in b:
            if b["view"] not in PHOTO_VIEWS:
                raise Plain("The label must be front, side, back, close-up or other.")
            c.execute("UPDATE product_photos SET view=?, view_source='user' WHERE id=?", (b["view"], phid))
            pc.default_order(c, pid)
        if "keep" in b:
            c.execute("UPDATE product_photos SET keep_user=? WHERE id=?",
                      (None if b["keep"] is None else int(bool(b["keep"])), phid))
            _resort(c, pid)
            pc.default_order(c, pid)
            _queue_label(c, pid)
        if "allow_upscale" in b:
            c.execute("UPDATE product_photos SET allow_upscale=? WHERE id=?", (int(bool(b["allow_upscale"])), phid))
        if "cut" in b:      # close-ups: remove the background (true) or keep it (false); null = the config default
            c.execute("UPDATE product_photos SET cut=? WHERE id=?", (None if b["cut"] is None else int(bool(b["cut"])), phid))
        if "crop" in b:
            box = b["crop"]
            if box is not None and (not isinstance(box, list) or len(box) != 4):
                raise Plain("The crop must be [left, top, right, bottom] in photo pixels.")
            c.execute("UPDATE product_photos SET crop=? WHERE id=?", (None if box is None else json.dumps(box), phid))
        _refresh(c, pid)
        c.execute("UPDATE products SET updated=? WHERE id=?", (db.now(), pid))
        return _product_view(c, pid)


@app.post("/api/products/{pid}/coat")
def product_coat(pid: int):
    """Use the product: a coat made of its matched photos (front, side, back). Re-used while those photos
    stay the same; a new coat (and cutout) when you change a label or the photos."""
    with db.connect() as c:
        v = _product_view(c, pid)
        if v["status"] in ("waiting", "processing"):
            raise Plain("The photos are still being processed. Wait a moment and try again.")
        if not v["views"]["front"]:
            raise Plain("This product has no photo labeled front. Set a label with one click, then try again.")
        ph = {x["id"]: c.execute("SELECT * FROM product_photos WHERE id=?", (x["id"],)).fetchone()
              for x in v["photos"] if x["id"] in v["views"].values()}
        sel = {k: (ph[i] if i else None) for k, i in v["views"].items()}
        files = {k: (r["file"] if r else None) for k, r in sel.items()}
        old = c.execute("SELECT * FROM coats WHERE product_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        if old and (old["original"], old["side_original"], old["back_original"]) == \
                (files["front"], files["side"], files["back"]) and old["cutout_status"] != "error":
            return {"coat_id": old["id"], "reused": True}
        wh = {k: ((r["width"], r["height"]) if r else (None, None)) for k, r in sel.items()}
        cid = c.execute("INSERT INTO coats(name, original, side_original, back_original, width, height, side_width, "
                        "side_height, back_width, back_height, product_id, cutout_status, created) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?, 'queued', ?)",
                        (v["name"], files["front"], files["side"], files["back"], *wh["front"], *wh["side"],
                         *wh["back"], pid, db.now())).lastrowid
        c.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('cutout', ?, ?)", (cid, db.now()))
    return {"coat_id": cid, "reused": False}


@app.get("/api/products/{pid}/photos/{phid}/{kind}")
def product_photo_kind(pid: int, phid: int, kind: str):
    """kind = processed | png | mask (your brush mask if saved, else the automatic one) | auto_mask"""
    if kind not in ("processed", "png", "mask", "auto_mask"):
        raise Plain("Unknown file.", 404)
    with db.connect() as c:
        r = c.execute("SELECT * FROM product_photos WHERE id=? AND product_id=?", (phid, pid)).fetchone()
    if not r:
        raise Plain("That photo does not exist.", 404)
    f = {"processed": r["processed"], "png": r["png"], "mask": r["mask"] or r["auto_mask"],
         "auto_mask": r["auto_mask"]}[kind]
    if not f:
        raise Plain("That file is not ready yet.", 404)
    return FileResponse(db.abspath(f), headers={"Cache-Control": "no-store"})


@app.post("/api/products/{pid}/photos/{phid}/mask")
async def product_photo_mask(pid: int, phid: int, mask: UploadFile = File(...)):
    """Brush fix of a cutout: save your mask and re-render on the standard canvas. The photo is never changed."""
    data = await mask.read(30 * 1024 * 1024 + 1)
    check_image(data, "mask")
    with db.connect() as c:
        r = db.row(c.execute("SELECT * FROM product_photos WHERE id=? AND product_id=?", (phid, pid)).fetchone())
        if not r:
            raise Plain("That photo does not exist.", 404)
        if not pl.wants_cut(pc.ptype(c, pid), r):
            raise Plain("This photo keeps its background, so it has no cutout to fix.")
        with Image.open(io.BytesIO(data)) as m:
            m = m.convert("L")
            if m.size != (r["width"], r["height"]):
                raise Plain(f"The mask is {m.size[0]}x{m.size[1]} but the photo is {r['width']}x{r['height']}.")
            folder = db.abspath(c.execute("SELECT folder FROM products WHERE id=?", (pid,)).fetchone()["folder"])
            out = folder / f"usermask_{phid}.png"
            m.save(out)
        c.execute("UPDATE product_photos SET mask=? WHERE id=?", (db.rel(out), phid))
        pl.unapprove(c, pid)
        try:
            pc.render(c, db.row(c.execute("SELECT * FROM product_photos WHERE id=?", (phid,)).fetchone()))
        except ValueError as e:
            raise Plain(str(e)) from None
        return _product_view(c, pid)


@app.delete("/api/products/{pid}/photos/{phid}/mask")
def product_photo_mask_reset(pid: int, phid: int):
    with db.connect() as c:
        c.execute("UPDATE product_photos SET mask=NULL WHERE id=? AND product_id=?", (phid, pid))
        pc.render(c, db.row(c.execute("SELECT * FROM product_photos WHERE id=?", (phid,)).fetchone()))
        pl.unapprove(c, pid)
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/{pid}/order")
async def product_order(pid: int, request: Request):
    """Your order of the photos (list of photo ids). Export order: front, side, back, close-ups; your order inside."""
    ids = [int(i) for i in (await request.json()).get("ids", [])]
    with db.connect() as c:
        own = {r["id"] for r in c.execute("SELECT id FROM product_photos WHERE product_id=?", (pid,))}
        if set(ids) - own:
            raise Plain("Those photos are not all from this product.")
        for i, phid in enumerate(ids):
            c.execute("UPDATE product_photos SET ord=? WHERE id=?", (i, phid))
        c.execute("UPDATE products SET order_user=1, updated=? WHERE id=?", (db.now(), pid))
        pl.unapprove(c, pid)
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/{pid}/thumbnails")
async def product_thumbnails(pid: int, request: Request):
    """New thumbnail versions of the best front photo on one posed mannequin (clothes only). Defaults: config."""
    b = await request.json()
    st = pl.type_cfg("clothes")["steps"]["thumbnail"]
    with db.connect() as c:
        p = get(c, "products", pid)
        if p["type"] != "clothes":
            raise Plain("General products have no FLUX thumbnail: the first photo is the thumbnail.")
        if p["status"] in ("waiting", "processing") and not p["thumb_job_id"]:
            raise Plain("Wait until the photos are processed.")
        man = b.get("mannequin_id") or pc.mannequin_by_name(c, st["mannequin"])
        try:
            jid = pc.make_thumbnail_job(c, pid, int(man or 0), b.get("method") or st["method"], b.get("facts") or "",
                                        int(b.get("versions") or st["versions"]), int(b.get("first_seed", 1)),
                                        b.get("size") or st["size"])
        except ValueError as e:
            raise Plain(str(e)) from None
        pl.refresh(c, pid)
        return {"job_id": jid}


@app.post("/api/products/{pid}/thumbnails/more")
def product_thumbnails_more(pid: int):
    """'Make 2 more' (the number is in the config) when every version was rejected."""
    with db.connect() as c:
        get(c, "products", pid)
        try:
            pc.more_versions(c, pid, int(pl.type_cfg("clothes")["steps"]["thumbnail"].get("more", 2)))
        except ValueError as e:
            raise Plain(str(e)) from None
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/{pid}/versions/{iid}")
async def product_version_decision(pid: int, iid: int, request: Request):
    """{"decision": "rejected" | null} for one thumbnail version."""
    d = (await request.json()).get("decision")
    if d not in ("rejected", None):
        raise Plain("Use approve for approving; here only rejected or null.")
    with db.connect() as c:
        p = get(c, "products", pid)
        im = c.execute("SELECT * FROM images WHERE id=? AND job_id=?", (iid, p["thumb_job_id"] or -1)).fetchone()
        if not im:
            raise Plain("That version is not a thumbnail of this product.")
        c.execute("UPDATE images SET decision=? WHERE id=?", (d, iid))
        if p["thumb_image_id"] == iid and d == "rejected":
            c.execute("UPDATE products SET thumb_image_id=NULL, thumb_final=NULL, thumb_png=NULL, thumb_before=NULL, "
                      "thumb_report=NULL, approved=NULL WHERE id=?", (pid,))
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/{pid}/thumbnail")
async def approve_thumbnail(pid: int, request: Request):
    """Clothes: {"image_id": N} approves that version (it is then cut out, colour-matched and exported);
    {"use_real": true} uses the real front photo as 01; {"image_id": null} clears the approval."""
    b = await request.json()
    iid = b.get("image_id")
    with db.connect() as c:
        p = get(c, "products", pid)
        if p["type"] != "clothes":
            raise Plain("General products are approved with Approve; the first photo is the thumbnail.")
        if p["status"] in ("waiting", "processing") and iid is not None and not p["thumb_job_id"]:
            raise Plain("Wait until the photos are processed.")
        c.execute("UPDATE products SET thumb_final=NULL, thumb_png=NULL, thumb_before=NULL, thumb_report=NULL "
                  "WHERE id=?", (pid,))
        if b.get("use_real"):
            if not pc.best_front(c, pid):
                raise Plain("There is no front photo to use.")
            c.execute("UPDATE products SET thumb_image_id=NULL, thumb_choice='real' WHERE id=?", (pid,))
            pc.approve_and_export(c, pid)
        elif iid is not None:
            im = c.execute("SELECT * FROM images WHERE id=? AND job_id=? AND status='done'",
                           (int(iid), p["thumb_job_id"] or -1)).fetchone()
            if not im:
                raise Plain("That version is not a finished thumbnail of this product.")
            c.execute("UPDATE images SET decision=NULL WHERE job_id=? AND decision='approved'", (p["thumb_job_id"],))
            c.execute("UPDATE images SET decision='approved' WHERE id=?", (int(iid),))
            c.execute("UPDATE products SET thumb_image_id=?, thumb_choice='flux', approved=NULL, updated=? WHERE id=?",
                      (int(iid), db.now(), pid))
            if pl.step("clothes", "thumbnail_cutout") or pl.step("clothes", "color_match"):
                pc.queue_task(c, "thumbfinish", pid)       # GPU worker: cutout + colour match, then export
            else:
                pc.approve_and_export(c, pid)
        else:
            c.execute("UPDATE images SET decision=NULL WHERE job_id=? AND decision='approved'", (p["thumb_job_id"] or -1,))
            c.execute("UPDATE products SET thumb_image_id=NULL, thumb_choice=NULL, approved=NULL WHERE id=?", (pid,))
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/approve")
async def approve_many(request: Request):
    """General products (one or many): approve and export. Clothes are approved by choosing a thumbnail."""
    ids = [int(i) for i in (await request.json()).get("ids", [])]
    done, skipped = [], []
    with db.connect() as c:
        for pid in ids:
            p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
            if not p:
                skipped.append({"id": pid, "reason": "no such product"})
            elif p["type"] != "general":
                skipped.append({"id": pid, "sku": p["name"], "reason": "clothes: choose a thumbnail"})
            elif pl.refresh(c, pid) not in ("needs_review", "approved", "exported"):
                skipped.append({"id": pid, "sku": p["name"], "reason": f"status is {p['status']}"})
            else:
                done.append({"id": pid, "sku": p["name"], "status": pc.approve_and_export(c, pid)})
    return {"approved": done, "skipped": skipped}


@app.post("/api/products/{pid}/unapprove")
def unapprove_product(pid: int):
    with db.connect() as c:
        get(c, "products", pid)
        pl.unapprove(c, pid)
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.post("/api/products/{pid}/retry")
def retry_product(pid: int):
    """After an error: clear it and run the product's steps again (finished outputs are reused)."""
    with db.connect() as c:
        p = get(c, "products", pid)
        c.execute("UPDATE products SET error=NULL, export_error=NULL WHERE id=?", (pid,))
        if p["thumb_choice"] == "flux" and p["thumb_image_id"] and not p["thumb_final"]:
            pc.queue_task(c, "thumbfinish", pid)
        else:
            pl.queue_work(c, pid)
        pl.refresh(c, pid)
        return _product_view(c, pid)


@app.get("/api/products/{pid}/thumb/{kind}")
def product_thumb_file(pid: int, kind: str):
    """before | after (the approved thumbnail cut out, before/after colour matching) | png"""
    col = {"before": "thumb_before", "after": "thumb_final", "png": "thumb_png"}.get(kind)
    if not col:
        raise Plain("Unknown file.", 404)
    with db.connect() as c:
        r = get(c, "products", pid)
    if not r[col]:
        raise Plain("That file is not ready yet.", 404)
    return FileResponse(db.abspath(r[col]), headers={"Cache-Control": "no-store"})


@app.get("/api/config")
def get_config():
    with db.connect() as c:
        mans = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM mannequins WHERE archived=0 AND pending=0")}
    cfg = pl.config()
    return {"types": cfg["types"], "later": cfg.get("later", {}), "inbox": cfg["inbox"], "checks": cfg["checks"],
            "statuses": pl.STATUSES, "mannequins": mans, "file": "config/pipeline.json"}


@app.get("/api/inbox")
def inbox_state():
    with db.connect() as c:
        ev = [dict(r) for r in c.execute("SELECT * FROM inbox_events ORDER BY id DESC LIMIT 50")]
        return {"waiting": inbox.pending(c), "events": ev}


@app.post("/api/products/{pid}/export")
def export_one(pid: int):
    with db.connect() as c:
        get(c, "products", pid)
        try:
            dest, report, missing = pc.export_product(c, pid)
        except ValueError as e:
            raise Plain(str(e)) from None
        pl.refresh(c, pid)
    return {"folder": f"ready/{dest.name}", "files": report, "not_processed_yet": missing}


@app.get("/api/products/{pid}/export.zip")
def export_one_zip(pid: int):
    with db.connect() as c:
        p = get(c, "products", pid)
        try:
            dest, _, _ = pc.export_product(c, pid)
        except ValueError as e:
            raise Plain(str(e)) from None
    data = pc.zip_dirs([dest], db.READY)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{p["name"]}.zip"'})


@app.get("/api/export/all.zip")
def export_all_zip():
    """Every product that is ready, one folder each. A product that cannot be exported is listed, not fatal."""
    done, failed = [], []
    with db.connect() as c:
        for r in c.execute("SELECT id, name FROM products WHERE status IN ('approved','exported') ORDER BY name").fetchall():
            try:
                done.append(pc.export_product(c, r["id"])[0])
            except Exception as e:  # noqa: BLE001 - one product must not stop the rest
                failed.append(f"{r['name']}: {e}")
                c.execute("UPDATE products SET export_error=? WHERE id=?", (str(e)[:300], r["id"]))
    if not done:
        raise Plain("No approved product to export. " + "; ".join(failed))
    data = pc.zip_dirs(done, db.READY)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="export.zip"',
                             "X-Export-Failed": str(len(failed))})


@app.get("/api/settings")
def get_settings():
    with db.connect() as c:
        return {k: pc.setting(c, k) for k in pc.SETTINGS} | {"methods": pc.METHODS}


@app.post("/api/settings")
async def save_settings(request: Request):
    b = await request.json()
    with db.connect() as c:
        if "thumb_method" in b and b["thumb_method"] not in pc.METHODS:
            raise Plain("Unknown thumbnail method.")
        for k in pc.SETTINGS:
            if k in b:
                pc.set_setting(c, k, b[k])
        return {k: pc.setting(c, k) for k in pc.SETTINGS} | {"methods": pc.METHODS}


@app.post("/api/products/thumbnails/missing")
def thumbnails_for_all():
    """Bulk: first thumbnail versions (config settings) for every clothes product in review that has none."""
    queued, skipped = [], []
    with db.connect() as c:
        for r in c.execute("SELECT id, name FROM products WHERE type='clothes' AND status='needs_review' "
                           "AND thumb_job_id IS NULL").fetchall():
            if pc.auto_thumbnail(c, r["id"]):
                queued.append(r["name"])
            else:
                skipped.append(f"{r['name']}: no front photo or the thumbnail step is off")
            pl.refresh(c, r["id"])
    return {"queued": queued, "skipped": skipped}
