"""Keeps an online copy in MongoDB and carries out orders from the online page. Runs only when MONGODB_URI is set (/etc/creozen.env).
The unit never waits for it: without internet the inspection goes on, and the missing results are sent later."""
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request

import cv2
import numpy as np
from pymongo import MongoClient, ReplaceOne

from . import db
from .report import NOTES, may_order

HOME = f"http://127.0.0.1:{os.environ.get('CREOZEN_PORT', '8080')}"
TABLES = {"jobs": 5, "periods": 5, "defects": 300, "events": 100}      # the newest rows are compared at every round, all of them now and then
MAX_PICTURES = 3000                                                    # defects with pictures online, about 300 MB


def local(method, path, data=None, raw=False):
    """Asks the unit's own web server, so an online order passes the same checks as one made at the unit."""
    r = urllib.request.Request(HOME + path, method=method, data=None if data is None else json.dumps(data).encode(),
                               headers={"X-Creozen-Key": (db.RUN / "cloud.key").read_text(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as a:
            b = a.read()
            return a.status, b if raw else json.loads(b)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def sign(key, method, path, text, at):
    return hmac.new(key.encode(), f"{method}\n{path}\n{text}\n{at}".encode(), hashlib.sha256).hexdigest()


def small(path, width, quality):
    p = cv2.imread(str(path))
    if p is None:
        return None
    if p.shape[1] > width:
        p = cv2.resize(p, (width, round(p.shape[0] * width / p.shape[1])), interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", p, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()


class Cloud:
    def __init__(self):
        self.c = db.connect()
        self.key = os.environ["CREOZEN_KEY"]
        self.m = MongoClient(os.environ["MONGODB_URI"], serverSelectionTimeoutMS=10000, socketTimeoutMS=30000, maxPoolSize=4)[os.environ.get("MONGODB_DB", "creozen")]
        self.sent, self.docs, self.have, self.full, self.watcher = {}, {}, None, 0.0, None

    def rows(self):
        """Sends new and changed rows."""
        full = time.time() - self.full > 600
        for table, n in TABLES.items():
            ops, new = [], {}
            for r in self.c.execute(f"SELECT * FROM {table} ORDER BY id DESC" + ("" if full else f" LIMIT {n}")):
                d = dict(r)
                d["_id"] = d.pop("id")
                h = hash(json.dumps(d, sort_keys=True))
                if self.sent.get((table, d["_id"])) != h:
                    ops.append(ReplaceOne({"_id": d["_id"]}, d, upsert=True))
                    new[table, d["_id"]] = h
            if ops:
                self.m[table].bulk_write(ops, ordered=False)
                self.sent |= new                               # only after it really arrived
        if full:
            self.full = time.time()

    def pictures(self):
        if self.have is None:
            self.have = {d["_id"] for d in self.m.pictures.find({}, {"_id": 1})}
        left = 4                                               # a few per round, the newest first
        for r in self.c.execute("SELECT id, ts, folder FROM defects WHERE folder!='' ORDER BY id DESC LIMIT ?", (MAX_PICTURES,)).fetchall():
            if r["id"] in self.have:
                continue
            p = db.IMAGES / r["folder"]
            marked, close = small(p / "marked.jpg", 1280, 60), small(p / "close.jpg", 480, 70)
            if marked and close:
                self.m.pictures.replace_one({"_id": r["id"]}, {"_id": r["id"], "ts": r["ts"], "marked": marked, "close": close}, upsert=True)
            elif time.time() - r["ts"] < 60:
                continue                                       # still being written
            self.have.add(r["id"])
            left -= 1
            if not left:
                break
        if len(self.have) > MAX_PICTURES + 50:
            old = [d["_id"] for d in self.m.pictures.find({}, {"_id": 1}).sort("_id", 1).limit(len(self.have) - MAX_PICTURES)]
            self.m.pictures.delete_many({"_id": {"$in": old}})
            self.have = None

    def state(self, name, value, always=False):
        text = json.dumps(value, sort_keys=True)
        if always or self.docs.get(name) != text:
            self.m.state.replace_one({"_id": name}, {"_id": name, "at": time.time(), "json": text}, upsert=True)
            self.docs[name] = text

    def pages(self):
        self.state("pin", db.get(self.c, "pin"))               # salt and hash only: the online page asks for the same PIN
        for name in ("patterns", "settings", "system"):
            code, d = local("GET", f"/api/{name}")
            if code == 200:
                self.state(name, d)

    def orders(self):
        """Carries out what was ordered online. An order without the right signature or an old one is not done."""
        for o in list(self.m.orders.find({"answer": None}).sort("at", 1).limit(20)):
            method, path, text, at = (str(o.get(k, "")) for k in ("method", "path", "text", "at"))
            late = bool(NOTES.fullmatch(path))                 # real or false and remarks may come late, everything else only at once
            try:
                fresh = time.time() - float(at) < (30 * 86400 if late else 60)
            except ValueError:
                fresh = False
            if not hmac.compare_digest(sign(self.key, method, path, text, at), str(o.get("sign", ""))) or not may_order(method, path):
                code, d = 403, {"error": "not allowed"}
            elif not fresh:
                code, d = 408, {"error": "The unit was not connected, the order is too old"}
            else:
                code, d = local(method, path, json.loads(text or "null"))
                self.full = 0.0 if late else self.full
            if code < 300 and not late:
                time.sleep(1.2)                                # the inspection reads its orders between two pictures
                self.pages()
            self.m.orders.update_one({"_id": o["_id"]}, {"$set": {"answer": {"code": code, "json": json.dumps(d)}}})
            if not late:
                db.event(self.c, "info", f"Online order: {method} {path} ({'done' if code < 300 else 'refused'})")

    def live(self):
        """One small picture per second, only while somebody looks at the online page. Each one replaces the last, nothing is kept."""
        seen = last = None
        asked = 0.0
        while True:
            now = time.monotonic()
            try:
                if now - asked > 4:
                    asked, seen = now, self.m.state.find_one({"_id": "viewer"})
                if seen and time.time() - seen["at"] < 20:
                    code, b = local("GET", "/api/live.jpg", raw=True)
                    if code == 200 and b != last:
                        last, p = b, cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
                        p = cv2.resize(p, (960, 540), interpolation=cv2.INTER_AREA)
                        jpg = cv2.imencode(".jpg", p, [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes()
                        self.m.state.replace_one({"_id": "live"}, {"_id": "live", "at": time.time(), "jpg": jpg}, upsert=True)
            except Exception as e:                             # no internet: the results are more important, try again later
                db.say(f"[cloud] live picture: {type(e).__name__}")
                time.sleep(10)
            time.sleep(max(.1, 1 - (time.monotonic() - now)))

    def run(self):
        if self.watcher is None:
            self.watcher = threading.Thread(target=self.live, daemon=True)
            self.watcher.start()
        for table, key in (("defects", "ts"), ("periods", "started"), ("jobs", "started"), ("events", "ts")):
            self.m[table].create_index(key)
        self.m.orders.create_index("day", expireAfterSeconds=31 * 86400)
        slow = 0.0
        while True:
            now = time.monotonic()
            self.orders()
            code, s = local("GET", "/api/status")
            if code == 200:
                self.state("status", s, always=True)
            code, d = local("GET", "/api/recordings")             # small; the record button online follows it closely
            if code == 200:
                self.state("recordings", d)
            self.rows()
            if now - slow > 15:
                slow = now
                self.pages()
            self.pictures()
            time.sleep(max(.2, 2 - (time.monotonic() - now)))


def main():
    wait, cloud = 5, None
    while True:
        began = time.monotonic()
        try:
            cloud = cloud or Cloud()
            cloud.run()
        except Exception as e:                                 # no internet, no database: try again later
            db.say(f"[cloud] {type(e).__name__}, next try in {wait} s")       # only the type: the text may hold the address
        wait = 5 if time.monotonic() - began > 60 else min(wait * 2, 120)
        time.sleep(wait)


if __name__ == "__main__":
    main()
