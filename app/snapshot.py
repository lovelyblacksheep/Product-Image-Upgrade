"""Make a consistent copy of the app database (safe while the app runs).

    python app/snapshot.py appdata/backup.db
"""
import sqlite3
import sys
from pathlib import Path

src = Path(__file__).resolve().parents[1] / "appdata" / "app.db"
dst = Path(sys.argv[1])
dst.unlink(missing_ok=True)
with sqlite3.connect(src) as a, sqlite3.connect(dst) as b:
    a.backup(b)
print(f"database copied to {dst}")
