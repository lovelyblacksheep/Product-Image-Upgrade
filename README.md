# Coat pipeline

Dresses product mannequins in real coats for ecommerce photos. Coat accuracy comes before looks.
Code is written on this PC and runs on the GPU server (A100 80 GB) in `/root/coat-flux`.
All models are local in `models/` and pinned to a commit (see `models/downloaded.json`).
Scripts run offline (`HF_HUB_OFFLINE=1`).

## Server access

```bash
ssh -p 22 -i ~/.ssh/id_ed25519 root@216.243.220.47
cd /root/coat-flux
```

`./sync.sh push` sends code, prompts, `input/`, `prepared/` and `app/` to the server.
`./sync.sh pull` copies `output/` and `prepared/` back to this PC.
If the server's address changes, update `HOST` in `sync.sh`, `backup.sh`, `send_to_inbox.sh` and `fetch_ready.sh` (or set `COAT_HOST=root@<ip>`).

### Rebuild on a new server

About 15 minutes. Most of it is the model download.

```bash
./sync.sh push                                    # on this PC; also copy requirements.lock if it is missing
# on the server, in /root/coat-flux:
uv venv --python 3.12 --managed-python .venv312
uv pip install --python .venv312/bin/python -r requirements.lock --torch-backend=cu129
.venv312/bin/hf auth login                         # you do this yourself; a read token is enough
.venv312/bin/python download_models.py             # all 4 models, pinned commits (~53 GB)
# restore the web app data from the newest backup (run on this PC):
#   cd backups/app-<newest> && tar -cf - appdata | ssh ... 'cd /root/coat-flux && tar -xf -'
bash app/start.sh
```

Only flux-3-image-klein needs the login (it is gated). After the download, nothing uses the token,
so you can revoke it.

## Web app

The web app is FastAPI + SQLite + plain HTML/JS in `app/`. It makes no outside requests (no CDN or web fonts).
There are two processes, each in its own tmux session:

- `coat-web`: the web server, on **127.0.0.1:7860 only**.
- `coat-worker`: the single GPU worker. It keeps FLUX 3 + the prompt upsampler and BiRefNet loaded,
  and runs queued work one item at a time. Many people can add jobs; they run in order.

### Start and stop (on the server)

```bash
cd /root/coat-flux
app/start.sh      # starts coat-worker and coat-web (does nothing if they are already running)
app/stop.sh       # stops both
tmux attach -t coat-worker   # watch the worker (Ctrl-b d to leave it running)
tail -f logs/worker.log logs/web.log
```

The first job after a start waits about 1 to 2 minutes while the worker loads the models.
Jobs survive a page refresh and a restart: images that were running when the worker stopped are put back in the queue.
While the worker is running, the models hold about 45 GB of GPU memory, even when there is no work.
Stop it (`app/stop.sh`) when you are done to free the GPU.

### Open it from this PC

```bash
ssh -N -L 7860:127.0.0.1:7860 -p 22 -i ~/.ssh/id_ed25519 root@216.243.220.47
```

Leave that window open, then go to <http://127.0.0.1:7860> in your browser. No port is opened on the server.

### Pages

1. **New job**: upload the coat photo (and an optional back photo), check the automatic cutout and fix it with
   the erase and restore brushes, choose mannequins, fill in the coat details (they become the editable
   "coat facts" text), choose versions per pose (1 to 8) and size, then Generate.
   The page shows the number of images and an estimated time before you start.
2. **Results**: live progress, queue position and cancel. Shows the original coat next to the selected result,
   and zoom and pan move both together. Approve or reject each image (with reasons). "Make 4 more" adds new seeds;
   "Edit details and retry" reopens page 1 with the same settings. Approved images download as transparent PNG,
   white-background JPG, or a ZIP of both (with each image's settings).
3. **Library**: mannequins (upload, name, front/side/back, crop, archive, and "Make white plastic version",
   which waits for your approval before it is used) and past jobs (search by coat name, reopen, repeat with the same settings).

4. **Products**: one folder = one product; the folder name is the SKU. Two types, each with its own steps in
   `config/pipeline.json` (turn a step on or off there; it is read again when it changes). Each step saves its
   own output under `appdata/products/p<N>/` (`sort/`, `label/`, `cutout/`, `center/`, `thumbnail/`).
   Originals are never changed.
   - **Getting products in**: drop folders on the page and choose Clothes or General, or send them from this PC
     to the server's inbox: `./send_to_inbox.sh clothes <folders>` / `./send_to_inbox.sh general <folders>`
     (into `inbox/clothes/<SKU>/` and `inbox/general/<SKU>/`). An inbox folder starts when nothing in it has
     changed for 60 seconds; it is then moved, unchanged, to `inbox/_done/` (or `inbox/_held/` if it could not
     be used). Flagged: broken files, low resolution (short side under 800 px, or too small for the frame),
     a repeated SKU, and a missing front photo (clothes only). A finished SKU (approved or exported) is never
     overwritten: the new folder is held.
   - **Names**: a file named front, side, back or detail (e.g. `front.jpg`, `SKU_back_2.jpg`, `detail-1.png`)
     gets that view. Other clothes photos are labeled by the model as before; general products have no labeling.
   - **Background removal** (BiRefNet): soft edges, holes and thin parts are kept (the matte is never
     thresholded). Edge pixels get an estimated foreground colour (plain code) so the old background does not
     show; fully covered pixels keep their exact colours. Output: white JPEG and transparent PNG, centred on the
     type's canvas (clothes 1280×1664, general 1600×1600) with the same margins. Close-ups keep their background
     unless you click "Remove background" for one. Flagged: touching the photo edge, low contrast, nearly empty.
   - **Clothes**: after the photos are processed, 2 versions of the best front photo are made (M1, front_hip,
     large). Reject both and choose "Make 2 more", or use the real front photo as 01. The approved version is cut
     out onto the same white canvas and its coat colour is matched to the real front photo (plain Lab colour
     maths, coat area only, at most 8 / 6 / 6 in L / a / b; a bigger difference is only partly corrected and
     flagged). The product page shows the real photo, before and after.
   - **General**: background removal, centring, export. No mannequin, no labeling, no FLUX; the first photo is
     01_thumbnail. FLUX is loaded only when clothes need it, and unloaded after 5 idle minutes.
   - **Status**: waiting, processing, needs review, approved, exported, problem (filter chips on the page).
   - **Export** (automatic on approval): `ready/<SKU>/` with `01_thumbnail.jpg`, `02_...` (white JPEGs), `png/`
     (transparent cutouts), `originals/` (byte-for-byte copies) and `export.json`. A `ready/` folder that holds
     another product is never overwritten. Copy to this PC: `./fetch_ready.sh` (or `./fetch_ready.sh --watch`).
   - **Later** (listed, not built, no model downloaded): upscale, remove_reflection.

5. **Review clothes** (`/review/clothes`): one product at a time. Keys: 1–9 approve that version, R reject all,
   M make 2 more (or the first versions if there are none), F use the real front photo, ← → previous/next,
   O open the product page. `?id=<N>` opens a given product.

6. **Review general** (`/review/general`): a grid of first photos cut out on white, black or green (keys W, B,
   G). Click to select, A select all, C clear, Enter approve the selected ones (they are exported).

Times: about 26 s per image at standard size (about 896×1168) and 33 s at large size (about 1280×1664).
The prompt upsampler runs once per prompt + input images (one product and pose) and its text is reused for
every seed: identical pixels, about 15 s instead of 26 s per image at standard size (`output/upsample_equiv.json`).

### Where things are stored

`appdata/` on the server:

| Path | Contents |
|---|---|
| `app.db` | SQLite database: coats, mannequins, jobs, images, decisions |
| `uploads/` | the uploaded photos, never changed (file names are made by the app) |
| `coats/` | automatic and edited masks, and the clean coat on white used for generation |
| `mannequins/` | the mannequin library |
| `products/p<N>/` | one product's uploaded photos (never changed), BiRefNet masks, your brush masks, processed JPEGs |
| `export/<product>/` | older exports (before ready/) |
| `results/job<N>/` | `img<M>.png` with `img<M>.json`: seed, settings, prompt sent, rewritten prompt, inputs (sha256), timings; plus `_matte.png` for downloads |

Next to `appdata/` on the server: `config/pipeline.json` (types and steps), `inbox/` (folders waiting, and in
`_done/` / `_held/` the folders taken in, with the original files) and `ready/<SKU>/` (exports).

### Backup to this PC

Run this from this folder in Git Bash:

```bash
./backup.sh
```

It copies all uploads, results, the database, `inbox/` (with the originals sent), `ready/` and the config to
`backups/app-YYYYmmdd-HHMMSS/`.
The database is copied with SQLite's backup API, so you can run it while the app is running.
The server is temporary: back up before it is shut down.

## Tests

- `tests/test_products_unit.py`: sorting and photo processing (CPU).
- `tests/test_workflow_unit.py`: the product folder workflow on CPU with a temporary database: names, intake,
  repeated SKUs, the inbox's 60-second rule, cutout checks (soft edges, holes, thin parts, edge, contrast, empty),
  colour match, export to ready/, status.
- `tests/workflow_smoke.py`: on the running app, folders sent with `send_to_inbox.sh` (SMOKE-GEN, SMOKE-CLOTHES):
  review pages driven by their keys, export; `--cleanup` removes them. Screenshots in `output/workflow_smoke/`.
- `tests/products_ui_test.py`: the earlier browser test of the Products page (before types and statuses; it
  expects the old page and is kept for reference).
- `tests/upsample_equiv.py`: checks that reusing the upsampler text gives the same image.
- `tests/pose_test.py`: the M1 vs M3 pose-change test on `input/catalog_test/` (on-mannequin products only):
  10 products × 2 methods × 2 poses × 2 seeds, blind `output/review.html`, `output/m1_vs_m3.png`.
  Stop the app first (`app/stop.sh`): it loads its own copy of the models.

## Command-line pipeline

```bash
source .venv312/bin/activate
python generate.py --model flux3 --upsampler on --closeups off --input-dir prepared \
  --coat grey_coat --pose front_hip --seeds 1,2 --output-dir output/run   # add --size 1280x1664 for large
python prepare_coats.py          # clean coat photos into prepared/ (masks only, no repainting)
python restore_patch.py --photo input/coats/brown_parka/front.jpg --out-dir output/x/restored output/x/.../*.png
python make_review.py --run output/pilot   # blind review page output/review.html
```

`input/` is never changed by any script.
