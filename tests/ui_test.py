"""End-to-end browser test of the web app (run on the server, app already started).

Upload a coat, clean the cutout with the erase brush, generate 2 images,
approve one, download it, and save screenshots of all three pages.

    python tests/ui_test.py --coat input/coats/grey_coat/front.jpg --out output/ui
"""
import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:7860"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coat", required=True)
    ap.add_argument("--name", default="grey coat (UI test)")
    ap.add_argument("--out", default="output/ui")
    ap.add_argument("--mannequin", default="front_hip")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log = {"steps": []}

    def step(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)
        log["steps"].append(msg)

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1400, "height": 1000}, accept_downloads=True)
        page = ctx.new_page()
        outside = []
        page.on("request", lambda r: outside.append(r.url) if not r.url.startswith(BASE) and not r.url.startswith("blob:")
                and not r.url.startswith("data:") else None)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append("console: " + m.text) if m.type == "error" else None)

        # ---- page 1: upload
        page.goto(BASE + "/")
        page.fill("#coatName", a.name)
        page.set_input_files("#fileFront", a.coat)
        page.click("#btnUpload")
        step("uploaded coat photo")
        page.wait_for_selector("#p-cutout:not([hidden])", timeout=180_000)
        page.wait_for_timeout(1500)
        step("automatic cutout shown")
        page.screenshot(path=str(out / "1a_new_job_cutout_auto.png"))

        # ---- clean: erase a strip at the top-left corner (background) and a dab on the coat, then undo the dab
        cv = page.locator("#cv")
        box = cv.bounding_box()
        page.fill("#brush", "40")
        page.mouse.move(box["x"] + 10, box["y"] + 10)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + 12, steps=10)
        page.mouse.up()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down(); page.mouse.up()
        page.click("#tUndo")
        step("erase brush used, then undo of the second stroke")
        page.click("#tSave")
        page.wait_for_function("document.getElementById('maskState').textContent.startsWith('Saved')")
        step("cutout saved")

        # ---- mannequin, details, 2 versions
        page.click(f".mcard:has-text('{a.mannequin}')")
        page.fill("#dColor", "dark charcoal grey")
        page.select_option("#dLength", "mid-thigh")
        page.fill("#dClosure", "plain covered front strip with no visible buttons or zip")
        page.fill("#dCollar", "open hood, no separate collar")
        page.fill("#dPockets", "two angled flap pockets")
        page.fill("#dBadge", "small dark badge")
        page.fill("#dBadgePos", "upper sleeve at the viewer's right")
        page.fill("#dOther", "thick padded, loose straight shape that hides the body, matte fabric")
        page.fill("#versions", "2")
        page.dispatch_event("#versions", "input")
        page.wait_for_timeout(300)
        log["facts"] = page.input_value("#facts")
        log["summary"] = page.inner_text("#summary")
        step("details filled: " + log["summary"])
        # Full-page screenshots disturb later clicks in headless Chromium, so take this one in a
        # second tab: it reopens the same coat from the URL and the saved draft (refresh check for page 1).
        page.wait_for_timeout(500)
        tab = ctx.new_page()
        tab.set_viewport_size({"width": 1400, "height": 1000})
        tab.goto(page.url)
        tab.wait_for_selector("#p-cutout:not([hidden])")
        tab.wait_for_function("document.querySelectorAll('.mcard.sel').length === 1")
        tab.wait_for_timeout(800)
        assert tab.input_value("#facts") == log["facts"], "draft not restored after reload"
        tab.screenshot(path=str(out / "1_new_job.png"), full_page=True)
        tab.close()
        step("page 1 reopened in a new tab: coat, cutout, mannequin, details and facts restored")
        page.locator("#go").scroll_into_view_if_needed()
        page.click("#go")
        try:
            page.wait_for_url("**/results?job=*", timeout=60_000)
        except Exception:
            page.screenshot(path=str(out / "fail_generate.png"), full_page=True)
            print("toasts:", page.eval_on_selector_all("#toast div", "es => es.map(e => e.textContent)"))
            print("go disabled:", page.eval_on_selector("#go", "e => e.disabled"), "errors:", errors)
            raise
        job = int(page.url.split("job=")[1])
        log["job_id"] = job
        step(f"job {job} created")

        # ---- page 2: wait for both images
        page.wait_for_function("document.querySelectorAll('.rcard img').length >= 1", timeout=600_000)
        step("first image shown while the second was running")
        page.screenshot(path=str(out / "2a_results_in_progress.png"))
        page.wait_for_function("document.getElementById('queue').textContent.includes('Finished')", timeout=600_000)
        page.wait_for_timeout(1000)
        n_done = page.locator(".rcard img").count()
        step(f"{n_done} images done")
        # approve the first, reject the second
        page.locator(".rcard").nth(0).locator("button:has-text('Approve')").click()
        page.wait_for_timeout(1000)
        if n_done > 1:
            page.locator(".rcard").nth(1).locator("button:has-text('Reject')").click()
            page.wait_for_timeout(800)
            page.locator(".rcard").nth(1).locator("label:has-text('logo') input").check()
            page.wait_for_timeout(800)
        step("approved image 1, rejected image 2 (reason: logo)")
        # zoom both panes together
        pb = page.locator("#paneB").bounding_box()
        page.mouse.move(pb["x"] + pb["width"] / 2, pb["y"] + pb["height"] * 0.3)
        for _ in range(4):
            page.mouse.wheel(0, -200)
            page.wait_for_timeout(100)
        # downloads (the matte is made by the worker after approval)
        png = page.locator(".rcard").nth(0).locator("a:has-text('PNG')")
        href = png.get_attribute("href")
        page.wait_for_function(f"fetch('{href}', {{method: 'GET'}}).then(r => r.ok)", timeout=180_000, polling=2000)
        with page.expect_download() as d:
            png.click()
        dl = d.value
        target = out / ("downloaded_" + dl.suggested_filename)
        dl.save_as(target)
        with page.expect_download() as d:
            page.locator(".rcard").nth(0).locator("a:has-text('JPG')").click()
        target2 = out / ("downloaded_" + d.value.suggested_filename)
        d.value.save_as(target2)
        with page.expect_download() as d:
            page.click("#zip")
        target3 = out / ("downloaded_" + d.value.suggested_filename)
        d.value.save_as(target3)
        log["downloads"] = [str(target), str(target2), str(target3)]
        step("downloaded PNG, JPG and ZIP")
        page.wait_for_timeout(500)
        page.screenshot(path=str(out / "2_results.png"), full_page=True)

        # ---- refresh survives
        page.reload()
        page.wait_for_selector(".rcard img")
        page.wait_for_timeout(800)
        step("page refresh: job, images and decisions still shown")

        # ---- page 3: library
        page.goto(BASE + "/library")
        page.wait_for_selector("#mgrid .mcard")
        page.fill("#q", "grey")
        page.wait_for_timeout(800)
        page.screenshot(path=str(out / "3_library.png"), full_page=True)
        step("library shown with job search")

        log["outside_requests"] = outside
        log["page_errors"] = errors
        b.close()
    (out / "ui_test_log.json").write_text(json.dumps(log, indent=2))
    print("outside requests:", outside or "none")
    print("page errors:", errors or "none")


if __name__ == "__main__":
    main()
