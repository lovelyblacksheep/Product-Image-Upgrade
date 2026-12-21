"""SQLite storage for the web app. One file: appdata/app.db (WAL mode).

Everything the worker needs survives a restart: jobs, images and tasks are
rows; files live under appdata/ with names the app creates itself.
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "appdata"
DB_PATH = DATA / "app.db"
DIRS = {k: DATA / k for k in ("uploads", "coats", "mannequins", "results", "tmp", "products", "export")}
READY = ROOT / "ready"      # exports: ready/<SKU>/
INBOX = ROOT / "inbox"      # inbox/clothes/<SKU>/ and inbox/general/<SKU>/

SCHEMA = """
CREATE TABLE IF NOT EXISTS mannequins (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, view TEXT NOT NULL DEFAULT 'front',
  file TEXT NOT NULL, width INTEGER, height INTEGER,
  archived INTEGER NOT NULL DEFAULT 0, pending INTEGER NOT NULL DEFAULT 0,
  source TEXT, parent_id INTEGER, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS coats (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  original TEXT NOT NULL, back_original TEXT,
  width INTEGER, height INTEGER, back_width INTEGER, back_height INTEGER,
  auto_mask TEXT, back_auto_mask TEXT, mask TEXT, back_mask TEXT,
  prepared TEXT, back_prepared TEXT,
  cutout_status TEXT NOT NULL DEFAULT 'queued', cutout_error TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY, coat_id INTEGER NOT NULL REFERENCES coats(id),
  details TEXT NOT NULL, facts TEXT NOT NULL, size TEXT NOT NULL, versions INTEGER NOT NULL,
  mannequin_ids TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
  parent_id INTEGER, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS images (
  id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
  mannequin_id INTEGER NOT NULL, seed INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', file TEXT, meta TEXT, error TEXT,
  decision TEXT, reasons TEXT, matte TEXT,
  created REAL NOT NULL, started REAL, finished REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', error TEXT, result TEXT, created REAL NOT NULL, finished REAL);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'labeling', error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS product_photos (
  id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL REFERENCES products(id),
  file TEXT NOT NULL, orig_name TEXT NOT NULL, sha256 TEXT NOT NULL, width INTEGER, height INTEGER, dhash TEXT,
  status TEXT NOT NULL, reason TEXT, keep_user INTEGER,
  view TEXT, view_source TEXT, on_body INTEGER, label_raw TEXT, label_seconds REAL);
CREATE TABLE IF NOT EXISTS store_rows (
  key TEXT PRIMARY KEY, data TEXT NOT NULL, product_id INTEGER, imported REAL NOT NULL);
CREATE TABLE IF NOT EXISTS upsampled (
  key TEXT PRIMARY KEY, text TEXT NOT NULL, seconds REAL, uses INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inbox_seen (path TEXT PRIMARY KEY, sig TEXT NOT NULL, changed REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inbox_events (
  id INTEGER PRIMARY KEY, time REAL NOT NULL, type TEXT, sku TEXT, action TEXT, detail TEXT, product_id INTEGER);
CREATE INDEX IF NOT EXISTS photos_product ON product_photos(product_id);
CREATE INDEX IF NOT EXISTS images_job ON images(job_id);
CREATE INDEX IF NOT EXISTS images_status ON images(status);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status);
"""


def init():
    DATA.mkdir(exist_ok=True)
    for d in DIRS.values():
        d.mkdir(exist_ok=True)
    READY.mkdir(exist_ok=True)
    for t in ("clothes", "general"):
        (INBOX / t).mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript(SCHEMA)
        migrate(c)


# columns added after the first release; added in place so old databases keep working
ADDED = {
    "product_photos": ["ord INTEGER", "auto_mask TEXT", "mask TEXT", "processed TEXT", "proc_info TEXT",
                       "crop TEXT", "allow_upscale INTEGER NOT NULL DEFAULT 0", "png TEXT", "cut INTEGER"],
    "products": ["order_user INTEGER NOT NULL DEFAULT 0", "thumb_job_id INTEGER", "thumb_image_id INTEGER",
                 "exported REAL", "export_error TEXT", "type TEXT NOT NULL DEFAULT 'clothes'", "flags TEXT",
                 "ingest_flags TEXT", "approved REAL", "thumb_choice TEXT", "thumb_final TEXT", "thumb_png TEXT",
                 "thumb_before TEXT", "thumb_report TEXT", "source TEXT", "export_dir TEXT"],
    "jobs": ["method TEXT NOT NULL DEFAULT 'dress'", "product_id INTEGER"],
    "coats": ["product_id INTEGER", "side_original TEXT", "side_width INTEGER", "side_height INTEGER",
              "side_auto_mask TEXT", "side_mask TEXT", "side_prepared TEXT"],
}


def migrate(c):
    for table, cols in ADDED.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for col in cols:
            if col.split()[0] not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")


@contextmanager
def connect():
    c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
    finally:
        c.close()


def now():
    return time.time()


def row(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("details", "meta", "reasons", "mannequin_ids", "result", "proc_info", "crop"):
        if k in d and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d


def rel(p: Path) -> str:
    """Store paths relative to appdata/."""
    return Path(p).resolve().relative_to(DATA.resolve()).as_posix()


def abspath(r: str) -> Path:
    p = (DATA / r).resolve()
    if DATA.resolve() not in p.parents:
        raise ValueError("path outside appdata")
    return p
