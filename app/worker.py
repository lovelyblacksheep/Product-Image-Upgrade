"""The single GPU worker. Runs queued work one item at a time and keeps
FLUX 3 + its upsampler (and BiRefNet) loaded between jobs.

Order: quick tasks first (coat cutouts, product photo labels, mattes for
downloads, white mannequin versions), then images in job order.
The prompt upsampler runs once per prompt + input images (in practice: once per
product/coat and pose); its text is stored and reused for every seed. It is
greedy, so this gives the same text the pipeline would make for each seed. A failed item is recorded
with a plain-English error and the worker moves on. Items that were running
when the worker stopped are put back in the queue on start.

    python -m app.worker
"""
import os

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import hashlib
import json
import platform
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from PIL import Image, ImageOps

import cutout
import generate as g
from app import colormatch, db, inbox, pipeline as pl, processing as proc, products_core as pc, profiles
from app.common import large_size, plain_error

PROMPT_DRESS = ROOT / "prompts" / "dress.txt"
PROMPT_WHITE = ROOT / "prompts" / "mannequin_white_ui.txt"
PROMPT_M3 = ROOT / "prompts" / "change_pose.txt"

_pipe = None
_nop = None
_biref = None
SIDES = {"front": "", "side": "side_", "back": "back_"}
UPSAMPLE_VERSION = 1   # change to make every stored upsampler text be made again


def pipe():
    global _pipe
    if _pipe is None:
        log("loading FLUX 3 + prompt upsampler ...")
        t = time.time()
        _pipe = g.load_pipeline("flux3", True)
        log(f"loaded in {time.time() - t:.0f}s")
    return _pipe


def nop():
    """The same pipeline without the upsampler step, sharing its weights."""
    global _nop
    if _nop is None:
        _nop = g.without_upsampler(pipe())
    return _nop


def biref():
    global _biref
    if _biref is None:
        _biref = cutout.load_birefnet()
    return _biref


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ------------------------------------------------------------------ tasks

def do_cutout(c, coat_id):
    coat = db.row(c.execute("SELECT * FROM coats WHERE id=?", (coat_id,)).fetchone())
    for side in SIDES.values():
        orig = coat[f"{side}original"]
        if not orig:
            continue
        with Image.open(db.abspath(orig)) as im:
            img = ImageOps.exif_transpose(im).convert("RGB")
        a = cutout.alpha_matte(biref(), img)
        out = db.DIRS["coats"] / f"coat{coat_id}_{side}auto_mask.png"
        Image.fromarray((a * 255).round().astype(np.uint8)).save(out)
        prepared = db.DIRS["coats"] / f"coat{coat_id}_{side}prepared.png"
        cutout.on_white(img, a).save(prepared)
        c.execute(f"UPDATE coats SET {side}auto_mask=?, {side}prepared=? WHERE id=?",
                  (db.rel(out), db.rel(prepared), coat_id))
    c.execute("UPDATE coats SET cutout_status='ready', cutout_error=NULL WHERE id=?", (coat_id,))


def do_label(c, product_id):
    """View labels for a product's kept photos that have none yet. Labels the user set are kept."""
    if not c.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
        raise UserError(f"Product {product_id} no longer exists.")
    rows = c.execute("SELECT * FROM product_photos WHERE product_id=? AND status='kept' AND view IS NULL",
                     (product_id,)).fetchall()
    p = pipe()
    for r in rows:
        img = profiles.open_rgb(db.abspath(r["file"]))
        o = profiles.label_photo(p.prompt_upsampler, p.prompt_upsampler_processor, img)
        c.execute("UPDATE product_photos SET view=?, view_source='model', on_body=?, label_raw=?, label_seconds=? "
                  "WHERE id=? AND view IS NULL",
                  (o["view"], None if o.get("on_body") is None else int(bool(o["on_body"])),
                   o.get("raw"), o["seconds"], r["id"]))
        log(f"product {product_id}: {r['orig_name']} -> {o['view']} ({o['seconds']}s)")
    pc.default_order(c, product_id)
    pl.write_labels(c, product_id)
    c.execute("UPDATE products SET error=NULL, updated=? WHERE id=?", (db.now(), product_id))
    pc.queue_task(c, "process", product_id)


def do_process(c, product_id):
    """Real photos only: BiRefNet masks for the photos that are cut out, then every kept photo is rendered
    (white JPEG + transparent PNG, or close-up crop). Clothes then get their first thumbnail versions."""
    if not c.execute("SELECT 1 FROM products WHERE id=?", (product_id,)).fetchone():
        raise UserError(f"Product {product_id} no longer exists.")
    for ph in pc.needs_mask(c, product_id):
        img, _ = proc.open_photo(db.abspath(ph["file"]))
        a = cutout.alpha_matte(biref(), img)
        out = pc.step_dir(c, product_id, "cutout") / f"mask_{ph['id']}.png"
        Image.fromarray((a * 255).round().astype(np.uint8)).save(out)
        c.execute("UPDATE product_photos SET auto_mask=? WHERE id=?", (db.rel(out), ph["id"]))
    for ph in pc.photos(c, product_id):
        pc.render(c, ph)
    c.execute("UPDATE products SET error=NULL, updated=? WHERE id=?", (db.now(), product_id))
    if pl.refresh(c, product_id) not in ("problem",):
        jid = pc.auto_thumbnail(c, product_id)
        if jid:
            log(f"product {product_id}: thumbnail job {jid} queued")


def do_thumbfinish(c, product_id):
    """The approved thumbnail: cut out onto the same white canvas as the other photos, then its coat colour
    matched to the real front photo (plain code, limited). Saves before/after; then exports if automatic."""
    p = db.row(c.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone())
    if not p or not p["thumb_image_id"]:
        return
    im = c.execute("SELECT file FROM images WHERE id=? AND status='done'", (p["thumb_image_id"],)).fetchone()
    if not im:
        raise UserError("The approved version is not finished.")
    out = pc.step_dir(c, product_id, "thumbnail")
    with Image.open(db.abspath(im["file"])) as x:
        thumb = x.convert("RGB")
    alpha = cutout.alpha_matte(biref(), thumb)
    Image.fromarray((alpha * 255).round().astype(np.uint8)).save(out / "thumb_mask.png")
    report = {"image_id": p["thumb_image_id"]}
    matched = thumb
    if pl.step("clothes", "color_match"):
        f = pc.best_front(c, product_id)
        m = f and (f["mask"] or f["auto_mask"])
        if m:
            real, _ = proc.open_photo(db.abspath(f["file"]))
            try:
                matched, report["color"] = colormatch.match(thumb, alpha, real, proc.mask_to_alpha(db.abspath(m)),
                                                            pl.step("clothes", "color_match"))
            except ValueError as e:
                report["color"] = {"skipped": str(e)}
        else:
            report["color"] = {"skipped": "The real front photo has no cutout to measure."}
    size, mx, my = pl.canvas("clothes")
    if pl.step("clothes", "thumbnail_cutout"):
        before, _, _ = proc.place(thumb, alpha, size, mx, my, False, True)
        after, rgba, info = proc.place(matched, alpha, size, mx, my, False, True)
        report["placement"] = info
        proc.save_png(rgba, out / "thumb_after.png")
        png = db.rel(out / "thumb_after.png")
    else:
        before, after, png = thumb, matched, None
    proc.save_jpeg(before, out / "thumb_before.jpg")
    proc.save_jpeg(after, out / "thumb_after.jpg")
    (out / "report.json").write_text(json.dumps(report, indent=2))
    c.execute("UPDATE products SET thumb_before=?, thumb_final=?, thumb_png=?, thumb_report=?, error=NULL WHERE id=?",
              (db.rel(out / "thumb_before.jpg"), db.rel(out / "thumb_after.jpg"), png, json.dumps(report), product_id))
    pc.approve_and_export(c, product_id)


def do_matte(c, image_id):
    im_row = db.row(c.execute("SELECT * FROM images WHERE id=?", (image_id,)).fetchone())
    src = db.abspath(im_row["file"])
    with Image.open(src) as im:
        img = im.convert("RGB")
    a = cutout.alpha_matte(biref(), img)
    out = src.with_name(src.stem + "_matte.png")
    Image.fromarray((a * 255).round().astype(np.uint8)).save(out)
    c.execute("UPDATE images SET matte=? WHERE id=?", (db.rel(out), image_id))


def do_white(c, mannequin_id, task_id):
    m = db.row(c.execute("SELECT * FROM mannequins WHERE id=?", (mannequin_id,)).fetchone())
    img, info = g.load_image(db.abspath(m["file"]))
    prompt = g.build_prompt(PROMPT_WHITE.read_text(encoding="utf-8"), None)
    out_img, rewritten = g.run_one(pipe(), "flux3", True, prompt, [img], 1)
    out = db.DIRS["mannequins"] / f"mannequin{mannequin_id}_white_t{task_id}.png"
    out_img.save(out)
    cur = c.execute(
        "INSERT INTO mannequins(name, view, file, width, height, pending, source, parent_id, created) "
        "VALUES(?,?,?,?,?,1,'white',?,?)",
        (m["name"] + " (white)", m["view"], db.rel(out), out_img.width, out_img.height, mannequin_id, db.now()))
    out.with_suffix(".json").write_text(json.dumps(
        {"prompt_sent": prompt, "rewritten_prompt": rewritten, "seed": 1, "input": info}, indent=2))
    c.execute("UPDATE tasks SET result=? WHERE id=?", (json.dumps({"mannequin_id": cur.lastrowid}), task_id))


# ------------------------------------------------------------------ images

def do_image(c, im_row):
    import torch
    job = db.row(c.execute("SELECT * FROM jobs WHERE id=?", (im_row["job_id"],)).fetchone())
    coat = db.row(c.execute("SELECT * FROM coats WHERE id=?", (job["coat_id"],)).fetchone())
    man = db.row(c.execute("SELECT * FROM mannequins WHERE id=?", (im_row["mannequin_id"],)).fetchone())
    view = man["view"] if man["view"] in SIDES else "front"
    method = job.get("method") or "dress"
    coat_file = coat[f"{SIDES[view]}prepared"]
    if not coat_file and method != "m3":
        raise UserError(f"This mannequin is a {view} view, but the coat has no {view} photo. "
                        f"It is skipped rather than inventing the {view} of the coat.")
    man_img, man_info = g.load_image(db.abspath(man["file"]))
    size = None
    if job["size"] == "large":
        size = large_size(*man_img.size)
    if method == "m3":
        # M3 change pose: image 1 = the original store photo (not cut out), image 2 = posed mannequin
        if view != "front":
            raise UserError("Change-pose thumbnails use the front photo and a front-view mannequin only.")
        coat_img, coat_info = g.load_image(db.abspath(coat["original"]))
        coat_info.update(index=1, role="store_photo_original", coat_id=coat["id"])
        man_info.update(index=2, role="mannequin", mannequin_id=man["id"], name=man["name"])
        refs, shas = [coat_img, man_img], [coat_info["sha256"], man_info["sha256"]]
        prompt = " ".join(PROMPT_M3.read_text(encoding="utf-8").split())
        if job["facts"].strip():
            prompt += " Coat facts: " + " ".join(job["facts"].split())
        size = size or man_img.size   # the output follows the mannequin, not the square store photo
        infos = [coat_info, man_info]
    else:
        coat_img, coat_info = g.load_image(db.abspath(coat_file))
        man_info.update(index=1, role="mannequin", mannequin_id=man["id"], name=man["name"])
        coat_info.update(index=2, role=f"coat_{view}", coat_id=coat["id"])
        refs, shas = [man_img, coat_img], [man_info["sha256"], coat_info["sha256"]]
        prompt = g.build_prompt(PROMPT_DRESS.read_text(encoding="utf-8"), job["facts"])
        infos = [man_info, coat_info]
    torch.cuda.reset_peak_memory_stats()
    t = time.time()
    rewritten, up = upsampled(c, prompt, refs, shas)
    t1 = time.time()
    out_img, _ = g.run_one(nop(), "flux3", False, rewritten, refs, im_row["seed"], size)
    up["generate_seconds_without_upsampler"] = round(time.time() - t1, 1)
    secs = time.time() - t
    folder = db.DIRS["results"] / f"job{job['id']}"
    folder.mkdir(exist_ok=True)
    out = folder / f"img{im_row['id']}.png"
    tmp = out.with_suffix(".part.png")
    out_img.save(tmp)
    os.replace(tmp, out)
    meta = {
        "image_id": im_row["id"], "job_id": job["id"], "seed": im_row["seed"],
        "model": "flux3", "upsampler": True, "settings": {
            "num_inference_steps": g.MODEL_CFG["flux3"]["steps"], "dtype": "bfloat16, vae float32",
            "size_option": job["size"], "requested_size": list(size) if size else None},
        "inputs": infos, "facts": job["facts"], "details": job["details"], "method": method,
        "prompt_template": str((PROMPT_M3 if method == "m3" else PROMPT_DRESS).relative_to(ROOT)),
        "prompt_sent": prompt,
        "rewritten_prompt": rewritten, "upsampler_text": up, "output_size": list(out_img.size),
        "generate_seconds": round(secs, 1),
        "peak_vram_gib": round(torch.cuda.max_memory_allocated() / 2**30, 1),
        "env": {"python": platform.python_version()},
    }
    out.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    c.execute("UPDATE images SET status='done', file=?, meta=?, finished=? WHERE id=?",
              (db.rel(out), json.dumps(meta), db.now(), im_row["id"]))


def upsampled(c, prompt, images, shas):
    """The upsampler's text for this prompt + these exact input images: stored after the first run
    and reused for every seed. A different prompt, facts text or input photo gives a new key."""
    key = hashlib.sha256(json.dumps({"v": UPSAMPLE_VERSION, "prompt": prompt, "images": shas}).encode()).hexdigest()
    r = c.execute("SELECT text, seconds FROM upsampled WHERE key=?", (key,)).fetchone()
    if r:
        c.execute("UPDATE upsampled SET uses=uses+1 WHERE key=?", (key,))
        return r["text"], {"key": key[:16], "reused": True, "seconds_saved": r["seconds"]}
    t = time.time()
    text = g.upsample_text(pipe(), prompt, images)
    secs = round(time.time() - t, 1)
    c.execute("INSERT OR REPLACE INTO upsampled(key, text, seconds, uses, created) VALUES(?,?,?,1,?)",
              (key, text, secs, db.now()))
    return text, {"key": key[:16], "reused": False, "seconds": secs}


class UserError(Exception):
    """An error whose message is already written for the user."""


def finish_jobs(c):
    """Mark jobs done when none of their images are waiting."""
    for j in c.execute("SELECT id FROM jobs WHERE status IN ('queued','running')").fetchall():
        left = c.execute("SELECT COUNT(*) FROM images WHERE job_id=? AND status IN ('queued','running')",
                         (j["id"],)).fetchone()[0]
        if left == 0:
            c.execute("UPDATE jobs SET status='done' WHERE id=?", (j["id"],))


def step(c):
    """Run one item. Returns False when there was nothing to do."""
    t = c.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY "
                  "CASE kind WHEN 'cutout' THEN 0 WHEN 'label' THEN 1 WHEN 'process' THEN 2 WHEN 'thumbfinish' THEN 3 "
                  "WHEN 'matte' THEN 4 ELSE 5 END, "
                  "id LIMIT 1").fetchone()
    if t:
        c.execute("UPDATE tasks SET status='running' WHERE id=?", (t["id"],))
        pid = task_product(c, t)
        if pid:
            pl.refresh(c, pid)
        try:
            if t["kind"] == "cutout":
                do_cutout(c, t["ref_id"])
            elif t["kind"] == "label":
                do_label(c, t["ref_id"])
            elif t["kind"] == "process":
                do_process(c, t["ref_id"])
            elif t["kind"] == "matte":
                do_matte(c, t["ref_id"])
            elif t["kind"] == "white":
                do_white(c, t["ref_id"], t["id"])
            elif t["kind"] == "thumbfinish":
                do_thumbfinish(c, t["ref_id"])
            c.execute("UPDATE tasks SET status='done', finished=? WHERE id=?", (db.now(), t["id"]))
        except Exception as e:  # noqa: BLE001 - report and continue
            traceback.print_exc()
            msg = plain_error(e)
            c.execute("UPDATE tasks SET status='error', error=?, finished=? WHERE id=?", (msg, db.now(), t["id"]))
            if t["kind"] == "cutout":
                c.execute("UPDATE coats SET cutout_status='error', cutout_error=? WHERE id=?", (msg, t["ref_id"]))
            if t["kind"] in ("label", "process", "thumbfinish"):
                # one failed product is marked and skipped; the queue goes on with the others
                c.execute("UPDATE products SET error=? WHERE id=?", (msg, t["ref_id"]))
        if pid:
            pl.refresh(c, pid)
        return True

    im = c.execute("SELECT images.* FROM images JOIN jobs ON jobs.id = images.job_id "
                   "WHERE images.status='queued' AND jobs.status IN ('queued','running') "
                   "ORDER BY images.job_id, images.id LIMIT 1").fetchone()
    if not im:
        finish_jobs(c)
        return False
    c.execute("UPDATE images SET status='running', started=?, error=NULL WHERE id=?", (db.now(), im["id"]))
    c.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'", (im["job_id"],))
    jp = c.execute("SELECT product_id FROM jobs WHERE id=?", (im["job_id"],)).fetchone()["product_id"]
    if jp:
        pl.refresh(c, jp)
    try:
        do_image(c, db.row(im))
        log(f"image {im['id']} (job {im['job_id']}, seed {im['seed']}) done")
    except Exception as e:  # noqa: BLE001 - one failed image must not stop the job
        traceback.print_exc()
        msg = str(e) if isinstance(e, UserError) else plain_error(e)
        c.execute("UPDATE images SET status='error', error=?, finished=? WHERE id=?", (msg, db.now(), im["id"]))
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
    finish_jobs(c)
    if jp:
        pl.refresh(c, jp)
    return True


def task_product(c, t):
    if t["kind"] in ("label", "process", "thumbfinish"):
        return t["ref_id"]
    if t["kind"] == "cutout":
        r = c.execute("SELECT product_id FROM coats WHERE id=?", (t["ref_id"],)).fetchone()
        return r and r["product_id"]
    return None


def unload_flux():
    """Free the GPU memory FLUX holds (it is loaded again when clothes need it)."""
    global _pipe, _nop
    if _pipe is None:
        return False
    import gc
    import torch
    _pipe = _nop = None
    gc.collect()
    torch.cuda.empty_cache()
    log("FLUX unloaded: no clothes waiting")
    return True


def main():
    db.init()
    with db.connect() as c:
        n1 = c.execute("UPDATE images SET status='queued', started=NULL WHERE status='running'").rowcount
        n2 = c.execute("UPDATE tasks SET status='queued' WHERE status='running'").rowcount
        c.execute("UPDATE jobs SET status='queued' WHERE status='running'")
    log(f"worker started; requeued {n1} image(s) and {n2} task(s) that were interrupted")
    idle_since = None
    last_scan = 0.0
    flux_idle = None
    while True:
        with db.connect() as c:
            c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES('worker_heartbeat', ?)", (str(db.now()),))
            cfg = pl.config()
            if time.time() - last_scan >= cfg["inbox"]["scan_every_seconds"]:
                last_scan = time.time()
                try:
                    inbox.scan(c, log)
                except Exception:  # noqa: BLE001 - the inbox must never stop the worker
                    traceback.print_exc()
            busy = step(c)
            if _pipe is not None and not pl.clothes_waiting(c):
                flux_idle = flux_idle or time.time()
                if time.time() - flux_idle >= cfg["flux"]["unload_after_idle_seconds"]:
                    unload_flux()
                    flux_idle = None
            else:
                flux_idle = None
        if busy:
            idle_since = None
        else:
            idle_since = idle_since or time.time()
            time.sleep(1.0)


if __name__ == "__main__":
    main()
