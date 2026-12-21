"""The inbox: inbox/clothes/<SKU>/ and inbox/general/<SKU>/ on the server.

A folder starts once nothing in it has changed for settle_seconds (config, default 60): same files, same
sizes, same modification times. It is then taken in as one product and moved, byte for byte, to
inbox/_done/<type>/<SKU>__<time>/ (or inbox/_held/... when it could not be used, e.g. the SKU is already
finished). Folders starting with '.' or '_' are ignored (send_to_inbox.sh uploads into a hidden folder and
renames it when complete).

Runs inside the GPU worker's loop; `python -m app.inbox --once` scans once by hand.
"""
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import db, pipeline as pl  # noqa: E402


def signature(folder: Path):
    files = []
    for f in sorted(folder.rglob("*")):
        if any(part.startswith(".") for part in f.relative_to(folder).parts):
            continue
        if f.is_file():
            st = f.stat()
            files.append([f.relative_to(folder).as_posix(), st.st_size, st.st_mtime_ns])
    return json.dumps(files), files


def pending(c):
    """Folders in the inbox now, with the seconds until each starts."""
    settle = pl.config()["inbox"]["settle_seconds"]
    out = []
    for t in pl.TYPES:
        base = db.INBOX / t
        if not base.exists():
            continue
        for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            r = c.execute("SELECT changed FROM inbox_seen WHERE path=?", (str(d),)).fetchone()
            left = settle if not r else max(0, settle - (db.now() - r["changed"]))
            out.append({"type": t, "sku": d.name, "starts_in_seconds": round(left)})
    return out


def scan(c, log=print):
    """One pass: note changes; take in folders that have been still long enough. Returns products taken in."""
    settle = pl.config()["inbox"]["settle_seconds"]
    taken = []
    seen_now = set()
    for t in pl.TYPES:
        base = db.INBOX / t
        base.mkdir(parents=True, exist_ok=True)
        for d in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
            key = str(d)
            seen_now.add(key)
            sig, files = signature(d)
            r = c.execute("SELECT sig, changed FROM inbox_seen WHERE path=?", (key,)).fetchone()
            if not r or r["sig"] != sig:
                c.execute("INSERT OR REPLACE INTO inbox_seen(path, sig, changed) VALUES(?,?,?)", (key, sig, db.now()))
                continue
            if db.now() - r["changed"] < settle:
                continue
            if not files:
                continue        # an empty folder waits until something is in it
            taken.append(take(c, t, d, files, log))
            c.execute("DELETE FROM inbox_seen WHERE path=?", (key,))
    for r in c.execute("SELECT path FROM inbox_seen").fetchall():
        if r["path"] not in seen_now:
            c.execute("DELETE FROM inbox_seen WHERE path=?", (r["path"],))
    return taken


def take(c, t, d: Path, files, log=print):
    data = [(Path(rel).name, (d / rel).read_bytes()) for rel, _, _ in files]
    try:
        res = pl.ingest(c, t, d.name, data, f"inbox {time.strftime('%Y-%m-%d %H:%M')}")
    except ValueError as e:
        pl.add_event(c, t, d.name, "held", str(e))
        res = {"action": "held", "detail": str(e), "product_id": None}
    where = "_held" if res["action"] == "held" else "_done"
    dst = db.INBOX / where / t / f"{d.name}__{pl.now_str()}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(d), str(dst))           # moved, not changed: the originals keep their bytes
    log(f"inbox: {t}/{d.name} -> {res['action']} ({res['detail']}); folder moved to inbox/{dst.relative_to(db.INBOX).as_posix()}")
    return res


if __name__ == "__main__":
    db.init()
    with db.connect() as c:
        for x in scan(c):
            print(x)
        for p in pending(c):
            print("waiting:", p)
