"""Fills an EMPTY data folder with invented sample data, to show how the pages look.   CREOZEN_DATA=<new folder> python tools/sample_data.py <folder with real pictures>..."""
import random
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creozen import db, unit

random.seed(4)
c = db.connect()
unit.first_start(c)
if c.execute("SELECT COUNT(*) n FROM periods").fetchone()["n"]:
    sys.exit("this data folder is not empty")
pics = {}
for root in sys.argv[1:]:
    for p in Path(root).glob("images/*/*"):
        pics.setdefault(p.name.split("_", 1)[1], []).append(p)
KINDS = {"box": ["missing_stitch"] * 5 + ["stitch_gap"] * 2 + ["fold"] * 2 + ["cloth_join"], "vertical": ["open_edge"] * 4 + ["black_spot"] * 2}
PLACE = dict(missing_stitch="box 2", stitch_gap="box 6", fold="box 1-9", cloth_join="full width", open_edge="left edge", black_spot="part 1")
first = (datetime.now() - timedelta(days=7)).replace(hour=6, minute=0, second=0, microsecond=0)
end = time.time() - 60
c.execute("BEGIN")
for day in range(8):
    for shift in range(3):
        if (day, shift) in ((1, 2), (4, 2)):               # two nights without work
            continue
        t = (first + timedelta(days=day, hours=8 * shift, minutes=random.randint(2, 15))).timestamp()
        stop = min((first + timedelta(days=day, hours=8 * shift + 7, minutes=random.randint(20, 50))).timestamp(), end)
        if t >= stop:
            continue
        kind = random.choice(("box", "vertical"))
        name = "Sample Box 9" if kind == "box" else "Sample Vertical 6"
        job = c.execute("INSERT INTO jobs(pattern, kind, started, ended, rows, matched, how) VALUES(?,?,?,?,0,?,?)", (name, kind, t, stop, t + 20, random.choice(("by itself", "chosen")))).lastrowid
        db.event(c, "info", "SAMPLE DATA, not real: checking with pattern '%s'" % name, t)
        rows = 0
        while t < stop:
            n = min(t + random.uniform(1500, 5400), stop)
            c.execute("INSERT INTO periods(state, started, ended) VALUES('RUNNING',?,?)", (t, n))
            for _ in range(random.choice((0, 0, 1, 1, 2))):
                k = random.choice(KINDS[kind])
                ts, row = random.uniform(t, n), rows + random.randint(1, 150)
                d = c.execute("INSERT INTO defects(job_id, pattern, kind, alarm, ts, row, row_end, place, strength, review, folder) VALUES(?,?,?,?,?,?,?,?,?,?,'')",
                              (job, name, k, "yellow" if k in ("open_edge", "cloth_join") else "red", ts, row, row, PLACE[k],
                               random.uniform(.8, .99) if "stitch" in k or k == "cloth_join" else 60, random.choice(("real",) * 12 + ("false",) + ("",) * 5) if day < 7 else "")).lastrowid
                if pics.get(k):
                    folder = f"{time.strftime('%Y-%m-%d', time.localtime(ts))}/{d:07d}_{k}"
                    shutil.copytree(random.choice(pics[k]), db.IMAGES / folder)
                    c.execute("UPDATE defects SET folder=? WHERE id=?", (folder, d))
            rows += int((n - t) / 7.5)
            t = n
            if t < stop:
                n = min(t + random.choice((random.uniform(60, 400), random.uniform(400, 2400))), stop)
                c.execute("INSERT INTO periods(state, started, ended) VALUES('STOPPED',?,?)", (t, n))
                t = n
        c.execute("UPDATE jobs SET rows=? WHERE id=?", (rows, job))
c.execute("COMMIT")
print("sample data written to", db.DATA)
