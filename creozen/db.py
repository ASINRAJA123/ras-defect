"""Everything that must survive a power cut: one SQLite file plus the picture folders."""
import hashlib
import json
import os
import queue
import sqlite3
import threading
import time
from pathlib import Path

from .settings import DEFAULTS, ITEMS

DATA = Path(os.environ.get("CREOZEN_DATA", Path(__file__).resolve().parent.parent / "data"))
RUN = Path(os.environ.get("CREOZEN_RUN", DATA / "run"))          # live picture and status: kept in memory on the Pi
IMAGES = DATA / "images"
PATTERNS = DATA / "patterns"

TABLES = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS patterns(id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, camera TEXT NOT NULL,
  file TEXT NOT NULL, created REAL NOT NULL, lines INTEGER, row_px REAL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, pattern_id INTEGER, pattern TEXT, kind TEXT, started REAL NOT NULL, ended REAL, rows INTEGER DEFAULT 0,
  not_checked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS defects(id INTEGER PRIMARY KEY, job_id INTEGER, pattern TEXT, kind TEXT NOT NULL, alarm TEXT NOT NULL, ts REAL NOT NULL,
  row INTEGER, row_end INTEGER, place TEXT, strength REAL, folder TEXT, review TEXT DEFAULT '', remark TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS defects_ts ON defects(ts);
CREATE TABLE IF NOT EXISTS periods(id INTEGER PRIMARY KEY, state TEXT NOT NULL, started REAL NOT NULL, ended REAL, remark TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS periods_t ON periods(started);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL NOT NULL, level TEXT NOT NULL, text TEXT NOT NULL, remark TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS commands(id INTEGER PRIMARY KEY, name TEXT NOT NULL, arg TEXT, ts REAL NOT NULL);
"""


def connect():
    for p in (DATA, RUN, IMAGES, PATTERNS):
        p.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DATA / "creozen.db", timeout=20, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")                         # a power cut cannot damage the file
    c.execute("PRAGMA synchronous=NORMAL")
    c.executescript(TABLES)
    for table, name, kind in (("jobs", "matched", "REAL"), ("jobs", "how", "TEXT DEFAULT ''"), *((t, "remark", "TEXT DEFAULT ''") for t in ("defects", "periods", "events"))):
        if name not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:     # added later: older units get them here
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError:
                pass                                             # the other process was faster
    return c


def settings(c):
    s = dict(DEFAULTS)
    for r in c.execute("SELECT key, value FROM settings"):
        if r["key"] in ITEMS:
            s[r["key"]] = json.loads(r["value"])
    return s


def get(c, key, default=None):
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def put(c, key, value):
    c.execute("INSERT INTO settings(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, json.dumps(value)))


def pin_hash(pin, salt):
    return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def say(text):
    """Messages are only a help: a closed window must never stop the inspection."""
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


def event(c, level, text, ts=None):
    c.execute("INSERT INTO events(ts, level, text) VALUES(?,?,?)", (ts or time.time(), level, text))
    say(f"[{level}] {text}")


def command(c, name, arg=None):
    c.execute("INSERT INTO commands(name, arg, ts) VALUES(?,?,?)", (name, json.dumps(arg), time.time()))


_to_disk = queue.SimpleQueue()


def _keep_safe():
    """Puts saved pictures on the disk at once. Without this Linux waits up to 30 s, and a power cut leaves empty files."""
    while True:
        p = _to_disk.get()
        try:
            for q in (p, p.parent) if os.name == "posix" else (p,):
                f = os.open(q, os.O_RDONLY if os.name == "posix" else os.O_RDWR)
                try:
                    os.fsync(f)
                finally:
                    os.close(f)
        except OSError:                                          # deleted in the meantime, or the disk does not allow it
            pass


def write(path, data, safe=False):
    """Replaces a file in one step, so a reader never sees half of it. safe: also against a power cut, without waiting for it."""
    if safe and not any(t.name == "to-disk" for t in threading.enumerate()):
        threading.Thread(target=_keep_safe, name="to-disk", daemon=True).start()
    if _put(path, data):
        if safe:
            _to_disk.put(path)
        return True
    return False


def _put(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:                                  # Windows: somebody is reading it this moment
            time.sleep(.01)
    return False


def add_pattern(c, p):
    """Saves a Pattern; names stay unique."""
    name, n = p.name, 2
    while c.execute("SELECT 1 FROM patterns WHERE name=?", (name,)).fetchone():
        name, n = f"{p.name} ({n})", n + 1
    p.name = name
    cur = c.execute("INSERT INTO patterns(name, kind, camera, file, created, lines, row_px) VALUES(?,?,?,?,?,?,?)",
                    (name, p.kind, p.camera, "", p.created, len(p.lines), p.period))
    file = f"pattern_{cur.lastrowid}.npz"
    write(PATTERNS / file, p.to_bytes())
    c.execute("UPDATE patterns SET file=? WHERE id=?", (file, cur.lastrowid))
    return cur.lastrowid
