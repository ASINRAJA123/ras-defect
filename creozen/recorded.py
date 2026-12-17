"""Recorded days that come with the program (recorded_days/): shown in the Daily log next to the live data."""
import json
import shutil
import sqlite3
import time
from pathlib import Path

from . import db

FOLDER = Path(__file__).resolve().parent.parent / "recorded_days"
KEY = "recorded_days"                                            # its own key: units that are already installed get the days too


def epoch(text):
    """Wall clock text -> seconds, in the time zone of this unit."""
    return None if text is None else time.mktime(time.strptime(text[:19], "%Y-%m-%d %H:%M:%S")) + float("0" + text[19:])


def insert(c, table, r):
    r = {k: epoch(v) if k in ("started", "ended", "matched", "ts") else v for k, v in r.items()}
    return c.execute(f"INSERT INTO {table}({', '.join(r)}) VALUES({', '.join('?' * len(r))})", list(r.values())).lastrowid


def add(c):
    """Adds the recorded days once. A failure never stops the unit; the next start tries again."""
    try:
        if not (FOLDER / "days.json").exists() or db.get(c, KEY):
            return
        days = json.loads((FOLDER / "days.json").read_text(encoding="utf-8"))
        if (FOLDER / "images").exists():                         # pictures first: after a power cut here the next start does it again
            shutil.copytree(FOLDER / "images", db.IMAGES, dirs_exist_ok=True)
        c.execute("BEGIN IMMEDIATE")
        patterns, jobs = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM patterns")}, {}
        for j in days["jobs"]:
            old = j.pop("id")
            jobs[old] = insert(c, "jobs", {**j, "pattern_id": patterns.get(j["pattern"])})
        for d in days["defects"]:
            insert(c, "defects", {**d, "job_id": jobs[d["job_id"]]})
        for table in ("periods", "events"):
            for r in days[table]:
                insert(c, table, r)
        db.put(c, KEY, time.time())
        c.execute("COMMIT")
    except Exception as e:
        try:
            if c.in_transaction:
                c.execute("ROLLBACK")
            db.event(c, "error", f"The recorded days could not be added: {e}")
        except sqlite3.Error:
            db.say(f"The recorded days could not be added: {e}")
