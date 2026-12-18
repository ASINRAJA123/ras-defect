"""The web page's server: reads what the inspection saved and passes on what the operator chose."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import camera, db, report
from .engine import Engine
from .pattern import Pattern
from .report import chosen_days, defect, off_kinds, times
from .settings import DEFECTS, SCHEMA, clean

DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
UPLOADS = db.DATA / "uploads"
MAX_VIDEO = 2_000_000_000
DAY = 86400
MAX_VIEWERS = 10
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
OPEN = 12 * 3600                                               # s: how long the PIN stays open (settings lock: left out for now)


def set_pin(c, pin):
    if not re.fullmatch(r"\d{4,12}", str(pin)):
        raise ValueError("The PIN must have 4 to 12 digits")
    salt = secrets.token_hex(16)
    db.put(c, "pin", {"salt": salt, "hash": db.pin_hash(str(pin), salt)})


def logged_in(req):
    if hmac.compare_digest(req.headers.get("X-Creozen-Key", ""), req.app["state"]["key"]):
        return True                                            # creozen/cloud.py, which runs on this unit
    return req.app["state"]["sessions"].get(req.cookies.get("creozen", ""), 0) > time.time()


def start_session(app, res):
    token = secrets.token_urlsafe(32)
    app["state"]["sessions"] = {k: v for k, v in app["state"]["sessions"].items() if v > time.time()} | {token: time.time() + OPEN}
    res.set_cookie("creozen", token, httponly=True, samesite="Strict", max_age=OPEN)
    return res


@web.middleware
async def guard(req, handler):
    """Everything that changes something needs the PIN, except saying whether a defect is real or false, and remarks."""
    p = req.path
    if p.startswith("/api/") and req.method not in ("GET", "HEAD"):
        origin = req.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != req.host:
            return bad("not allowed from another page", 403)
        free = p in ("/api/login", "/api/logout", "/api/button", "/api/recordings/start", "/api/recordings/stop") or report.NOTES.fullmatch(p)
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
        h = await asyncio.to_thread(db.pin_hash, pin[:64], saved["salt"])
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


@routes.get("/api/live.ws")
async def live_stream(req):
    """Live pictures through a WebSocket. The page answers after every picture it has shown and only then gets the next one,
    so a slow phone gets fewer pictures but never old ones."""
    origin = req.headers.get("Origin")
    if origin and origin.split("://", 1)[-1] != req.host:
        return bad("not allowed from another page", 403)
    if len(req.app["viewers"]) >= MAX_VIEWERS:
        return bad("too many viewers", 503)
    ws, shown, p = web.WebSocketResponse(heartbeat=15, max_msg_size=1024), None, db.RUN / "live.jpg"
    req.app["viewers"].add(ws)
    try:
        await ws.prepare(req)
        touched = 0
        while not ws.closed:
            if time.time() - touched > 2:
                touched = time.time()
                (db.RUN / "viewer").touch()                    # tells the inspection that somebody is watching
            try:
                at = p.stat().st_mtime_ns
                data = p.read_bytes() if at != shown else None
            except OSError:
                data = None
            if data is None:
                try:                                           # also notices that the page has gone
                    m = await ws.receive(timeout=.04)
                    if m.type != WSMsgType.TEXT:
                        break
                except asyncio.TimeoutError:
                    pass
                continue
            shown = at
            await ws.send_bytes(data)
            if (await ws.receive()).type != WSMsgType.TEXT:
                break
    except ConnectionError:
        pass
    finally:
        req.app["viewers"].discard(ws)
    return ws


async def close_streams(app):
    for ws in list(app["viewers"]):
        await ws.close(code=1001)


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


@routes.post(r"/api/{table:(defects|periods|events)}/{id:\d+}/remark")
async def remark(req):
    v = report.clean_remark((await body(req)).get("remark"))
    if not req.app["db"].execute(f"UPDATE {req.match_info['table']} SET remark=? WHERE id=?", (v, int(req.match_info["id"]))).rowcount:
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


# ---------------------------------------------------------------- recordings of the camera, started and stopped on the page
RECS = db.DATA / "recordings"
REC_MAX = 30 * 60                                          # seconds of running cloth; then it stops by itself


def rec_list():
    RECS.mkdir(parents=True, exist_ok=True)
    return [{"file": f.name, "name": f.stem.split("_", 1)[-1], "size": f.stat().st_size, "time": f.stat().st_mtime}
            for f in sorted(RECS.glob("*.mkv"), reverse=True)]


def rec_view(r):
    if r is None:
        return None
    got = r["done"] + (time.time() - r["since"] if r["proc"] else 0)
    return {"name": r["name"], "started": r["started"], "seconds": got, "paused": r["proc"] is None, "max": REC_MAX}


@routes.get("/api/recordings")
async def recordings(req):
    return web.json_response({"active": rec_view(req.app["state"].get("rec")), "files": rec_list()})


async def rec_piece_stop(r):
    p = r["proc"]
    if p is None:
        return
    r["proc"] = None
    r["done"] += time.time() - r["since"]
    try:
        p.stdin.write(b"q")                                 # ffmpeg closes the file properly
        await p.stdin.drain()
        await asyncio.wait_for(p.wait(), 10)
    except Exception:
        p.kill()


async def rec_loop(app):
    """Records only while the machine runs: pauses when it stops, goes on when it runs again, until Stop is pressed."""
    st = app["state"]
    while st.get("rec"):
        r = st["rec"]
        s = read_json(db.RUN / "status.json") or {}
        running = s.get("state") == "RUNNING" and time.time() - s.get("time", 0) < 15
        if r["proc"] is not None and r["proc"].returncode is not None:      # the camera dropped: a new piece follows
            r["done"] += time.time() - r["since"]
            r["proc"] = None
        if running and r["proc"] is None and r["done"] < REC_MAX:
            piece = r["dir"] / f"{len(r['pieces']):03d}.mkv"
            r["pieces"].append(piece)
            r["proc"] = await asyncio.create_subprocess_exec(
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", r["url"], "-t", str(int(REC_MAX - r["done"]) + 1),
                "-an", "-c:v", "copy", "-y", str(piece), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            r["since"] = time.time()
        elif (not running or r["done"] + time.time() - r["since"] >= REC_MAX) and r["proc"] is not None:
            await rec_piece_stop(r)
        if r["done"] >= REC_MAX and r["proc"] is None:
            await rec_end(st)
            break
        await asyncio.sleep(1)


@routes.post("/api/recordings/start")
async def rec_start(req):
    st, c = req.app["state"], req.app["db"]
    if st.get("rec"):
        return bad("A recording is already running")
    url = db.settings(c)["camera_url"]
    if not url:
        return bad("The camera address is not set")
    if shutil.disk_usage(db.DATA).free < 3e9:
        return bad("Not enough free disk space")
    RECS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = RECS / f".{stamp}"
    d.mkdir()
    st["rec"] = {"name": "recording", "started": time.time(), "url": url, "dir": d, "pieces": [], "proc": None, "since": 0.0, "done": 0.0,
                 "file": RECS / f"{stamp}_recording.mkv"}
    st["rec_task"] = asyncio.create_task(rec_loop(req.app))
    return web.json_response({"ok": True})


async def rec_end(st):
    """Stops and puts the pieces together into one video."""
    r = st.get("rec")
    if not r:
        return
    st["rec"] = None
    await rec_piece_stop(r)
    pieces = [p for p in r["pieces"] if p.exists() and p.stat().st_size > 100_000]
    try:
        if len(pieces) == 1:
            pieces[0].replace(r["file"])
        elif pieces:
            lst = r["dir"] / "list.txt"
            lst.write_text("".join(f"file '{p.name}'\n" for p in pieces))
            p = await asyncio.create_subprocess_exec("ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                                                     "-c", "copy", "-y", str(r["file"]), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await p.wait()
    finally:
        shutil.rmtree(r["dir"], ignore_errors=True)


@routes.post("/api/recordings/stop")
async def rec_stop(req):
    if not req.app["state"].get("rec"):
        return bad("No recording is running")
    await rec_end(req.app["state"])
    return web.json_response({"ok": True})


def rec_file(req):
    f = RECS / req.match_info["file"]
    if f.parent != RECS or f.suffix != ".mkv" or not f.is_file():
        raise web.HTTPNotFound()
    return f


@routes.get(r"/api/recordings/{file}/download")
async def rec_download(req):
    f = rec_file(req)
    return web.FileResponse(f, headers={"Content-Disposition": f'attachment; filename="{f.name}"'})


@routes.delete(r"/api/recordings/{file}")
async def rec_delete(req):
    rec_file(req).unlink()
    return web.json_response({"ok": True})


async def rec_shutdown(app):
    await rec_end(app["state"])



@routes.post("/api/learn")
async def learn(req):
    db.command(req.app["db"], "learn", good_name((await body(req)).get("name")))
    return web.json_response({"ok": True})


@routes.post("/api/learn/{what:(accept|cancel)}")
async def learn_end(req):
    db.command(req.app["db"], "learn_" + req.match_info["what"])
    return web.json_response({"ok": True})


# ---------------------------------------------------------------- daily log
@routes.get("/api/day")
async def day(req):
    return web.json_response(report.day(req.app["db"], req.query))


@routes.get("/api/{sheet:(master|patterns|log)}.csv")
async def sheet(req):
    name, text = report.SHEETS[req.match_info["sheet"]](req.app["db"], req.query)
    return web.Response(text=text, content_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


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
    app["state"] = dict(sessions={}, wrong=0, blocked=0, video=False, task=None, key=secrets.token_hex(32))
    key = db.RUN / "cloud.key"
    key.unlink(missing_ok=True)
    key.touch(mode=0o600)
    key.write_text(app["state"]["key"])
    UPLOADS.mkdir(parents=True, exist_ok=True)
    for f in UPLOADS.iterdir():
        f.unlink(missing_ok=True)
    (db.RUN / "learn_video.json").unlink(missing_ok=True)
    app["viewers"] = set()
    app.on_shutdown.append(close_streams)
    app.on_shutdown.append(rec_shutdown)
    app.add_routes(routes)
    return app


def main():
    web.run_app(make_app(), host=os.environ.get("CREOZEN_HOST", "0.0.0.0"), port=int(os.environ.get("CREOZEN_PORT", "8080")), access_log=None, print=None)


if __name__ == "__main__":
    main()
