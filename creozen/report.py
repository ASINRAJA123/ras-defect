"""The numbers of the Daily log. Used by the unit itself and by the online page (api/index.py), so both always show the same."""
import csv
import io
import re
import time
from datetime import datetime, timedelta

from . import db
from .settings import DEFECTS

# what may be ordered from the online page; everything else works only at the unit
ORDERS = [re.compile(x) for x in (r"POST /api/patterns/\d+/(use|rename)", r"DELETE /api/patterns/\d+", r"POST /api/learn", r"POST /api/learn/(accept|cancel)",
                                  r"PUT /api/settings", r"POST /api/settings/reset", r"POST /api/system/restart", r"POST /api/defects/\d+/review", r"POST /api/(defects|periods|events)/\d+/remark",
                                  r"POST /api/recordings/(start|stop)", r"DELETE /api/recordings/[A-Za-z0-9._-]+\.mkv")]
# notes of the people at the machine: without the PIN, and from the online page also while the unit is off
NOTES = re.compile(r"/api/(defects)/(\d+)/(review)|/api/(defects|periods|events)/(\d+)/(remark)")


def may_order(method, path):
    return any(x.fullmatch(f"{method} {path}") for x in ORDERS)


def clean_remark(v):
    if not isinstance(v, str) or len(v) > 300:
        raise ValueError("A remark can have at most 300 characters")
    return " ".join(v.split())


def has_picture(folder):
    try:                                                       # an empty file is a picture lost in a power cut
        return bool(folder) and (db.IMAGES / folder / "close.jpg").stat().st_size > 0
    except OSError:
        return False


def defect(r):
    d = dict(r)
    d["name"] = DEFECTS.get(d["kind"], (d["kind"],))[0]
    d["pictures"] = has_picture(d["folder"])
    return d


def off_kinds(c):
    """Defects that are switched off are not shown and not counted, also old ones."""
    s = db.settings(c)
    return [k for k in DEFECTS if not s[f"{k}.on"]]


def shifts(s):
    marks = [(name, s[key]) for name, key in (("1", "shift_a"), ("2", "shift_b"), ("3", "shift_c"))][:s["shifts"]]
    return sorted(marks, key=lambda m: m[1])


def at(day, hhmm):
    return day.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0)


def shift_times(s, day):
    """(name, start, end) of one working day. The time after the last shift has the name "Outside shift"."""
    marks = shifts(s)
    begin, over = [(n, at(day, v)) for n, v in marks], at(day + timedelta(days=1), marks[0][1])
    end = over
    if s["shifts"] < 3:
        end = at(day, s["shift_end"])
        end = min(end if end > begin[-1][1] else end + timedelta(days=1), over)
    out = [(n, t.timestamp(), u.timestamp()) for (n, t), (_, u) in zip(begin, begin[1:] + [("", end)])]
    return out + ([("Outside shift", end.timestamp(), over.timestamp())] if end < over else [])


def in_shift(s, a, b):
    """Seconds of a..b that lie inside a shift."""
    n, d = 0.0, datetime.fromtimestamp(a).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    while d.timestamp() < b:
        n += sum(max(0, min(b, y) - max(a, x)) for name, x, y in shift_times(s, d) if name != "Outside shift")
        d += timedelta(days=1)
    return n


def working_day(c, t):
    """A working day begins with the first shift, so the night shift stays on the day on which it began."""
    return (t if t >= at(t, shifts(db.settings(c))[0][1]) else t - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def today(c):
    return working_day(c, datetime.now())


def chosen_days(c, q):
    """First and last working day of the question, as real start and end."""
    def day(key, default):
        try:
            return datetime.strptime(q[key], "%Y-%m-%d") if q.get(key) else default
        except ValueError:
            raise ValueError("a date like 2026-12-16 is needed")
    if q.get("from"):
        a = day("from", None)
    else:                                                      # without a date: the newest working day with something in it
        last = c.execute("SELECT MAX(COALESCE(ended, started)) m FROM periods").fetchone()["m"]
        a = min(today(c), working_day(c, datetime.fromtimestamp(last - 1)) if last else today(c))
    b = day("to", a)
    if not timedelta(0) <= b - a <= timedelta(days=366):
        raise ValueError("Please choose at most one year")
    first = shifts(db.settings(c))[0][1]
    return a, b, at(a, first).timestamp(), at(b + timedelta(days=1), first).timestamp()


def times(c, a, b):
    """Seconds per state inside a..b, and the single periods. Outside the shifts only running counts: a machine that stands at night is not idle."""
    st = db.settings(c)
    out, periods = {"RUNNING": 0.0, "STOPPED": 0.0, "UNKNOWN": 0.0, "NO CAMERA": 0.0}, []
    for r in c.execute("SELECT * FROM periods WHERE started<? AND COALESCE(ended, started)>? ORDER BY started", (b, a)):
        s, e = max(r["started"], a), min(r["ended"] or r["started"], b)
        if e > s:
            n = e - s if r["state"] == "RUNNING" else in_shift(st, s, e)
            out[r["state"]] += n
            periods.append({"id": r["id"], "state": r["state"], "from": s, "to": e, "counted": n, "remark": r["remark"] or ""})
    return out, periods


def master(c, d0, d1):
    """One line per working day, shift and pattern."""
    now, out, st, off = time.time(), [], db.settings(c), off_kinds(c)
    d = d0
    while d <= d1:
        for shift, s0, s1 in shift_times(st, d):
            lines = {}
            for j in c.execute("SELECT * FROM jobs WHERE started<? AND COALESCE(ended, ?)>? ORDER BY started", (s1, now, s0)).fetchall():
                x, y = max(s0, j["started"]), min(s1, j["ended"] or now)
                m = lines.setdefault(j["pattern"], dict(day=d.strftime("%Y-%m-%d"), shift=shift, pattern=j["pattern"], kind=j["kind"], start=None, end=None,
                                                        working=0.0, idle=0.0, unwatched=0.0, rows=0, defects=0, real=0, false=0, kinds={}))
                if s0 <= j["started"]:
                    m["rows"] += j["rows"] - j["not_checked"]
                t, periods = times(c, x, y)
                m["working"], m["idle"], m["unwatched"] = m["working"] + t["RUNNING"], m["idle"] + t["STOPPED"], m["unwatched"] + t["UNKNOWN"] + t["NO CAMERA"]
                seen = [p for p in periods if p["state"] in ("RUNNING", "STOPPED")]
                if seen:
                    m["start"] = m["start"] or seen[0]["from"]
                    m["end"] = seen[-1]["to"]
                for r in c.execute("SELECT kind, review, COUNT(*) n FROM defects WHERE job_id=? AND ts>=? AND ts<? GROUP BY kind, review", (j["id"], s0, s1)):
                    if r["kind"] in off:
                        continue
                    if r["review"] in ("real", "false"):
                        m[r["review"]] += r["n"]
                    if r["review"] != "false":
                        m["defects"] += r["n"]
                        m["kinds"][r["kind"]] = m["kinds"].get(r["kind"], 0) + r["n"]
            for m in lines.values():
                checked = m["real"] + m["false"]                   # only a person can say whether an alarm was right
                m["accuracy"] = m["real"] / checked if checked else None
                m["unreviewed"] = m["defects"] - m["real"]
                m["machine"] = m["working"] + m["idle"]
                if m["machine"] >= 1 or m["defects"] or m["false"]:
                    out.append(m)
        d += timedelta(days=1)
    return out


def runs(c, a, b):
    """Which pattern ran from when to when. A short break with the same pattern (a restart) is not a new run."""
    out, off = [], off_kinds(c)
    for j in c.execute("SELECT * FROM jobs WHERE started<? AND COALESCE(ended, ?)>? ORDER BY started", (b, time.time(), a)).fetchall():
        x, y = max(a, j["started"]), min(b, j["ended"] or time.time())
        t, periods = times(c, x, y)
        stops = [p["counted"] for p in periods if p["state"] == "STOPPED" and p["counted"]]
        if y - x < 1:
            continue
        m = out[-1] if out and out[-1]["pattern"] == j["pattern"] and x - out[-1]["to"] < 600 else None
        if m is None:
            m = dict(pattern=j["pattern"], kind=j["kind"], how=j["how"], matched=j["matched"], working=0.0, idle=0.0, stops=0, longest=0.0,
                     rows=0, defects=0, real=0, false=0, kinds={}, **{"from": x})
            out.append(m)
        m["to"], m["open"], m["matched"] = y, j["ended"] is None, m["matched"] or j["matched"]
        m["working"], m["idle"] = m["working"] + t["RUNNING"], m["idle"] + t["STOPPED"]
        m["stops"], m["longest"] = m["stops"] + len(stops), max([m["longest"], *stops])
        m["rows"] += j["rows"] - j["not_checked"] if j["started"] >= a else 0
        for r in c.execute("SELECT kind, review FROM defects WHERE job_id=? AND ts>=? AND ts<?", (j["id"], a, b)):
            if r["kind"] in off:
                continue
            if r["review"] in ("real", "false"):
                m[r["review"]] += 1
            if r["review"] != "false":
                m["defects"] += 1
                m["kinds"][r["kind"]] = m["kinds"].get(r["kind"], 0) + 1
    for m in out:
        m["unreviewed"] = m["defects"] - m["real"]
    return out


def log_rows(c, a, b):
    """Everything that happened, from the start of the stream to its end."""
    _, periods = times(c, a, b)
    out = [{"type": "period", "t": p["from"], **p} for p in periods if p["to"] - p["from"] >= 1]
    out += [{"type": "defect", "t": r["ts"], **defect(r)} for r in c.execute("SELECT d.*, j.kind pattern_kind FROM defects d LEFT JOIN jobs j ON j.id=d.job_id WHERE ts>=? AND ts<? ORDER BY ts", (a, b))]
    out += [{"type": "event", "t": r["ts"], "id": r["id"], "level": r["level"], "text": r["text"], "remark": r["remark"] or ""} for r in c.execute("SELECT * FROM events WHERE ts>=? AND ts<?", (a, b))]
    off = off_kinds(c)
    out = [r for r in out if r.get("kind") not in off]
    return sorted(out, key=lambda r: r["t"])


def days_with_data(c):
    """The newest working days on which the camera saw the machine."""
    out = set()
    for r in c.execute("SELECT started, COALESCE(ended, started) e FROM periods WHERE state IN ('RUNNING', 'STOPPED') ORDER BY started DESC"):
        d, last = (working_day(c, datetime.fromtimestamp(t)) for t in (r["started"], max(r["started"], r["e"] - 1)))
        while d <= last:
            out.add(d.strftime("%Y-%m-%d"))
            d += timedelta(days=1)
        if len(out) >= 14:
            break
    return sorted(out)


def day(c, q):
    d0, d1, a, b = chosen_days(c, q)
    t, periods = times(c, a, b)
    rows = log_rows(c, a, b)
    return {"from": d0.strftime("%Y-%m-%d"), "to": d1.strftime("%Y-%m-%d"), "today": today(c).strftime("%Y-%m-%d"), "days": days_with_data(c), "times": t,
                              "periods": periods[-3000:], "master": master(c, d0, d1), "runs": runs(c, a, b), "log": rows[-3000:], "cut": len(rows) > 3000, "off": off_kinds(c),
                              "names": {k: v[0] for k, v in DEFECTS.items()}}


def sheet(name, head, rows):
    def safe(v):                                               # spreadsheet programs run text that starts with = + - @
        return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v
    f = io.StringIO()
    x = csv.writer(f)
    x.writerow(head)
    x.writerows([safe(v) for v in r] for r in rows)
    return name + ".csv", "\ufeff" + f.getvalue()


def clock(t):
    return datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else ""


def hms(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def master_csv(c, q):
    d0, d1, *_ = chosen_days(c, q)
    kinds = [k for k in DEFECTS if k not in off_kinds(c)]
    return sheet("creozen_master_table",
                 ["Date", "Shift", "Pattern", "Pattern type", "Start", "End", "Total machine time", "Total running time", "Total idle time", "Rows checked",
                  "No. of defects", *[DEFECTS[k][0] for k in kinds], "Accuracy %", "Checked by a person"],
                 [[m["day"], m["shift"], m["pattern"], {"box": "Boxes", "vertical": "Vertical lines", "horizontal": "Horizontal lines"}.get(m["kind"], ""),
                   clock(m["start"]), clock(m["end"]), hms(m["machine"]), hms(m["working"]), hms(m["idle"]), m["rows"], m["defects"],
                   *[m["kinds"].get(k, 0) for k in kinds], "" if m["accuracy"] is None else round(100 * m["accuracy"], 1), m["real"] + m["false"]]
                  for m in master(c, d0, d1)])


def runs_csv(c, q):
    _, _, a, b = chosen_days(c, q)
    kinds = [k for k in DEFECTS if k not in off_kinds(c)]
    when = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""
    return sheet("creozen_pattern_runs", ["Pattern", "From", "Until", "Pattern matched at", "Chosen", "Machine time", "Running", "Idle", "Stops", "Longest stop",
                                          "Rows checked", "Defects", *[DEFECTS[k][0] for k in kinds], "Real", "False"],
                 [[m["pattern"], when(m["from"]), "" if m["open"] else when(m["to"]), when(m["matched"]), m["how"], hms(m["working"] + m["idle"]), hms(m["working"]),
                   hms(m["idle"]), m["stops"], hms(m["longest"]), m["rows"], m["defects"], *[m["kinds"].get(k, 0) for k in kinds], m["real"], m["false"]] for m in runs(c, a, b)])


def log_csv(c, q):
    _, _, a, b = chosen_days(c, q)
    out = []
    for r in log_rows(c, a, b):
        d = [datetime.fromtimestamp(r["t"]).strftime("%Y-%m-%d"), clock(r["t"])]
        if r["type"] == "period":
            out.append(d + [{"RUNNING": "Machine running", "STOPPED": "Machine stopped", "UNKNOWN": "View blocked", "NO CAMERA": "No camera"}[r["state"]],
                            "", "", "", clock(r["to"]), hms(r["to"] - r["from"]), "", "", r["remark"]])
        elif r["type"] == "defect":
            out.append(d + [r["name"], r["alarm"], r["row"], r["place"], "", "", round(r["strength"], 2), r["review"], r["remark"] or ""])
        else:
            out.append(d + [r["text"]] + [""] * 7 + [r["remark"]])
    return sheet("creozen_daily_log", ["Date", "Time", "What", "Alarm", "Row or section", "Place", "Until", "Length", "Strength", "Checked by a person", "Remark"], out)


SHEETS = {"master": master_csv, "patterns": runs_csv, "log": log_csv}
