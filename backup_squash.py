"""Nightly backup of the squash database.

Uses SQLite's own backup, so the copy is safe even if someone is using the app.
Copies go to /home/administrator/squash_backups (outside the app folder).
The newest 30 copies are kept; older ones are deleted.

Run by cron each night. To run by hand:
    ~/squash_app/venv/bin/python ~/squash_app/backup_squash.py
"""
import sqlite3
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DB_FILE = APP_DIR / "instance" / "squash.db"
BACKUP_DIR = Path.home() / "squash_backups"
KEEP = 30


def main():
    if not DB_FILE.exists():
        print(f"{datetime.now():%Y-%m-%d %H:%M}  ERROR: database not found at {DB_FILE}")
        return 1

    BACKUP_DIR.mkdir(exist_ok=True)
    target = BACKUP_DIR / f"squash_{datetime.now():%Y-%m-%d_%H%M}.db"

    src = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    # Check the copy is readable and healthy
    check = sqlite3.connect(target)
    result = check.execute("PRAGMA integrity_check").fetchone()[0]
    check.close()
    if result != "ok":
        print(f"{datetime.now():%Y-%m-%d %H:%M}  ERROR: backup {target.name} failed its check: {result}")
        return 1

    # Keep only the newest copies
    copies = sorted(BACKUP_DIR.glob("squash_*.db"))
    for old in copies[:-KEEP]:
        old.unlink()

    print(f"{datetime.now():%Y-%m-%d %H:%M}  OK: {target.name} ({target.stat().st_size} bytes), "
          f"{min(len(copies), KEEP)} copies kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
