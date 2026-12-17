"""The web page's server: reads what the inspection saved and passes on what the operator chose."""
import asyncio
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from aiohttp import web

from . import camera, db
from .engine import Engine
from .pattern import Pattern
from .settings import DEFECTS, SCHEMA, clean

DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
UPLOADS = db.DATA / "uploads"
MAX_VIDEO = 2_000_000_000
DAY = 86400
HIDDEN = "********"
routes = web.RouteTableDef()


def bad(text, status=400):
    return web.json_response({"error": text}, status=status)


def number(q, key, default=None):
    v = q.get(key)
    if v in (None, ""):
        return default
    try:
        return float(v)
    except ValueError:
        raise web.HTTPBadRequest(text=f"{key} must be a number")


async def body(req):
    try:
        d = await req.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text="JSON is needed")
    return d


# ---------------------------------------------------------------- PIN
def pin_hash(pin, salt):
    return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def set_pin(c, pin):
    if not re.fullmatch(r"\d{4,12}", str(pin)):
        raise ValueError("The PIN must have 4 to 12 digits")
    salt = secrets.token_hex(16)
    db.put(c, "pin", {"salt": salt, "hash": pin_hash(str(pin), salt)})


def logged_in(req):
    return req.app["state"]["sessions"].get(req.cookies.get("creozen", ""), 0) > time.time()


def start_session(app, res):
    token = secrets.token_urlsafe(32)
    app["state"]["sessions"] = {k: v for k, v in app["state"]["sessions"].items() if v > time.time()} | {token: time.time() + 12 * 3600}
    res.set_cookie("creozen", token, httponly=True, samesite="Strict", max_age=12 * 3600)
    return res


@web.middleware
async def guard(req, handler):
    """Everything that changes something needs the PIN, except saying whether a defect is real or false."""
    p = req.path
    if p.startswith("/api/") and req.method not in ("GET", "HEAD"):
        origin = req.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != req.host:
            return bad("not allowed from another page", 403)
        free = p in ("/api/login", "/api/logout", "/api/button") or re.fullmatch(r"/api/defects/\d+/review", p)
        if not free and not logged_in(req):
            return bad("Please enter the PIN first", 401)
    elif p == "/api/settings" and not logged_in(req):
        return bad("Please enter the PIN first", 401)
    try:
        res = await handler(req)
    except web.HTTPException as e:
        if p.startswith("/api/") and e.status >= 400:
            return bad(e.text or e.reason, e.status)
        raise
    except ValueError as e:
        return bad(str(e))
    res.headers.setdefault("X-Content-Type-Options", "nosniff")
    res.headers.setdefault("X-Frame-Options", "DENY")
    res.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'")
    if p.startswith("/api/"):
        res.headers.setdefault("Cache-Control", "no-store")
    return res


@routes.get("/api/session")
async def session(req):
    return web.json_response({"pin_set": db.get(req.app["db"], "pin") is not None, "open": logged_in(req)})


@routes.post("/api/login")
async def login(req):
    app, c, pin = req.app, req.app["db"], str((await body(req)).get("pin", ""))
    if app["state"]["blocked"] > time.time():
        return bad(f"Too many wrong tries. Wait {app['state']['blocked'] - time.time():.0f} seconds.", 429)
    saved = db.get(c, "pin")
    if saved is None:                                          # the very first time: this becomes the PIN
        set_pin(c, pin)
        db.event(c, "info", "The PIN was set")
    else:
        h = await asyncio.to_thread(pin_hash, pin[:64], saved["salt"])
        if not hmac.compare_digest(h, saved["hash"]):
            app["state"]["wrong"] += 1
            if app["state"]["wrong"] % 5 == 0:
                app["state"]["blocked"] = time.time() + 60
                db.event(c, "error", "Wrong PIN entered 5 times")
            return bad("Wrong PIN", 403)
    app["state"]["wrong"] = 0
    return start_session(app, web.json_response({"ok": True}))


@routes.post("/api/logout")
async def logout(req):
    req.app["state"]["sessions"].pop(req.cookies.get("creozen", ""), None)
    res = web.json_response({"ok": True})
    res.del_cookie("creozen")
    return res


@routes.post("/api/pin")
async def change_pin(req):
    set_pin(req.app["db"], (await body(req)).get("pin", ""))
    req.app["state"]["sessions"] = {}
    return start_session(req.app, web.json_response({"ok": True}))


# ---------------------------------------------------------------- live
def read_json(p):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def machine_health():
    def first(p, f=float):
        try:
            return f(Path(p).read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None
    d = shutil.disk_usage(db.DATA)
    h = dict(disk_free=d.free, disk_total=d.total, temperature=None, memory_free=None, memory_total=None, load=None, cores=os.cpu_count())
    t = first("/sys/class/thermal/thermal_zone0/temp")
    if t:
        h["temperature"] = t / 1000
    try:
        m = {k: int(v.split()[0]) * 1024 for k, v in (q.split(":") for q in Path("/proc/meminfo").read_text().splitlines())}
        h["memory_total"], h["memory_free"], h["load"] = m["MemTotal"], m["MemAvailable"], os.getloadavg()[0]
    except (OSError, KeyError, ValueError, AttributeError):
        pass
    return h


@routes.get("/api/status")
async def status(req):
    c, now = req.app["db"], time.time()
    s = read_json(db.RUN / "status.json") or {}
    alive = now - s.get("time", 0) < 15
    if not alive:
        s = {"state": "STARTING", "camera": False}
    s["alive"] = alive
    s["now"] = now
    s["camera_set"] = bool(db.settings(c)["camera_url"])
    s["stop_warning"] = s["state"] == "STOPPED" and now - s.get("since", now) > 60 * db.settings(c)["stop_warn_min"]
    d0, off = chosen_days(c, {})[2], off_kinds(c)
    s["today"] = {"red": 0, "yellow": 0}
    for r in c.execute("SELECT alarm, kind, COUNT(*) n FROM defects WHERE ts>=? AND review!='false' GROUP BY alarm, kind", (d0,)):
        s["today"][r["alarm"]] += 0 if r["kind"] in off else r["n"]
    s["today"].update(times(c, d0, now)[0])
    s["last"] = [defect(r) for r in c.execute(
        f"SELECT * FROM defects WHERE kind NOT IN ({','.join('?' * len(off))}) ORDER BY id DESC LIMIT 6", off)]
    s["video_job"] = read_json(db.RUN / "learn_video.json")
    return web.json_response(s)


@routes.get("/api/live.jpg")
async def live(req):
    (db.RUN / "viewer").touch()                                # tells the inspection that somebody is watching
    try:
        return web.Response(body=(db.RUN / "live.jpg").read_bytes(), content_type="image/jpeg")
    except OSError:
        raise web.HTTPNotFound(text="no picture yet")


@routes.get("/api/system")
async def system(req):
    c = req.app["db"]
    h = machine_health()
    h["pictures"] = c.execute("SELECT COUNT(*) n FROM defects").fetchone()["n"]
    h["events"] = [dict(r) for r in c.execute("SELECT ts, level, text FROM events ORDER BY id DESC LIMIT 60")]
    return web.json_response(h)


@routes.post("/api/system/restart")
async def restart(req):
    db.command(req.app["db"], "restart")
    return web.json_response({"ok": True})


# ---------------------------------------------------------------- defects
def defect(r):
    d = dict(r)
    d["name"] = DEFECTS.get(d["kind"], (d["kind"],))[0]
    d["pictures"] = bool(d["folder"]) and (db.IMAGES / d["folder"] / "close.jpg").exists()
    return d


@routes.get("/api/alarms")
async def alarms(req):
    """For lights and buzzers. Without "after": only the newest number. With it: every defect since then, oldest first. Keep this stable."""
    c, after = req.app["db"], number(req.query, "after")
    newest = c.execute("SELECT COALESCE(MAX(id), 0) n FROM defects").fetchone()["n"]
    rows = [] if after is None else c.execute("SELECT * FROM defects WHERE id>? ORDER BY id LIMIT 100", (int(after),)).fetchall()
    s = read_json(db.RUN / "status.json") or {}
    alive = time.time() - s.get("time", 0) < 15
    return web.json_response({
        "last": rows[-1]["id"] if rows else newest, "machine": s.get("state") if alive else "STARTING", "camera": bool(alive and s.get("camera")),
        "alarms": [{"id": r["id"], "time": r["ts"], "alarm": r["alarm"], "kind": r["kind"], "name": DEFECTS.get(r["kind"], (r["kind"],))[0], "row": r["row"],
                    "row_end": r["row_end"], "place": r["place"], "pattern": r["pattern"], "picture": f"/images/{r['id']}/marked.jpg"} for r in rows]})


@routes.post(r"/api/defects/{id:\d+}/review")
async def review(req):
    v = (await body(req)).get("review")
    if v not in ("real", "false", ""):
        return bad("real, false or empty is needed")
    if not req.app["db"].execute("UPDATE defects SET review=? WHERE id=?", (v, int(req.match_info["id"]))).rowcount:
        return bad("not found", 404)
    return web.json_response({"ok": True})


@routes.post("/api/button")
async def button(req):
    """The two buttons at the machine: {"answer": "real"} or {"answer": "false"}. Without "alarm" it belongs to the newest alarm
    of the last 10 minutes that has no answer yet. "time" (seconds) is for a button press that is sent later. Keep this stable."""
    c, q = req.app["db"], await body(req)
    answer = {"real": "real", "true": "real", "false": "false"}.get(str(q.get("answer")).lower())
    if answer is None:
        return bad('"answer" must be "real" or "false"')
    if q.get("alarm") is not None:
        r = c.execute("SELECT * FROM defects WHERE id=?", (int(number(q, "alarm")),)).fetchone()
    else:
        t = number(q, "time", time.time())
        r = c.execute("SELECT * FROM defects WHERE ts<=? AND ts>? AND review='' ORDER BY id DESC LIMIT 1", (t + 2, t - 600)).fetchone()
    if r is None:
        return bad("there is no alarm for this button press", 404)
    c.execute("UPDATE defects SET review=? WHERE id=?", (answer, r["id"]))
    return web.json_response({"ok": True, "alarm": r["id"], "name": DEFECTS.get(r["kind"], (r["kind"],))[0], "answer": answer})


@routes.get(r"/images/{id:\d+}/{name:(marked|clean|close)}.jpg")
async def image(req):
    r = req.app["db"].execute("SELECT folder FROM defects WHERE id=?", (int(req.match_info["id"]),)).fetchone()
    p = db.IMAGES / r["folder"] / (req.match_info["name"] + ".jpg") if r and r["folder"] else None
    if p is None or not p.exists():
        raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Cache-Control": "max-age=86400"})



# ---------------------------------------------------------------- patterns
def pattern_row(c, req):
    r = c.execute("SELECT * FROM patterns WHERE id=?", (int(req.match_info["id"]),)).fetchone()
    if r is None:
        raise web.HTTPNotFound(text="this pattern does not exist")
    return r


def good_name(v):
    v = " ".join(str(v or "").split())
    if not 1 <= len(v) <= 60 or any(ord(ch) < 32 for ch in v):
        raise ValueError("The name must have 1 to 60 letters")
    return v


@routes.get("/api/patterns")
async def patterns(req):
    c, out = req.app["db"], []
    active = db.get(c, "active_pattern")
    cam = db.settings(c)["camera_profile"]
    for r in c.execute("SELECT * FROM patterns ORDER BY name COLLATE NOCASE"):
        d = dict(r)
        try:
            p = Pattern.from_bytes((db.PATTERNS / r["file"]).read_bytes())
            d["x"] = [round(float(v), 1) for v in p.lines]
        except (OSError, ValueError):
            d["x"] = []
        d["active"], d["usable"] = r["id"] == active, r["camera"] == cam and bool(d["x"])
        d.pop("file")
        out.append(d)
    return web.json_response(out)


@routes.post(r"/api/patterns/{id:\d+}/use")
async def use(req):
    c = req.app["db"]
    r = pattern_row(c, req)
    if r["camera"] != db.settings(c)["camera_profile"]:
        return bad("This pattern was learned with another camera position")
    db.command(c, "use", r["id"])
    return web.json_response({"ok": True})


@routes.post(r"/api/patterns/{id:\d+}/rename")
async def rename(req):
    c, name = req.app["db"], good_name((await body(req)).get("name"))
    r = pattern_row(c, req)
    if c.execute("SELECT 1 FROM patterns WHERE name=? AND id!=?", (name, r["id"])).fetchone():
        return bad("This name is already used")
    c.execute("UPDATE patterns SET name=? WHERE id=?", (name, r["id"]))
    return web.json_response({"ok": True})


@routes.delete(r"/api/patterns/{id:\d+}")
async def delete(req):
    c = req.app["db"]
    r = pattern_row(c, req)
    if r["id"] == db.get(c, "active_pattern"):
        return bad("This pattern is in use. Choose another one first.")
    c.execute("DELETE FROM patterns WHERE id=?", (r["id"],))
    (db.PATTERNS / r["file"]).unlink(missing_ok=True)
    db.event(c, "info", f"Pattern '{r['name']}' deleted")
    return web.json_response({"ok": True})


@routes.get(r"/api/patterns/{id:\d+}/download")
async def download(req):
    r = pattern_row(req.app["db"], req)
    p = Pattern.from_bytes((db.PATTERNS / r["file"]).read_bytes())
    p.name = r["name"]
    name = re.sub(r"[^\w-]+", "_", r["name"], flags=re.ASCII).strip("_") or "pattern"
    return web.Response(body=p.to_bytes(), content_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{name}.pattern"'})


async def save_part(req, path, limit):
    """Streams one uploaded file to disk. Returns the text fields sent before it."""
    if not req.content_type.startswith("multipart/"):
        raise ValueError("a file is needed")
    fields, size = {}, 0
    async for part in await req.multipart():
        if part.filename is None:
            fields[part.name] = (await part.read(decode=True))[:500].decode("utf-8", "replace")
            continue
        with open(path, "wb") as f:
            while chunk := await part.read_chunk(1 << 18):
                size += len(chunk)
                if size > limit:
                    raise ValueError("the file is too large")
                f.write(chunk)
        return fields
    raise ValueError("a file is needed")


@routes.post("/api/patterns/upload")
async def upload(req):
    c, tmp = req.app["db"], UPLOADS / f"{secrets.token_hex(8)}.pattern"
    try:
        await save_part(req, tmp, 20_000_000)
        p = Pattern.from_bytes(tmp.read_bytes())
    finally:
        tmp.unlink(missing_ok=True)
    if p.camera not in camera.available():
        return bad("This pattern belongs to a camera position that this unit does not know")
    if p.normal is None:
        return bad("This pattern file is not complete")
    await asyncio.to_thread(lambda: Engine(camera.Camera(p.camera), p))        # raises ValueError when it does not fit
    pid = db.add_pattern(c, p)
    db.event(c, "info", f"Pattern '{p.name}' uploaded")
    return web.json_response({"ok": True, "id": pid})


@routes.post("/api/patterns/video")
async def upload_video(req):
    app, c = req.app, req.app["db"]
    if app["state"]["video"]:
        return bad("Another video is being studied. Please wait.")
    if shutil.disk_usage(db.DATA).free < (req.content_length or MAX_VIDEO) + 2e9:
        return bad("Not enough free disk space for this video")
    app["state"]["video"] = True
    tmp = UPLOADS / f"{secrets.token_hex(8)}.video"
    try:
        f = await save_part(req, tmp, MAX_VIDEO)
        name = good_name(f.get("name"))
        db.write(db.RUN / "learn_video.json", json.dumps({"name": name, "progress": 0, "done": False}).encode())
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "creozen.learn_video", str(tmp), name)
    except BaseException:
        tmp.unlink(missing_ok=True)
        app["state"]["video"] = False
        raise

    async def wait():
        try:
            code = await proc.wait()
            s = read_json(db.RUN / "learn_video.json") or {}
            if not s.get("done"):
                s.update(done=True, error=s.get("error") or f"The video could not be studied (code {code})")
                db.write(db.RUN / "learn_video.json", json.dumps(s).encode())
        finally:
            tmp.unlink(missing_ok=True)
            app["state"]["video"] = False
    app["state"]["task"] = asyncio.create_task(wait())
    return web.json_response({"ok": True})


@routes.post("/api/learn")
async def learn(req):
    db.command(req.app["db"], "learn", good_name((await body(req)).get("name")))
    return web.json_response({"ok": True})


@routes.post("/api/learn/{what:(accept|cancel)}")
async def learn_end(req):
    db.command(req.app["db"], "learn_" + req.match_info["what"])
    return web.json_response({"ok": True})


# ---------------------------------------------------------------- daily log
def off_kinds(c):
    """Defects that are switched off are not shown and not counted, also old ones."""
    s = db.settings(c)
    return [k for k in DEFECTS if not s[f"{k}.on"]]


def shifts(s):
    marks = [(name, s[key]) for name, key in (("A", "shift_a"), ("B", "shift_b"), ("C", "shift_c"))][:s["shifts"]]
    return sorted(marks, key=lambda m: m[1])


def at(day, hhmm):
    return day.replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]), second=0, microsecond=0)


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
            raise web.HTTPBadRequest(text="a date like 2026-12-16 is needed")
    if q.get("from"):
        a = day("from", None)
    else:                                                      # without a date: the newest working day with something in it
        last = c.execute("SELECT MAX(COALESCE(ended, started)) m FROM periods").fetchone()["m"]
        a = min(today(c), working_day(c, datetime.fromtimestamp(last - 1)) if last else today(c))
    b = day("to", a)
    if not timedelta(0) <= b - a <= timedelta(days=366):
        raise web.HTTPBadRequest(text="Please choose at most one year")
    first = shifts(db.settings(c))[0][1]
    return a, b, at(a, first).timestamp(), at(b + timedelta(days=1), first).timestamp()


def times(c, a, b):
    """Seconds per state inside a..b, and the single periods."""
    out, periods = {"RUNNING": 0.0, "STOPPED": 0.0, "UNKNOWN": 0.0, "NO CAMERA": 0.0}, []
    for r in c.execute("SELECT * FROM periods WHERE started<? AND COALESCE(ended, started)>? ORDER BY started", (b, a)):
        s, e = max(r["started"], a), min(r["ended"] or r["started"], b)
        if e > s:
            out[r["state"]] += e - s
            periods.append({"state": r["state"], "from": s, "to": e})
    return out, periods


def master(c, d0, d1):
    """One line per working day, shift and pattern."""
    now, out, marks, off = time.time(), [], shifts(db.settings(c)), off_kinds(c)
    d = d0
    while d <= d1:
        begin = [(n, at(d, v).timestamp()) for n, v in marks] + [("", at(d + timedelta(days=1), marks[0][1]).timestamp())]
        for (shift, s0), (_, s1) in zip(begin, begin[1:]):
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
        stops = [p["to"] - p["from"] for p in periods if p["state"] == "STOPPED"]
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
    out += [{"type": "event", "t": r["ts"], "level": r["level"], "text": r["text"]} for r in c.execute("SELECT * FROM events WHERE ts>=? AND ts<?", (a, b))]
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


@routes.get("/api/day")
async def day(req):
    c = req.app["db"]
    d0, d1, a, b = chosen_days(c, req.query)
    t, periods = times(c, a, b)
    rows = log_rows(c, a, b)
    return web.json_response({"from": d0.strftime("%Y-%m-%d"), "to": d1.strftime("%Y-%m-%d"), "today": today(c).strftime("%Y-%m-%d"), "days": days_with_data(c), "times": t,
                              "periods": periods[-3000:], "master": master(c, d0, d1), "runs": runs(c, a, b), "log": rows[-3000:], "cut": len(rows) > 3000, "off": off_kinds(c),
                              "names": {k: v[0] for k, v in DEFECTS.items()}})


def sheet(name, head, rows):
    def safe(v):                                               # spreadsheet programs run text that starts with = + - @
        return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v
    f = io.StringIO()
    x = csv.writer(f)
    x.writerow(head)
    x.writerows([safe(v) for v in r] for r in rows)
    return web.Response(text="\ufeff" + f.getvalue(), content_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


def clock(t):
    return datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else ""


def hms(s):
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


@routes.get("/api/master.csv")
async def master_csv(req):
    c = req.app["db"]
    d0, d1, *_ = chosen_days(c, req.query)
    kinds = [k for k in DEFECTS if k not in off_kinds(c)]
    return sheet("creozen_master_table",
                 ["Date", "Shift", "Pattern", "Pattern type", "Start", "End", "Total machine time", "Total running time", "Total idle time", "Rows checked",
                  "No. of defects", *[DEFECTS[k][0] for k in kinds], "Accuracy %", "Checked by a person"],
                 [[m["day"], m["shift"], m["pattern"], {"box": "Boxes", "vertical": "Vertical lines", "horizontal": "Horizontal lines"}.get(m["kind"], ""),
                   clock(m["start"]), clock(m["end"]), hms(m["machine"]), hms(m["working"]), hms(m["idle"]), m["rows"], m["defects"],
                   *[m["kinds"].get(k, 0) for k in kinds], "" if m["accuracy"] is None else round(100 * m["accuracy"], 1), m["real"] + m["false"]]
                  for m in master(c, d0, d1)])


@routes.get("/api/patterns.csv")
async def runs_csv(req):
    c = req.app["db"]
    _, _, a, b = chosen_days(c, req.query)
    kinds = [k for k in DEFECTS if k not in off_kinds(c)]
    when = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""
    return sheet("creozen_pattern_runs", ["Pattern", "From", "Until", "Pattern matched at", "Chosen", "Machine time", "Running", "Idle", "Stops", "Longest stop",
                                          "Rows checked", "Defects", *[DEFECTS[k][0] for k in kinds], "Real", "False"],
                 [[m["pattern"], when(m["from"]), "" if m["open"] else when(m["to"]), when(m["matched"]), m["how"], hms(m["working"] + m["idle"]), hms(m["working"]),
                   hms(m["idle"]), m["stops"], hms(m["longest"]), m["rows"], m["defects"], *[m["kinds"].get(k, 0) for k in kinds], m["real"], m["false"]] for m in runs(c, a, b)])


@routes.get("/api/log.csv")
async def log_csv(req):
    c = req.app["db"]
    _, _, a, b = chosen_days(c, req.query)
    out = []
    for r in log_rows(c, a, b):
        d = [datetime.fromtimestamp(r["t"]).strftime("%Y-%m-%d"), clock(r["t"])]
        if r["type"] == "period":
            out.append(d + [{"RUNNING": "Machine running", "STOPPED": "Machine stopped", "UNKNOWN": "View blocked", "NO CAMERA": "No camera"}[r["state"]],
                            "", "", "", clock(r["to"]), hms(r["to"] - r["from"]), "", ""])
        elif r["type"] == "defect":
            out.append(d + [r["name"], r["alarm"], r["row"], r["place"], "", "", round(r["strength"], 2), r["review"]])
        else:
            out.append(d + [r["text"]] + [""] * 7)
    return sheet("creozen_daily_log", ["Date", "Time", "What", "Alarm", "Row or section", "Place", "Until", "Length", "Strength", "Checked by a person"], out)


# ---------------------------------------------------------------- settings
@routes.get("/api/settings")
async def get_settings(req):
    s = db.settings(req.app["db"])
    s["camera_url"] = HIDDEN if s["camera_url"] else ""        # the address may hold a password: it never leaves the unit
    return web.json_response({"schema": SCHEMA, "values": s, "cameras": camera.available(), "pin_set": True})


@routes.put("/api/settings")
async def put_settings(req):
    c, new = req.app["db"], {}
    for k, v in (await body(req)).items():
        if k == "camera_url" and v == HIDDEN:
            continue
        new[k] = clean(k, v, camera.available())
    for k, v in new.items():
        db.put(c, k, v)
    db.command(c, "settings")
    return web.json_response({"ok": True})


@routes.post("/api/settings/reset")
async def reset_settings(req):
    c = req.app["db"]
    for g in SCHEMA:
        for i in g["items"]:
            if g["group"] != "Camera":
                db.put(c, i["key"], i["default"])
    db.command(c, "settings")
    return web.json_response({"ok": True})


@routes.post("/api/camera/test")
async def test_camera(req):
    c, v = req.app["db"], str((await body(req)).get("camera_url", ""))
    url = db.settings(c)["camera_url"] if v == HIDDEN else clean("camera_url", v)
    if not url:
        return bad("Please enter the camera address")
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error"] + (["-rtsp_transport", "tcp"] if url.startswith("rtsp") else []) + [
        "-i", url, "-frames:v", "1", "-vf", "scale=960:-2", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"]
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), 15)
    except asyncio.TimeoutError:
        p.kill()
        await p.wait()
        return bad("No answer from the camera within 15 seconds")
    if p.returncode or not out:
        t = (err.decode(errors="replace").strip().splitlines() or ["no picture"])[-1].replace(url, "<camera>")
        t = re.sub(r"://[^/\s]*@", "://", t)
        return bad(f"The camera did not answer correctly: {t[:160]}")
    return web.Response(body=out, content_type="image/jpeg")


# ---------------------------------------------------------------- pages
@routes.get("/{path:.*}")
async def page(req):
    if req.path.startswith("/api/"):
        raise web.HTTPNotFound(text="unknown address")
    p = (DIST / req.match_info["path"]).resolve()
    if not p.is_relative_to(DIST) or not p.is_file():
        p = DIST / "index.html"
    if not p.exists():
        return web.Response(text="The web page is not built yet. Run: npm install && npm run build  (in the web folder)", status=503)
    fixed = "assets" in p.parts
    return web.FileResponse(p, headers={"Cache-Control": "max-age=31536000, immutable" if fixed else "no-cache"})


def make_app():
    app = web.Application(middlewares=[guard], client_max_size=1 << 20)
    app["db"] = db.connect()
    app["state"] = dict(sessions={}, wrong=0, blocked=0, video=False, task=None)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    for f in UPLOADS.iterdir():
        f.unlink(missing_ok=True)
    (db.RUN / "learn_video.json").unlink(missing_ok=True)
    app.add_routes(routes)
    return app


def main():
    web.run_app(make_app(), host=os.environ.get("CREOZEN_HOST", "0.0.0.0"), port=int(os.environ.get("CREOZEN_PORT", "8080")), access_log=None, print=None)


if __name__ == "__main__":
    main()
