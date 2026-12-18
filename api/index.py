"""The online page's server on Vercel: shows the copy in MongoDB and passes orders to the unit (creozen/cloud.py carries them out).
Needs MONGODB_URI, CREOZEN_KEY (the same as on the unit) and CREOZEN_ONLINE_PASSWORD in the Vercel settings."""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

os.environ["TZ"] = os.environ.get("CREOZEN_ZONE", "IST-5:30")           # clock of the factory
if hasattr(time, "tzset"):
    time.tzset()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pymongo import MongoClient

from creozen import db, report

KEY, PASSWORD = os.environ.get("CREOZEN_KEY", ""), os.environ.get("CREOZEN_ONLINE_PASSWORD", "")
KEEP = 7 * 86400
OPEN = 30 * 60                                                          # s: after this the settings are locked again
HIDDEN = "********"
_m, _seen = None, 0.0


def mongo():
    global _m
    if _m is None:
        _m = MongoClient(os.environ["MONGODB_URI"], serverSelectionTimeoutMS=8000, maxPoolSize=3)[os.environ.get("MONGODB_DB", "creozen")]
    return _m


class Answer(Exception):
    def __init__(self, code, body, kind="application/json", **head):
        self.code, self.kind, self.head = code, kind, head
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode() if kind == "application/json" else body.encode()


def seal(text):
    return hmac.new((KEY + PASSWORD).encode(), text.encode(), hashlib.sha256).hexdigest()


def state(name):
    d = mongo().state.find_one({"_id": name})
    return (json.loads(d["json"]), d["at"]) if d else (None, 0)


# ---------------------------------------------------------------- the same calculations as on the unit, on a small copy in memory
def fill(c, table, docs):
    for d in docs:
        d = {("id" if k == "_id" else k): v for k, v in d.items()}
        c.execute(f"INSERT OR REPLACE INTO {table}({', '.join(d)}) VALUES({', '.join('?' * len(d))})", list(d.values()))


def copy(q):
    m = mongo()
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.row_factory = sqlite3.Row
    c.executescript(db.TABLES)
    c.execute("ALTER TABLE jobs ADD COLUMN matched REAL")
    c.execute("ALTER TABLE jobs ADD COLUMN how TEXT DEFAULT ''")
    for k, v in ((state("settings")[0] or {}).get("values") or {}).items():
        db.put(c, k, v)
    fill(c, "periods", m.periods.find().sort("started", -1).limit(3000))
    a, b = report.chosen_days(c, q)[2:]
    over = {"started": {"$lt": b}, "$or": [{"ended": None}, {"ended": {"$gt": a}}]}
    fill(c, "periods", m.periods.find(over))
    fill(c, "jobs", m.jobs.find(over))
    fill(c, "events", m.events.find({"ts": {"$gte": a, "$lt": b}}))
    docs = list(m.defects.find({"ts": {"$gte": a, "$lt": b}}))
    have = {d["_id"] for d in m.pictures.find({"_id": {"$in": [d["_id"] for d in docs]}}, {"_id": 1})}
    for d in docs:
        d["folder"] = "online" if d["_id"] in have else ""
    fill(c, "defects", docs)
    return c


report.has_picture = bool


# ---------------------------------------------------------------- login
def limited(m, door, right, wrong):
    """After 5 wrong tries in a row everybody waits a minute."""
    w = m.state.find_one({"_id": door}) or {}
    if w.get("until", 0) > time.time():
        raise Answer(429, {"error": f"Too many wrong tries. Wait {w['until'] - time.time():.0f} seconds."})
    if not right():
        n = w.get("wrong", 0) + 1
        m.state.replace_one({"_id": door}, {"_id": door, "wrong": n, "until": time.time() + 60 if n % 5 == 0 else 0}, upsert=True)
        raise Answer(403, {"error": wrong})
    m.state.delete_one({"_id": door})


def login(m, password):
    limited(m, "login", lambda: bool(PASSWORD) and hmac.compare_digest(hashlib.sha256(password.encode()).digest(), hashlib.sha256(PASSWORD.encode()).digest()), "Wrong password")
    raise Answer(200, {"ok": True}, **ticket())


def ticket():
    end = str(int(time.time()) + KEEP)
    return {"Set-Cookie": f"creozen={end}.{seal(end)}; Path=/; Max-Age={KEEP}; HttpOnly; Secure; SameSite=Strict"}


def renewed(cookie):
    """A screen that is always in use stays logged in: once a day it gets a new ticket."""
    end = SimpleCookie(cookie)["creozen"].value.split(".")[0]
    return ticket() if float(end) - time.time() < KEEP - 86400 else {}


def logged_in(cookie):
    try:
        end, mark = SimpleCookie(cookie or "")["creozen"].value.split(".")
        return bool(KEY and PASSWORD) and hmac.compare_digest(mark, seal(end)) and float(end) > time.time()
    except (KeyError, ValueError):
        return False


def unlock(m, pin):
    """Settings and patterns also need the PIN of the unit. A new PIN closes all open doors, because its hash is in the seal."""
    saved = state("pin")[0]
    if not saved:
        raise Answer(403, {"error": "No PIN is set yet. Choose it first on the Settings page of the unit in the factory."})
    limited(m, "unlock", lambda: hmac.compare_digest(db.pin_hash(pin, saved["salt"]), saved["hash"]), "Wrong PIN")
    end = str(int(time.time()) + OPEN)
    raise Answer(200, {"ok": True}, **{"Set-Cookie": f"creozen_open={end}.{seal('open' + end + saved['hash'])}; Path=/; Max-Age={OPEN}; HttpOnly; Secure; SameSite=Strict"})


def unlocked(cookie, saved):
    try:
        end, mark = SimpleCookie(cookie or "")["creozen_open"].value.split(".")
        return bool(saved) and hmac.compare_digest(mark, seal("open" + end + saved["hash"])) and float(end) > time.time()
    except (KeyError, ValueError):
        return False


# ---------------------------------------------------------------- orders to the unit
def order(m, method, path, data):
    if not report.may_order(method, path):
        raise Answer(400, {"error": "This works only on the page of the unit in the factory"})
    if path == "/api/settings" and isinstance(data, dict) and data.get("camera_url", HIDDEN) != HIDDEN:
        raise Answer(400, {"error": "The camera address can be changed only in the factory"})
    r = report.NOTES.fullmatch(path)
    if r:
        table, i, field = (x for x in r.groups() if x)
        v = data.get(field) if isinstance(data, dict) else None
        if field == "remark":
            v = report.clean_remark(v)
        elif v not in ("real", "false", ""):
            raise Answer(400, {"error": "real, false or empty is needed"})
        if not m[table].update_one({"_id": int(i)}, {"$set": {field: v}}).matched_count:
            raise Answer(404, {"error": "not found"})
    elif time.time() - state("status")[1] > 40:
        raise Answer(503, {"error": "The unit in the factory is not connected now"})
    text, at = json.dumps(data), repr(time.time())
    mark = hmac.new(KEY.encode(), f"{method}\n{path}\n{text}\n{at}".encode(), hashlib.sha256).hexdigest()
    i = m.orders.insert_one({"method": method, "path": path, "text": text, "at": at, "sign": mark, "answer": None, "day": datetime.now(timezone.utc)}).inserted_id
    if r:
        raise Answer(200, {"ok": True})                        # saved online; the unit takes it over when it is connected
    for _ in range(24):
        time.sleep(.5)
        a = (m.orders.find_one({"_id": i}) or {}).get("answer")
        if a:
            raise Answer(a["code"], json.loads(a["json"]))
    raise Answer(504, {"error": "The unit did not answer in time. Please look whether the change was made."})


def answer(method, path, q, data, cookie):
    global _seen
    inside = logged_in(cookie)
    if path == "/api/session":
        saved = state("pin")[0] if inside else None
        raise Answer(200, {"online": True, "inside": inside, "pin_set": bool(saved), "open": inside})                    # settings lock left out for now: logged in = open
    m = mongo()
    if path == "/api/login" and method == "POST":
        login(m, str((data or {}).get("pin", ""))[:200])
    if path == "/api/logout" and method == "POST":
        raise Answer(200, {"ok": True}, **{"Set-Cookie": "creozen=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"})
    if not inside:
        raise Answer(401, {"error": "Please log in first"})
    if path == "/api/unlock" and method == "POST":
        unlock(m, str((data or {}).get("pin", ""))[:64])
    if path == "/api/lock" and method == "POST":
        raise Answer(200, {"ok": True}, **{"Set-Cookie": "creozen_open=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"})
    if method != "GET":
        order(m, method, path, data)
    if path == "/api/status":
        s, at = state("status")
        s = s or {"state": "OFFLINE", "camera": False, "camera_set": True}
        if time.time() - at > 40:
            s |= {"state": "OFFLINE", "alive": False, "offline_since": at, "learn": None, "stop_warning": False}
        else:
            s["now"] += time.time() - at
        raise Answer(200, s, **renewed(cookie))
    if path == "/api/live.jpg":
        if time.time() - _seen > 5:                            # tells the unit that somebody is watching
            _seen = time.time()
            m.state.replace_one({"_id": "viewer"}, {"_id": "viewer", "at": _seen}, upsert=True)
        d = m.state.find_one({"_id": "live"})
        if not d:
            raise Answer(404, {"error": "no picture yet"})
        raise Answer(200, bytes(d["jpg"]), "image/jpeg")
    r = re.fullmatch(r"/images/(\d+)/(marked|close)\.jpg", path)
    if r:
        d = m.pictures.find_one({"_id": int(r[1])}, {r[2]: 1})
        if not d:
            raise Answer(404, {"error": "no picture"})
        raise Answer(200, bytes(d[r[2]]), "image/jpeg", **{"Cache-Control": "private, max-age=86400"})
    if path in ("/api/patterns", "/api/settings", "/api/system", "/api/recordings"):
        d, _ = state(path[5:])
        raise Answer(200, d) if d is not None else Answer(503, {"error": "The unit did not send this yet"})
    if path == "/api/day":
        raise Answer(200, report.day(copy(q), q))
    r = re.fullmatch(r"/api/(master|patterns|log)\.csv", path)
    if r:
        name, text = report.SHEETS[r[1]](copy(q), q)
        raise Answer(200, text, "text/csv; charset=utf-8", **{"Content-Disposition": f'attachment; filename="{name}"'})
    raise Answer(404, {"error": "This works only on the page of the unit in the factory"})


class handler(BaseHTTPRequestHandler):
    def work(self):
        u = urlsplit(self.path)
        q = dict(parse_qsl(u.query))
        path = q.pop("__p", u.path)
        try:
            origin = self.headers.get("Origin")
            if self.command != "GET" and origin and urlsplit(origin).netloc != self.headers.get("Host"):
                raise Answer(403, {"error": "not allowed from another page"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise Answer(413, {"error": "too large"})
            try:
                data = json.loads(self.rfile.read(n)) if n else None
            except ValueError:
                raise Answer(400, {"error": "JSON is needed"})
            answer(self.command, path, q, data, self.headers.get("Cookie"))
        except Answer as a:
            r = a
        except ValueError as e:
            r = Answer(400, {"error": str(e)})
        except Exception as e:
            print(type(e).__name__, path)                      # the text may hold the database address
            r = Answer(503, {"error": "The online database does not answer"})
        self.send_response(r.code)
        for k, v in ({"Content-Type": r.kind, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Length": str(len(r.body))} | r.head).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(r.body)

    do_GET = do_POST = do_PUT = do_DELETE = work

    def log_message(self, *_):
        pass
