"""Time one product folder from upload to finished export (measurement only; the pipeline is not changed).

Runs ON THE SERVER with the GPU worker stopped: this script *is* the worker for the test. It calls the
worker's own step() in a loop (same code, same order of tasks) and only wraps the model calls with timers.
Upload, approve and export go through the running web server over HTTP (127.0.0.1:7860), like the UI.

Runs (one process, so run 1 is a true cold start and runs 2-3 are warm):
  1 cold  standard   2 warm  standard   3 warm  large (1280x1664)
Before each run the test product and everything made for it (labels, masks, coat cutout, job, images,
upsampler text, export) is deleted, and the folder is uploaded again as a new product.

Test-only settings, not pipeline changes:
- the product page always makes 'large' thumbnails; for the standard runs the new job's size is set to
  'standard' in the database right after it is created (before any image is made);
- version 1 is approved automatically: as 01_thumbnail (product page) and on the Results page, which is
  what queues the cutout (matte) of an approved image.
"""
import time
_T_START = time.perf_counter()
import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db, worker as w  # noqa: E402
IMPORT_SECONDS = round(time.perf_counter() - _T_START, 2)   # python + torch + diffusers imports (cold start)

BASE = "http://127.0.0.1:7860"
NAME = "red_coat_timing"
SRC = ROOT / "input" / "coats" / "red_coat"         # read only
OUT = ROOT / "output" / "timing"

T = {}            # current run's timers: name -> list of seconds
CUR = {"task": None}


def add(k, v):
    T.setdefault(k, []).append(round(v, 3))


def timed(mod, attr, key_fn):
    f = getattr(mod, attr)

    def wrapper(*a, **kw):
        t = time.perf_counter()
        r = f(*a, **kw)
        add(key_fn(), time.perf_counter() - t)
        return r
    setattr(mod, attr, wrapper)


def sync():
    import torch
    if torch.cuda.is_available():
        torch.cuda.synchronize()


timed(w.g, "load_pipeline", lambda: "load_flux_and_upsampler")
timed(w.g, "without_upsampler", lambda: "load_no_upsampler_view")
timed(w.cutout, "load_birefnet", lambda: "load_birefnet")
timed(w.profiles, "label_photo", lambda: "label_photo")
timed(w.cutout, "alpha_matte", lambda: f"birefnet[{CUR['task']}]")
timed(w.g, "upsample_text", lambda: "upsampler")
timed(w.g, "run_one", lambda: "flux_image")


def pending(c):
    t = c.execute("SELECT kind FROM tasks WHERE status='queued' ORDER BY "
                  "CASE kind WHEN 'cutout' THEN 0 WHEN 'label' THEN 1 WHEN 'process' THEN 2 WHEN 'matte' THEN 3 "
                  "ELSE 4 END, id LIMIT 1").fetchone()
    if t:
        return t["kind"]
    im = c.execute("SELECT 1 FROM images JOIN jobs ON jobs.id=images.job_id WHERE images.status='queued' "
                   "AND jobs.status IN ('queued','running') LIMIT 1").fetchone()
    return "image" if im else None


def drain(label):
    """Run worker steps until nothing is queued; time every step by kind."""
    while True:
        with db.connect() as c:
            kind = pending(c)
            if not kind:
                return
            CUR["task"] = kind
            t = time.perf_counter()
            w.step(c)
            sync()
            add(f"step[{kind}]", time.perf_counter() - t)


def delete_product():
    """Remove the test product and everything made for it (DB rows and files)."""
    with db.connect() as c:
        for p in c.execute("SELECT * FROM products WHERE name=?", (NAME,)).fetchall():
            pid = p["id"]
            jobs = [r["id"] for r in c.execute("SELECT id FROM jobs WHERE product_id=?", (pid,))]
            coats = [r["id"] for r in c.execute("SELECT id FROM coats WHERE product_id=?", (pid,))]
            imgs = [r["id"] for j in jobs for r in c.execute("SELECT id FROM images WHERE job_id=?", (j,))]
            for j in jobs:
                for r in c.execute("SELECT meta FROM images WHERE job_id=?", (j,)):
                    m = json.loads(r["meta"] or "{}")
                    k = (m.get("upsampler_text") or {}).get("key")
                    if k:
                        c.execute("DELETE FROM upsampled WHERE substr(key,1,16)=?", (k,))
                shutil.rmtree(db.DIRS["results"] / f"job{j}", ignore_errors=True)
            c.executemany("DELETE FROM tasks WHERE kind='matte' AND ref_id=?", [(i,) for i in imgs])
            c.executemany("DELETE FROM images WHERE id=?", [(i,) for i in imgs])
            c.executemany("DELETE FROM jobs WHERE id=?", [(j,) for j in jobs])
            for cid in coats:
                for f in db.DIRS["coats"].glob(f"coat{cid}_*"):
                    f.unlink()
                c.execute("DELETE FROM tasks WHERE kind='cutout' AND ref_id=?", (cid,))
                c.execute("DELETE FROM coats WHERE id=?", (cid,))
            c.execute("DELETE FROM tasks WHERE kind IN ('label','process') AND ref_id=?", (pid,))
            c.execute("DELETE FROM product_photos WHERE product_id=?", (pid,))
            c.execute("DELETE FROM products WHERE id=?", (pid,))
            shutil.rmtree(db.abspath(p["folder"]), ignore_errors=True)
    shutil.rmtree(db.DIRS["export"] / NAME, ignore_errors=True)
    shutil.rmtree(db.DIRS["export"] / (NAME + ".part"), ignore_errors=True)


def clear_upsampler_text(job_id):
    """Delete the stored upsampler text this job would reuse (same prompt + same input images)."""
    with db.connect() as c:
        job = db.row(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        coat = db.row(c.execute("SELECT * FROM coats WHERE id=?", (job["coat_id"],)).fetchone())
        man = db.row(c.execute("SELECT * FROM mannequins WHERE id=?", (job["mannequin_ids"][0],)).fetchone())
        _, mi = w.g.load_image(db.abspath(man["file"]))
        _, ci = w.g.load_image(db.abspath(coat["prepared"]))
        prompt = w.g.build_prompt(w.PROMPT_DRESS.read_text(encoding="utf-8"), job["facts"])
        key = hashlib.sha256(json.dumps({"v": w.UPSAMPLE_VERSION, "prompt": prompt,
                                         "images": [mi["sha256"], ci["sha256"]]}).encode()).hexdigest()
        n = c.execute("DELETE FROM upsampled WHERE key=?", (key,)).rowcount
    return n


def run(n, size, mannequin):
    T.clear()
    delete_product()
    files = sorted(p for p in SRC.iterdir() if p.is_file())
    t0 = time.perf_counter()

    # 1. upload + sorting (server) -> label task queued
    t = time.perf_counter()
    r = requests.post(f"{BASE}/api/products",
                      files=[("files", (f.name, f.read_bytes(), "application/octet-stream")) for f in files],
                      data=[("paths", f"{NAME}/{f.name}") for f in files], timeout=300)
    r.raise_for_status()
    add("upload_and_sorting", time.perf_counter() - t)
    pid = r.json()["products"][0]["product_id"]

    # 2. labels + background removal + rendering of the real photos
    drain("label/process")
    p = requests.get(f"{BASE}/api/products/{pid}", timeout=60).json()
    assert p["status"] == "ready", p["status"]

    # 3. thumbnail job: M1, front_hip, 4 versions, no facts
    t = time.perf_counter()
    jid = requests.post(f"{BASE}/api/products/{pid}/thumbnails",
                        json={"mannequin_id": mannequin, "method": "m1", "versions": 4, "facts": ""},
                        timeout=60).json()["job_id"]
    add("create_thumbnail_job", time.perf_counter() - t)
    with db.connect() as c:
        c.execute("UPDATE jobs SET size=? WHERE id=?", (size, jid))     # test setting (see top)
    # the coat cutout task runs first (task priority), then the upsampler text is cleared, then images
    with db.connect() as c:
        CUR["task"] = "cutout"
        t = time.perf_counter()
        w.step(c)
        sync()
        add("step[cutout]", time.perf_counter() - t)
    cleared = clear_upsampler_text(jid)
    drain("images")

    with db.connect() as c:
        ims = [db.row(x) for x in c.execute("SELECT * FROM images WHERE job_id=? ORDER BY seed", (jid,))]
    assert all(i["status"] == "done" for i in ims), [i["status"] for i in ims]
    metas = [i["meta"] for i in ims]

    # 4. approve version 1 (automatic, for timing only) + its cutout (matte)
    v1 = ims[0]["id"]
    t = time.perf_counter()
    requests.post(f"{BASE}/api/products/{pid}/thumbnail", json={"image_id": v1}, timeout=60).raise_for_status()
    requests.post(f"{BASE}/api/images/{v1}/decision", json={"decision": "approved"}, timeout=60).raise_for_status()
    add("approve", time.perf_counter() - t)
    drain("matte")

    # 5. export + ZIP
    t = time.perf_counter()
    e = requests.post(f"{BASE}/api/products/{pid}/export", timeout=300)
    e.raise_for_status()
    add("export", time.perf_counter() - t)
    t = time.perf_counter()
    z = requests.get(f"{BASE}/api/products/{pid}/export.zip", timeout=300)
    z.raise_for_status()
    add("zip", time.perf_counter() - t)
    total = time.perf_counter() - t0

    with db.connect() as c:
        ph = [dict(x) for x in c.execute("SELECT orig_name, status, view, label_seconds FROM product_photos "
                                          "WHERE product_id=? ORDER BY id", (pid,))]
    res = {"run": n, "size": size, "output_size": metas[0]["output_size"], "product_id": pid,
           "photos": ph, "python_imports_seconds": IMPORT_SECONDS if n == 1 else 0, "upsampler_rows_cleared": cleared, "timers": dict(T),
           "images": [{"seed": m["seed"], "generate_seconds": m["generate_seconds"],
                       "without_upsampler": m["upsampler_text"]["generate_seconds_without_upsampler"],
                       "upsampler": m["upsampler_text"]} for m in metas],
           "export_files": [f["file"] for f in e.json()["files"]], "zip_bytes": len(z.content),
           "total_seconds": round(total, 2)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"run{n}.json").write_text(json.dumps(res, indent=2))
    print(f"run {n} ({size}): total {total:.1f}s", flush=True)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mannequin", type=int, default=1)       # front_hip
    a = ap.parse_args()
    run(1, "standard", a.mannequin)
    run(2, "standard", a.mannequin)
    run(3, "large", a.mannequin)
    delete_product()
    print("test product deleted", flush=True)


if __name__ == "__main__":
    main()
