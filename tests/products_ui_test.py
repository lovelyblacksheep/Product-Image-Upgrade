"""End-to-end browser test of the Products flow (run on the server; the app must be running).

    python tests/products_ui_test.py --folder input/coats --out output/ui_products

1. Bulk: upload a parent folder with product folders inside; a bad task for a missing product is put in
   the queue first (it must fail without stopping the rest); the worker is stopped and started again
   while the queue runs (it must carry on).
2. One product (red_coat): one-click label change and back, reorder, brush fix of the front cutout,
   crop of a close-up.
3. Thumbnail: 4 M1 versions on one mannequin, approve one. One M3 version through the API.
4. Export one product (folder + zip) and check that products.csv / store import are gone. Screenshots of every page.
"""
import argparse
import json
import sqlite3
import subprocess
import time
import urllib.request
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:7860"
ROOT = Path(__file__).resolve().parents[1]


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read())


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def bulk(page, a, step):
    page.set_input_files("#pick", str(ROOT / a.folder))
    page.wait_for_timeout(500)
    step("picked folder: " + page.inner_text("#pickInfo"))
    page.click("#upload")
    page.wait_for_function("document.querySelector('#upState').textContent.startsWith('Added')", timeout=120_000)
    step(page.inner_text("#upState"))
    time.sleep(8)
    subprocess.run(["tmux", "kill-session", "-t", "coat-worker"], check=False)
    step("worker stopped while the queue was running")
    time.sleep(3)
    subprocess.run(["bash", str(ROOT / "app" / "start.sh")], check=True, capture_output=True)
    step("worker started again")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default="input/coats")
    ap.add_argument("--out", default="output/ui_products")
    ap.add_argument("--product", default="red_coat")
    ap.add_argument("--mannequin", default="front_hip")
    ap.add_argument("--skip-upload", action="store_true", help="products already uploaded: start at step 2")
    a = ap.parse_args()
    out = ROOT / a.out
    out.mkdir(parents=True, exist_ok=True)
    log = {"steps": [], "checks": {}}

    def step(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)
        log["steps"].append(msg)

    def check(name, cond, detail=""):
        log["checks"][name] = {"ok": bool(cond), "detail": detail}
        print(("  PASS " if cond else "  FAIL ") + name + (f" ({detail})" if detail else ""), flush=True)

    # a task for a product that does not exist: must fail alone
    with sqlite3.connect(ROOT / "appdata" / "app.db") as db:
        bad = db.execute("INSERT INTO tasks(kind, ref_id, created) VALUES('process', 999999, ?)", (time.time(),)).lastrowid

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1500, "height": 1100}, accept_downloads=True)
        page = ctx.new_page()
        outside, errors = [], []
        page.on("request", lambda r: outside.append(r.url) if not r.url.startswith((BASE, "blob:", "data:")) else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append("console: " + m.text) if m.type == "error" else None)

        # ---- 1. bulk folder upload
        page.goto(BASE + "/products")
        if a.skip_upload:
            step("upload skipped (products already there)")
        else:
            bulk(page, a, step)
        t0 = time.time()
        while True:
            ps = get("/api/products")["products"]
            if all(x["status"] in ("ready", "error") for x in ps) or time.time() - t0 > 900:
                break
            time.sleep(5)
        step(f"queue finished in {time.time() - t0:.0f}s after the restart: " +
             ", ".join(f"{x['name']}={x['status']}" for x in ps))
        check("all products processed after a worker restart", all(x["status"] == "ready" for x in ps))
        with sqlite3.connect(ROOT / "appdata" / "app.db") as db:
            st, err = db.execute("SELECT status, error FROM tasks WHERE id=?", (bad,)).fetchone()
        check("a failed task does not stop the others", st == "error", f"bad task: {st}: {err}")
        page.goto(BASE + "/products")
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "1_products_list.png"), full_page=True)

        # ---- 2. one product
        prod = next(x for x in ps if x["name"] == a.product)
        pid = prod["id"]
        page.goto(f"{BASE}/products?id={pid}")
        page.wait_for_selector("#photos .pcard")
        page.wait_for_timeout(2000)
        page.screenshot(path=str(out / "2_product_page.png"), full_page=True)
        labels = {x["orig_name"]: x["view"] for x in get(f"/api/products/{pid}")["photos"] if x["status"] == "kept"}
        step("labels: " + json.dumps(labels))
        target = next(n for n, v in labels.items() if v == "close-up")
        card = page.locator(".pcard", has_text=target)
        card.locator(".lbl button", has_text="other").click()
        page.wait_for_timeout(800)
        v1 = {x["orig_name"]: x for x in get(f"/api/products/{pid}")["photos"]}[target]
        page.locator(".pcard", has_text=target).locator(".lbl button", has_text="close-up").click()
        page.wait_for_timeout(800)
        v2 = {x["orig_name"]: x for x in get(f"/api/products/{pid}")["photos"]}[target]
        check("one-click label change", v1["view"] == "other" and v1["view_source"] == "user" and v2["view"] == "close-up",
              f"{target}: other, then close-up")
        before = [x["orig_name"] for x in get(f"/api/products/{pid}")["photos"] if x["status"] == "kept"]
        page.locator(".pcard", has_text=target).locator("button[title=later]").click()
        page.wait_for_timeout(800)
        after = [x["orig_name"] for x in get(f"/api/products/{pid}")["photos"] if x["status"] == "kept"]
        check("reorder", before != after, f"{before} -> {after}")

        # brush fix on the front photo: erase a strip at the left edge of the coat
        front = next(x for x in get(f"/api/products/{pid}")["photos"] if x["id"] == prod["best_front_id"])
        old_info = front["proc_info"]
        page.locator(".pcard.main").locator("button", has_text="Fix cutout").click()
        page.wait_for_selector("#brush.show")
        page.wait_for_timeout(800)
        box = page.locator("#cv").bounding_box()
        page.fill("#bSize", "60")
        x = box["x"] + box["width"] * 0.12
        page.mouse.move(x, box["y"] + box["height"] * 0.2)
        page.mouse.down()
        page.mouse.move(x, box["y"] + box["height"] * 0.9, steps=20)
        page.mouse.up()
        page.screenshot(path=str(out / "3_brush_fix.png"))
        page.click("#bSave")
        page.wait_for_function("!document.querySelector('#brush').classList.contains('show')")
        page.wait_for_timeout(1000)
        front2 = next(x for x in get(f"/api/products/{pid}")["photos"] if x["id"] == front["id"])
        check("brush fix saved and re-rendered", front2["has_mask"] and front2["proc_info"]["mask"] == "yours"
              and front2["proc_info"]["coat_box"] != old_info["coat_box"],
              f"coat box {old_info['coat_box']} -> {front2['proc_info']['coat_box']}")

        # crop a close-up: drag a box over the middle
        page.locator(".pcard", has_text=target).locator("button", has_text="Crop").click()
        page.wait_for_selector("#cropM.show")
        page.wait_for_timeout(800)
        ib = page.locator("#cropImg").bounding_box()
        page.mouse.move(ib["x"] + ib["width"] * 0.2, ib["y"] + ib["height"] * 0.2)
        page.mouse.down()
        page.mouse.move(ib["x"] + ib["width"] * 0.7, ib["y"] + ib["height"] * 0.8, steps=10)
        page.mouse.up()
        page.click("#cropOk")
        page.wait_for_timeout(1200)
        cu = {x["orig_name"]: x for x in get(f"/api/products/{pid}")["photos"]}[target]
        check("close-up crop saved", cu["proc_info"]["crop"][0] > 0 and not cu["proc_info"]["upscaled"],
              json.dumps(cu["proc_info"]))

        # ---- 3. thumbnail: 4 M1 versions, approve one
        man = next(m for m in get("/api/mannequins")["mannequins"] if m["name"] == a.mannequin)
        page.select_option("#tMan", str(man["id"]))
        page.select_option("#tMethod", "m1")
        page.click("#tMake")
        step("4 thumbnail versions queued (M1)")
        t0 = time.time()
        while True:
            pr = get(f"/api/products/{pid}")
            if pr["thumbs"] and all(t["status"] in ("done", "error") for t in pr["thumbs"]) or time.time() - t0 > 900:
                break
            time.sleep(5)
        step(f"thumbnails finished in {time.time() - t0:.0f}s: " + ", ".join(t["status"] for t in pr["thumbs"]))
        check("4 thumbnail versions made", sum(t["status"] == "done" for t in pr["thumbs"]) == 4)
        metas = [get(f"/api/images/{t['id']}/meta") for t in pr["thumbs"]]
        reused = [m.get("upsampler_text", {}).get("reused") for m in metas]
        check("upsampler ran once, text reused for the other 3 seeds", reused.count(False) <= 1 and reused.count(True) >= 3,
              f"reused flags: {reused}")
        page.goto(f"{BASE}/products?id={pid}")
        page.wait_for_selector(".tcard img")
        page.wait_for_timeout(2500)
        page.locator(".tcard", has_text="Version 2").locator("button", has_text="Approve").click()
        page.wait_for_timeout(1000)
        check("version approved as 01", get(f"/api/products/{pid}")["thumb_image_id"] == pr["thumbs"][1]["id"])
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "4_product_thumbnails.png"), full_page=True)

        # one M3 version through the API on another on-mannequin product
        other = next(x for x in ps if x["name"] == "black_puffer")
        jid = post(f"/api/products/{other['id']}/thumbnails", {"mannequin_id": man["id"], "method": "m3", "versions": 1})["job_id"]
        t0 = time.time()
        while time.time() - t0 < 600:
            j = get(f"/api/jobs/{jid}")
            if j["counts"]["queued"] + j["counts"]["running"] == 0:
                break
            time.sleep(5)
        m3 = get(f"/api/images/{j['images'][0]['id']}/meta")
        check("M3 version made from the original store photo", j["counts"]["done"] == 1 and
              m3["inputs"][0]["role"] == "store_photo_original" and m3["method"] == "m3",
              f"output {m3.get('output_size')}")

        # ---- 4. export
        page.goto(f"{BASE}/products?id={pid}")
        page.wait_for_selector("#plan tr")
        page.click("#doExport")
        page.wait_for_timeout(2500)
        exp = ROOT / "appdata" / "export" / a.product
        files = sorted(f.name for f in exp.iterdir() if f.is_file())
        check("export folder written", files and files[0] == "01_thumbnail.jpg" and "02_front.jpg" in files, ", ".join(files))
        origs = sorted((exp / "originals").iterdir())
        same = all((exp / "originals" / f.name).read_bytes() == next(
            (ROOT / a.folder / a.product).glob(f.name)).read_bytes() for f in origs)
        check("originals copied unchanged", same and origs, f"{len(origs)} originals, byte-identical")
        with page.expect_download() as d:
            page.click("#zipOne")
        zp = out / "red_coat_export.zip"
        d.value.save_as(zp)
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
        check("zip download", any(n.endswith("01_thumbnail.jpg") for n in names), f"{len(names)} files")
        page.screenshot(path=str(out / "5_export.png"), full_page=True)
        page.goto(BASE + "/products")
        page.wait_for_selector("#plist tr td b")
        check("no products.csv or store import on the page",
              page.locator("text=products.csv").count() == 0 and page.locator("text=Store export").count() == 0)
        check("product ID = folder name", page.locator("#plist tr td b", has_text="red_coat").count() == 1)

        check("no outside requests", not outside, ", ".join(outside[:3]))
        check("no page errors", not errors, " | ".join(errors[:3]))
        b.close()
    (out / "products_ui_log.json").write_text(json.dumps(log, indent=2))
    fails = [k for k, v in log["checks"].items() if not v["ok"]]
    print("RESULT:", "ALL PASSED" if not fails else "FAILED: " + ", ".join(fails))


if __name__ == "__main__":
    main()
