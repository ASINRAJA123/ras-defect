"""Puts the results of checked recordings into recorded_days/, so they come with every new unit (creozen/recorded.py reads them).
python tools/export_days.py <source data folder>"""
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "recorded_days"


def text(t):
    """Wall clock text: 18:03 stays 18:03 on a unit with another time zone."""
    return None if t is None else datetime.fromtimestamp(round(t, 3)).isoformat(" ", "milliseconds")


src = Path(sys.argv[1]).resolve()
file = src / "creozen.db"
# without a -wal file nobody has it open: "immutable" then leaves no extra files behind
c = sqlite3.connect(file.as_uri() + ("?mode=ro" if (src / "creozen.db-wal").exists() else "?mode=ro&immutable=1"), uri=True, isolation_level=None)
c.row_factory = sqlite3.Row
c.execute("BEGIN")                                             # one moment for all tables, also while a check is running
days = {
    "jobs": [dict(r) for r in c.execute("SELECT id, pattern, kind, started, ended, rows, not_checked, matched, how FROM jobs ORDER BY id")],
    "periods": [dict(r) for r in c.execute("SELECT state, started, ended FROM periods ORDER BY id")],
    "defects": [dict(r) for r in c.execute("SELECT job_id, pattern, kind, alarm, ts, row, row_end, place, strength, folder, review FROM defects ORDER BY id")],
    "events": [dict(r) for r in c.execute("SELECT ts, level, text FROM events ORDER BY id")]}
if any(j["ended"] is None for j in days["jobs"]):
    print("WARNING: a check is still running, export again when it has ended")
shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir()
for d in days["defects"]:
    if d["folder"]:
        day, name = d["folder"].split("/")
        new = f"{day}/r{name}"                                 # "r" = recorded: never the same folder as a live defect
        shutil.copytree(src / "images" / day / name, OUT / "images" / new, ignore=lambda p, names: [n for n in names if not n.endswith(".jpg")])
        d["folder"] = new
for rows in days.values():
    for r in rows:
        r.update({k: text(r[k]) for k in ("started", "ended", "matched", "ts") if k in r})
(OUT / "days.json").write_text(json.dumps(days, indent=1), encoding="utf-8", newline="\n")
print(", ".join(f"{len(v)} {k}" for k, v in days.items()), "written to", OUT)
