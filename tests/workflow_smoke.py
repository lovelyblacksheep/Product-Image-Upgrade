"""Smoke test of the product folder workflow on the running app (server side). Not the full test.

The folders are sent from the PC with send_to_inbox.sh (SMOKE-GEN as general, SMOKE-CLOTHES as clothes).
    python tests/workflow_smoke.py --phase general     # waits for SMOKE-GEN, approves it in the grid page
    python tests/workflow_smoke.py --phase clothes     # waits for SMOKE-CLOTHES, approves version 1 by key
    python tests/workflow_smoke.py --cleanup           # deletes SMOKE-* products, exports and inbox copies
Screenshots and a log go to output/workflow_smoke/.
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db  # noqa: E402

BASE = "http://127.0.0.1:7860"
OUT = ROOT / "output" / "workflow_smoke"
LOG = ROOT / "logs" / "worker.log"
RES = {}


def check(ok, what, detail=""):
    print(("  ok: " if ok else "  FAIL: ") + what + (f" ({detail})" if detail else ""), flush=True)
    RES.setdefault("checks", []).append({"ok": bool(ok), "what": what, "detail": str(detail)})


def product(sku):
    r = requests.get(f"{BASE}/api/products", params={"q": sku}, timeout=30).json()["products"]
    r = [p for p in r if p["name"] == sku]
    return r[0] if r else None


def wait(sku, cond, timeout, what):
    t = time.time()
    while time.time() - t < timeout:
        p = product(sku)
        if p and cond(p):
            print(f"  {what} after {time.time() - t:.0f} s", flush=True)
            return p, time.time() - t
        time.sleep(3)
    raise SystemExit(f"timeout waiting for {sku}: {what}; last: {p and (p['status'], p['flags'])}")


def browser():
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    b = pw.chromium.launch()
    page = b.new_page(viewport={"width": 1500, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    return pw, b, page, errors


def log_pos():
    f = OUT / "logpos"
    return int(f.read_text()) if f.exists() else 0


def phase_general():
    OUT.mkdir(parents=True, exist_ok=True)
    print("general: SMOKE-GEN", flush=True)
    p, secs = wait("SMOKE-GEN", lambda p: p["status"] in ("needs_review", "problem"), 400, "in review")
    RES["general_seconds_to_review"] = round(secs)
    check(p["status"] == "needs_review", "general product reaches 'needs review'", p["status"])
    check(p["type"] == "general", "type general (from inbox/general/)")
    new_log = LOG.read_bytes()[log_pos():].decode(errors="ignore")
    check("loading FLUX" not in new_log, "FLUX was not loaded for the general product")
    views = sorted(x["view"] for x in p["photos"] if x["status"] == "kept")
    check(views == ["close-up", "item"], "no view labeling: item + detail (close-up from the name)", views)
    first = next(x for x in p["photos"] if x["id"] == p["best_front_id"])
    check(first["png"] and first["processed"], "first photo cut out: white JPEG + transparent PNG")
    pw, b, page, errors = browser()
    page.goto(f"{BASE}/review/general")
    page.wait_for_selector(".gc")
    names = page.eval_on_selector_all(".gc b", "els => els.map(e => e.textContent)")
    if names != ["SMOKE-GEN"]:          # never approve anything else
        raise SystemExit(f"the grid shows {names}, not only SMOKE-GEN; stopped before pressing any key")
    for k in ("w", "b", "g"):
        page.keyboard.press(k)
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / f"review_general_{k}.png"))
    page.keyboard.press("a")
    page.keyboard.press("Enter")
    page.wait_for_timeout(1500)
    p, _ = wait("SMOKE-GEN", lambda p: p["status"] in ("exported", "problem"), 60, "exported")
    check(p["status"] == "exported", "keys A + Enter approve and export", p["status"])
    d = db.READY / "SMOKE-GEN"
    files = sorted(x.name for x in d.iterdir()) if d.exists() else []
    check(files[:2] == ["01_thumbnail.jpg", "02_closeup.jpg"] and "png" in files and "originals" in files,
          "ready/SMOKE-GEN: 01 thumbnail (first photo), close-up, png/, originals/", files)
    page.goto(f"{BASE}/products?id={p['id']}")
    page.wait_for_timeout(1500)
    page.screenshot(path=str(OUT / "product_general.png"), full_page=True)
    page.goto(f"{BASE}/products")
    page.wait_for_timeout(1500)
    page.screenshot(path=str(OUT / "products_list.png"), full_page=True)
    check(not errors, "no page errors", errors[:3])
    b.close()
    pw.stop()
    (OUT / "logpos").write_text(str(LOG.stat().st_size))


def phase_clothes():
    print("clothes: SMOKE-CLOTHES", flush=True)
    p, secs = wait("SMOKE-CLOTHES", lambda p: p["status"] == "problem" or (
        p["status"] == "needs_review" and len(p["thumbs"]) == 2 and all(x["status"] == "done" for x in p["thumbs"])),
        900, "2 versions made, in review")
    RES["clothes_seconds_to_review"] = round(secs)
    check(p["status"] == "needs_review", "clothes product reaches 'needs review' with 2 versions", p["status"])
    front = [x for x in p["photos"] if x["view"] == "front"]
    check(front and front[0]["view_source"] == "name", "front.jpg labeled by its name (no labeling model)")
    new_log = LOG.read_bytes()[log_pos():].decode(errors="ignore")
    check("loading FLUX" in new_log, "FLUX loaded only now, for the clothes thumbnails")
    with db.connect() as c:
        j = c.execute("SELECT size, versions, method FROM jobs WHERE id=?", (p["thumb_job_id"],)).fetchone()
    check(tuple(j) == ("large", 2, "m1"), "M1, large, 2 versions (config)", tuple(j))
    pw, b, page, errors = browser()
    page.goto(f"{BASE}/review/clothes?id={p['id']}")
    page.wait_for_selector(".card img")
    page.wait_for_timeout(1500)
    title = page.inner_text("#title")
    if title != "SMOKE-CLOTHES":       # never press a key on another product
        raise SystemExit(f"the review page shows {title}, not SMOKE-CLOTHES; stopped before pressing any key")
    page.screenshot(path=str(OUT / "review_clothes.png"))
    t = time.time()
    page.keyboard.press("1")
    p, secs = wait("SMOKE-CLOTHES", lambda p: p["status"] in ("exported", "problem"), 300, "exported")
    RES["clothes_seconds_approve_to_exported"] = round(time.time() - t)
    check(p["status"] == "exported", "key 1 approves version 1; cut out, colour-matched, exported", p["status"])
    rep = p["thumb_report"].get("color", {})
    RES["color_match"] = rep
    check("difference_before" in rep, "colour match report", rep)
    page.wait_for_timeout(2500)
    page.screenshot(path=str(OUT / "review_clothes_after.png"), full_page=True)
    page.goto(f"{BASE}/products?id={p['id']}")
    page.wait_for_timeout(2500)
    page.screenshot(path=str(OUT / "product_clothes.png"), full_page=True)
    d = db.READY / "SMOKE-CLOTHES"
    files = sorted(x.name for x in d.iterdir()) if d.exists() else []
    check(files[:2] == ["01_thumbnail.jpg", "02_front.jpg"] and "png" in files, "ready/SMOKE-CLOTHES files", files)
    from PIL import Image
    with Image.open(d / "01_thumbnail.jpg") as a, Image.open(d / "02_front.jpg") as f2:
        check(a.size == f2.size == (1280, 1664), "thumbnail on the same canvas as the real photos", (a.size, f2.size))
    for n in ("thumb_before.jpg", "thumb_after.jpg"):
        shutil.copy(db.abspath(f"products/p{p['id']}/thumbnail/{n}"), OUT / f"clothes_{n}")
    check(not errors, "no page errors", errors[:3])
    b.close()
    pw.stop()


def cleanup():
    with db.connect() as c:
        for p in c.execute("SELECT * FROM products WHERE name LIKE 'SMOKE-%'").fetchall():
            pid = p["id"]
            jobs = [r["id"] for r in c.execute("SELECT id FROM jobs WHERE product_id=?", (pid,))]
            coats = [r["id"] for r in c.execute("SELECT id FROM coats WHERE product_id=?", (pid,))]
            for j in jobs:
                for r in c.execute("SELECT id, meta FROM images WHERE job_id=?", (j,)).fetchall():
                    k = (json.loads(r["meta"] or "{}").get("upsampler_text") or {}).get("key")
                    if k:
                        c.execute("DELETE FROM upsampled WHERE substr(key,1,16)=?", (k,))
                    c.execute("DELETE FROM tasks WHERE kind='matte' AND ref_id=?", (r["id"],))
                c.execute("DELETE FROM images WHERE job_id=?", (j,))
                c.execute("DELETE FROM jobs WHERE id=?", (j,))
                shutil.rmtree(db.DIRS["results"] / f"job{j}", ignore_errors=True)
            for cid in coats:
                for f in db.DIRS["coats"].glob(f"coat{cid}_*"):
                    f.unlink()
                c.execute("DELETE FROM tasks WHERE kind='cutout' AND ref_id=?", (cid,))
                c.execute("DELETE FROM coats WHERE id=?", (cid,))
            c.execute("DELETE FROM tasks WHERE kind IN ('label','process','thumbfinish') AND ref_id=?", (pid,))
            c.execute("DELETE FROM product_photos WHERE product_id=?", (pid,))
            c.execute("DELETE FROM products WHERE id=?", (pid,))
            shutil.rmtree(db.abspath(p["folder"]), ignore_errors=True)
            print("deleted product", p["name"])
        c.execute("DELETE FROM inbox_events WHERE sku LIKE 'SMOKE-%'")
        c.execute("DELETE FROM inbox_seen WHERE path LIKE '%SMOKE-%'")
    for d in list(db.READY.glob("SMOKE-*")) + list(db.INBOX.glob("_*/*/SMOKE-*")):
        shutil.rmtree(d, ignore_errors=True)
        print("deleted", d.relative_to(ROOT))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["general", "clothes"])
    ap.add_argument("--cleanup", action="store_true")
    a = ap.parse_args()
    if a.cleanup:
        cleanup()
    elif a.phase:
        OUT.mkdir(parents=True, exist_ok=True)
        {"general": phase_general, "clothes": phase_clothes}[a.phase]()
        f = OUT / f"result_{a.phase}.json"
        f.write_text(json.dumps(RES, indent=2))
        bad = [x for x in RES.get("checks", []) if not x["ok"]]
        print("ALL PASSED" if not bad else f"{len(bad)} FAILED")
