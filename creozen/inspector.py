"""The inspection process: camera in, defects out. Runs on its own; the web page only reads what it saves."""
import argparse
import json
import shutil
import signal
import sys
import time
import traceback
import warnings
from pathlib import Path

import cv2

from . import db
from .camera import Camera
from .draw import Painter, bgr, stamp, tag
from .engine import Engine
from .learn import LearnError, Learner
from .machine import RUNNING, STOPPED, UNKNOWN, Machine
from .pattern import Pattern
from .settings import DEFECTS, limits
from .still import Still
from .video import FFmpegReader, FFmpegWriter

WARM_S = 20                 # seconds of visible cloth after a start or a cut before results are trusted
POOR_FIT = .4               # share of the learned fit below which the cloth does not belong to this pattern
ROWS_MIN = 8.0             # box cloth: strength of the row stitches below which there are no rows
UNSURE_FIT = .7             # below this the other saved patterns are compared, and results wait
WAIT_S = 4.0                # every result waits this long, so that a pattern change is noticed before a false alarm is given
COMPARE_S = 8.0             # seconds of visible cloth for the comparison
SEAM = 8.0                  # how clearly cross stitches must stand out before cloth can be a box pattern
SHORT_CUT = 3.0             # seconds without picture after which the position of the cloth is no longer certain


class Inspector:
    def __init__(self, record=None, stop_at_end=False, video=None, start=None):
        self.video, self.epoch, self.now = video, start or time.time(), 0.0      # a recording keeps its own clock
        self.c = db.connect()
        self.record_path, self.writer, self.stop_at_end = record, None, stop_at_end
        self.quit = False
        self.reader = None
        self.last_cmd = (self.c.execute("SELECT MAX(id) m FROM commands").fetchone()["m"] or 0)
        self.c.execute("UPDATE jobs SET ended=? WHERE ended IS NULL", (self.wall(),))
        self.period = self.job = self.engine = self.pattern = self.pattern_id = None
        self.learner = self.learned = None
        self.learn_error = ""
        self.waiting, self.scouts, self.low_since, self.again, self.connected, self.winner = [], None, None, 0.0, 0.0, None
        self.begin()
        self.recent = []                                   # [(Found, alarm, time)] drawn on the live picture
        self.open = {}                                     # long defects that continue over several rows
        self.ms = 0.0
        self.pictures = 0
        self.began = time.time()
        self.last_clean = 0.0
        self.load()

    # ------------------------------------------------------------ setup
    def load(self):
        self.s = db.settings(self.c)
        self.cam = Camera(self.s["camera_profile"])
        self.machine = Machine(self.cam, self.s["stop_after_s"])
        self.still = Still(self.cam, Path(__file__).resolve().parent.parent)
        self.use(db.get(self.c, "active_pattern"), quiet=True)

    def use(self, pid, quiet=False, since=None):
        """Starts a job with a saved pattern. since: the unit changed the pattern by itself, the cloth changed at that time."""
        self.end_job()
        self.engine = self.pattern = self.pattern_id = None
        r = self.c.execute("SELECT * FROM patterns WHERE id=?", (pid,)).fetchone() if pid else None
        if r is None:
            return
        try:
            p = Pattern.from_bytes((db.PATTERNS / r["file"]).read_bytes())
            if p.camera == self.cam.id:
                Engine(self.cam, p)                        # refuses a file that does not fit
        except (OSError, ValueError) as e:
            self.event("error", f"Pattern '{r['name']}' cannot be opened: {e}")
            return
        if p.camera != self.cam.id:
            self.event("error", f"Pattern '{r['name']}' belongs to another camera position")
            return
        p.name = r["name"]
        self.pattern, self.pattern_id = p, pid
        self.start_job(since)
        self.event("info", f"Checking with pattern '{p.name}'")

    def start_job(self, since=None):
        self.end_job()
        cur = self.c.execute("INSERT INTO jobs(pattern_id, pattern, kind, started, how) VALUES(?,?,?,?,?)",
                             (self.pattern_id, self.pattern.name, self.pattern.kind, since or self.wall(), "by itself" if since else "chosen"))
        self.job = cur.lastrowid
        self.engine = Engine(self.cam, self.pattern, limits(self.s), self.s["fps"])
        self.painter = Painter(self.cam, self.engine)
        self.recent, self.open, self.waiting, self.scouts, self.low_since = [], {}, [], None, None
        self.begin()

    def begin(self):
        """Results wait until the cloth fits the pattern, so a wrong pattern never fills the list with false alarms."""
        self.warm, self.held, self.seen_s, self.bad_s, self.poor_s, self.mismatch = True, [], 0.0, 0.0, 0.0, False
        self.rows_avg = ROWS_MIN * 2                       # box rows: assumed there until the pictures say otherwise

    def fits(self, dt):
        """Call with every picture on which the cloth was visible."""
        e = self.engine
        if e.covered or not self.pattern.match:
            self.seen_s += 0 if e.covered else dt
        else:
            self.seen_s += dt
            # a box pattern needs its rows: vertical cloth has lines at almost the same spacing and would fit it too.
            # Rows signal: box cloth 13 and more, cloth without rows below 4
            self.rows_avg = .9 * getattr(self, "rows_avg", ROWS_MIN * 2) + .1 * e.track.seam
            good = e.track.fit >= POOR_FIT * self.pattern.match and (not e.cross or not e.along or self.rows_avg >= ROWS_MIN)
            poor = e.track.fit < 1.5 * POOR_FIT * self.pattern.match and self.machine.state == RUNNING
            self.poor_s = self.poor_s + dt if poor else 0.0
            self.bad_s = 0.0 if good else self.bad_s + dt
            if self.bad_s > 15 and not self.mismatch:
                self.mismatch, self.held = True, []
                self.event("error", f"The cloth does not match the pattern '{self.pattern.name}'")
            elif self.mismatch and good:
                self.begin()
                self.event("info", "The cloth matches the pattern again")
        if self.warm and self.seen_s >= WARM_S and self.bad_s == 0 and self.low_since is None:
            self.warm = False
            self.save(self.held, self.now)
            self.held = []
            self.c.execute("UPDATE jobs SET matched=? WHERE id=? AND matched IS NULL", (self.wall(), self.job))
            self.event("info", f"Pattern '{self.pattern.name}' matched, inspection is active")

    # ------------------------------------------------------------ another pattern on the machine
    def deliver(self, found, t):
        """Results wait a moment. While the cloth may belong to another pattern they wait until that is clear."""
        self.waiting += [(t, d) for d in found]
        if self.low_since is None:
            self.save([d for w, d in self.waiting if t - w >= WAIT_S], t)
            self.waiting = [(w, d) for w, d in self.waiting if t - w < WAIT_S]

    def compare(self, f, pic, t):
        """When the cloth fits badly, looks whether another saved pattern fits better. Returns True after a change."""
        e = self.engine
        if not self.pattern.match or not self.s["auto_pattern"] or e.covered:
            return False
        if self.scouts is None:
            if e.track.fit >= UNSURE_FIT * self.pattern.match or self.seen_s < 5 or t < self.again:
                return False
            self.low_since, self.scouts, self.winner, cams = t, [], None, {self.cam.id: self.cam}
            for r in self.c.execute("SELECT * FROM patterns WHERE id!=? ORDER BY camera!=?, created DESC LIMIT 6", (self.pattern_id, self.cam.id)).fetchall():
                try:
                    p = Pattern.from_bytes((db.PATTERNS / r["file"]).read_bytes())
                    if p.camera != self.cam.id and self.still.ok and not self.still.moved:
                        continue                           # learned with the camera at another place: cannot be this cloth
                    cam = cams.setdefault(p.camera, None) or Camera(p.camera)
                    cams[p.camera] = cam
                    if p.match and cam.size == self.cam.size:
                        self.scouts.append(dict(id=r["id"], name=r["name"], cam=cam, e=Engine(cam, p), fit=[]))
                except (OSError, ValueError, KeyError):
                    continue
            self.own = []
        pics = {self.cam.id: pic[0]}
        for s in self.scouts:
            if s["cam"].id not in pics:
                pics[s["cam"].id] = s["cam"].straighten(f)[0]
            s["e"].look(pics[s["cam"].id], t)
            if not s["e"].covered:
                fit = s["e"].track.now / s["e"].pat.match
                # its long lines may lie like those of another pattern: a box also needs its cross stitches
                s["fit"].append(fit if not s["e"].cross or s["e"].track.seam > SEAM else 0.0)
        self.own.append(e.track.now / self.pattern.match)
        need = int(COMPARE_S * self.s["fps"])
        if self.scouts and len(self.own) < need:
            return False
        score = lambda v: sum(v[len(v) // 4:]) / max(len(v) - len(v) // 4, 1)      # the first pictures only find the position
        good = [(score(s["fit"]), s) for s in self.scouts if len(s["fit"]) >= .6 * need]
        best, s = max(good, key=lambda v: v[0], default=(0, None))
        own, began = score(self.own), self.low_since
        better = best >= .7 and best > 1.3 * own
        if better and self.winner != s["id"]:              # flat cloth or a person may look like it for a moment: check once more
            self.winner, self.own = s["id"], []
            for x in self.scouts:
                x["fit"] = []
            return False
        self.scouts, self.low_since, self.again = None, None, t + 20
        if not better:
            return False                                   # no better pattern: go on as before
        # the smoothed fit needs a moment to fall, so the cloth changed a little earlier
        changed = self.wall() - (t - began) - WAIT_S
        self.save([d for w, d in self.waiting if w < began - WAIT_S], t)
        self.waiting, self.held = [], []
        job, self.mismatch = self.job, True                # what the old pattern saw on the new cloth does not count
        self.event("info", f"Another cloth: pattern changed by itself from '{self.pattern.name}' to '{s['name']}'")
        db.put(self.c, "active_pattern", s["id"])
        if s["cam"].id != self.cam.id:
            db.put(self.c, "camera_profile", s["cam"].id)
            self.s["camera_profile"], self.cam = s["cam"].id, s["cam"]
            self.machine = Machine(self.cam, self.s["stop_after_s"])
            self.still = Still(self.cam, Path(__file__).resolve().parent.parent)
            self.connected = t
            # the rod was looked for at the wrong place since the change: a "stop" that began then was not seen, take it back
            r = self.c.execute("SELECT * FROM periods WHERE id<? ORDER BY id DESC LIMIT 1", (self.period[0],)).fetchone() if self.period else None
            if r and self.period[1] == STOPPED and self.period[2] >= changed - 5 and r["ended"] >= self.period[2] - 1:
                lost = self.c.execute("SELECT remark FROM periods WHERE id=?", (self.period[0],)).fetchone()["remark"] or ""
                self.c.execute("DELETE FROM periods WHERE id=?", (self.period[0],))
                self.c.execute("UPDATE periods SET ended=?, remark=COALESCE(NULLIF(remark, ''), ?) WHERE id=?", (self.wall(), lost, r["id"]))
                self.period = (r["id"], r["state"], r["started"])
        self.use(s["id"], since=changed)
        self.c.execute("UPDATE jobs SET ended=MAX(started, ?) WHERE id=?", (changed, job))
        return True

    def end_job(self):
        if self.job:
            if self.engine:
                found = [d for _, d in self.waiting] + self.engine.finish(self.now)
                self.waiting, self.low_since = [], None
                self.warm = False if self.bad_s == 0 else self.warm
                self.save(self.held + found, self.now)
                self.count_rows()
            self.c.execute("UPDATE jobs SET ended=? WHERE id=?", (self.wall(), self.job))
            self.job = None

    def wall(self):
        return self.epoch + self.now if self.video else time.time()

    def event(self, level, text):
        db.event(self.c, level, text, self.wall())

    # ------------------------------------------------------------ results
    def save(self, found, t):
        if self.mismatch:
            return
        if self.warm:
            self.held = (self.held + found)[-50:]
            return
        for d in found:
            if not self.s[f"{d.kind}.on"]:
                continue
            alarm = self.s[f"{d.kind}.alarm"]
            self.recent.append((d, alarm, t))
            # the same long mark in the next row is one defect, not a new one
            key = (d.kind, d.place)
            last = self.open.get(key)
            if d.kind in ("open_edge", "heavy_stitch", "no_filling") or (not self.engine.cross and d.kind in ("missing_stitch", "stitch_gap")):
                if last and 0 <= d.row - last[1] <= 2:
                    self.c.execute("UPDATE defects SET row_end=MAX(row_end, ?), strength=MAX(strength, ?) WHERE id=?", (d.row, d.strength, last[0]))
                    self.open[key] = (last[0], d.row)
                    continue
            last = self.open.get("fold")
            if d.kind == "fold" and last and d.row <= last[1] + 1:
                # another part of the same fold or V: one defect, with the picture of its longest part
                long = d.rects[0][2] - d.rects[0][0]
                self.c.execute("UPDATE defects SET row=MIN(row, ?), row_end=MAX(row_end, ?), strength=MAX(strength, ?) WHERE id=?", (d.row, d.row_end, d.strength, last[0]))
                if long > last[2]:
                    self.c.execute("UPDATE defects SET place=? WHERE id=?", (d.place, last[0]))
                    self.pictures_of(d, alarm, last[3], self.wall() - (t - d.t))
                self.open["fold"] = (last[0], max(last[1], d.row_end), max(last[2], long), last[3])
                continue
            wall = self.wall() - (t - d.t)
            cur = self.c.execute("INSERT INTO defects(job_id, pattern, kind, alarm, ts, row, row_end, place, strength, folder) VALUES(?,?,?,?,?,?,?,?,?,'')",
                                 (self.job, self.pattern.name, d.kind, alarm, wall, d.row, max(d.row, d.row_end), d.place, d.strength))
            self.open[key] = (cur.lastrowid, d.row)
            folder = f"{time.strftime('%Y-%m-%d', time.localtime(wall))}/{cur.lastrowid:07d}_{d.kind}"
            if d.kind == "fold":
                self.open["fold"] = (cur.lastrowid, max(d.row, d.row_end), d.rects[0][2] - d.rects[0][0], folder)
            self.pictures_of(d, alarm, folder, wall)
            self.c.execute("UPDATE defects SET folder=? WHERE id=?", (folder, cur.lastrowid))
            db.say(f"{int(t) // 60:02d}:{int(t) % 60:02d} {DEFECTS[d.kind][0]} ({alarm}) {d.row} {d.place} {d.strength:.2f}")

    def pictures_of(self, d, alarm, folder, wall):
        """Full picture with the mark, the clean picture, and a close-up."""
        if d.snap is None:
            return
        yuv, Y, A, _ = d.snap
        clean = bgr(yuv)
        full = clean.copy()
        b = self.painter.defect(full, d, alarm, Y, A)
        p = db.IMAGES / folder
        p.mkdir(parents=True, exist_ok=True)
        if b:
            h, w = clean.shape[:2]
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            side = min(max(b[2] - b[0], (b[3] - b[1]) * 1.6, 150) * 1.25, w)
            hh = min(side / 1.6, h)
            x, y = int(min(max(cx - side / 2, 0), w - side)), int(min(max(cy - hh / 2, 0), h - hh))
            crop = clean[y:y + int(hh), x:x + int(side)].copy()
            crop = cv2.resize(crop, (800, 500), interpolation=cv2.INTER_CUBIC if side < 800 else cv2.INTER_AREA)
        else:
            crop = cv2.resize(clean, (800, 500), interpolation=cv2.INTER_AREA)
        for img in (full, clean):
            stamp(img, wall)
        for name, img in (("marked", full), ("clean", clean), ("close", crop)):
            db.write(p / f"{name}.jpg", cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes(), safe=True)

    def count_rows(self):
        if self.engine.done:
            bad = len(self.engine.done) if self.mismatch else sum(s == "not_checked" for _, s, _, _ in self.engine.done)
            self.c.execute("UPDATE jobs SET rows=rows+?, not_checked=not_checked+? WHERE id=?", (len(self.engine.done), bad, self.job))
            self.engine.done.clear()

    def off_since(self):
        """The time while the unit itself was off is unknown, not stopped: it is stored as "no camera" from the last sign of life."""
        r, now = self.c.execute("SELECT MAX(ended) e FROM periods").fetchone(), self.wall()
        return r["e"] if not self.video and r["e"] and 0 < now - r["e"] < 12 * 3600 else now

    def set_period(self, state, wall):
        """Running / stopped / unknown / no camera, without holes."""
        if self.period and self.period[1] == state:
            self.c.execute("UPDATE periods SET ended=? WHERE id=?", (self.wall(), self.period[0]))
            return
        if self.period:
            start = self.c.execute("SELECT started FROM periods WHERE id=?", (self.period[0],)).fetchone()["started"]
            wall = max(wall, start)
            self.c.execute("UPDATE periods SET ended=? WHERE id=?", (wall, self.period[0]))
        cur = self.c.execute("INSERT INTO periods(state, started, ended) VALUES(?,?,?)", (state, wall, self.wall()))
        self.period = (cur.lastrowid, state, wall)

    # ------------------------------------------------------------ commands from the web page
    def commands(self):
        for r in self.c.execute("SELECT * FROM commands WHERE id>? ORDER BY id", (self.last_cmd,)).fetchall():
            self.last_cmd = r["id"]
            arg = json.loads(r["arg"] or "null")
            if r["name"] == "use":
                self.learner = self.learned = None
                db.put(self.c, "active_pattern", arg)
                self.use(arg)
            elif r["name"] == "learn":
                self.learner, self.learned, self.learn_error = Learner(self.cam, arg, self.s["fps"], self.s["warmup_s"]), None, ""
                self.event("info", f"Learning new pattern '{arg}'")
            elif r["name"] == "learn_cancel":
                self.learner = self.learned = None
                self.learn_error = ""
            elif r["name"] == "learn_accept" and self.learned:
                self.accept()
            elif r["name"] == "settings":
                new = db.settings(self.c)
                if any(new[k] != self.s[k] for k in ("camera_url", "camera_profile", "fps", "decoder")):
                    return "restart"
                self.s = new
                self.machine.stop_after = new["stop_after_s"]
                if self.engine:
                    self.engine.lim = limits(new)
            elif r["name"] == "restart":
                return "restart"
        return None

    def accept(self):
        learner, self.learner = self.learned, None
        self.learned = None
        pid = db.add_pattern(self.c, learner.pattern)
        db.put(self.c, "active_pattern", pid)
        self.use(pid)
        # the cloth that passed while learning is checked now
        found, done = learner.checked_rows(limits(self.s))
        self.warm = False                                  # just learned: it fits for sure
        self.save(found, self.now)
        self.engine.number0 = max((n for n, *_ in done), default=0)
        self.engine.done += done
        self.count_rows()
        self.open = {}
        self.event("info", f"New pattern '{learner.pattern.name}' saved")

    # ------------------------------------------------------------ status and live picture
    def status(self, camera_ok, t, seen=True):
        m = self.machine
        state = m.state if camera_ok else "NO CAMERA"
        L = self.learner or self.learned
        d = dict(time=time.time(), camera=camera_ok, state=state, why=m.why if camera_ok else "",
                 since=self.period[2] if self.period else self.wall(), covered=bool(self.engine and self.engine.covered),
                 pattern=self.pattern.name if self.pattern else None, pattern_id=self.pattern_id, kind=self.pattern.kind if self.pattern else None,
                 warm=bool(self.engine and self.warm), mismatch=bool(self.engine and self.mismatch), doubt=bool(self.engine and self.poor_s > 30), camera_moved=self.still.moved, row=None, job=self.job, ms=round(self.ms, 1), reconnects=self.reader.reconnects if self.reader else 0,
                 pictures=self.pictures, dropped=self.reader.dropped if self.reader else 0, uptime=time.time() - self.began,
                 learn=dict(name=L.name, step=L.step, progress=round(L.progress, 3), done=self.learned is not None,
                            kind=L.pattern.kind if L.pattern else None, lines=len(L.pattern.lines) if L.pattern else None,
                            waiting=self.learned is None and m.state != RUNNING) if L else None, learn_error=self.learn_error)
        if self.engine and self.engine.first_row is not None and self.engine.rows:
            d["row"] = self.engine.number(max(self.engine.rows))
        db.write(db.RUN / "status.json", json.dumps(d).encode())

    def picture(self, yuv, t):
        f = bgr(yuv)
        L = self.learner or self.learned
        if L:
            tag(f, f"LEARNING  {int(100 * L.progress)}%", 780, 540, (1, 72, 255), 1.1)
            if L.pattern_draft is not None:
                for x in L.pattern_draft.lines:
                    e = L.engine
                    p = self.cam.to_camera([tuple(e.track.shape() @ (x, y, 1)) for y in range(2, self.cam.H - 2, 12)] if e else [])
                    cv2.polylines(f, [p.round().astype("int32")], False, (1, 72, 255), 2, cv2.LINE_AA)
            return f
        if self.engine:
            self.recent = [q for q in self.recent if t - q[2] < 45]
            return self.painter.live(f, [(d, a) for d, a, _ in self.recent], self.machine.state, self.pattern.name, self.mismatch)
        tag(f, "NO PATTERN CHOSEN", 780, 540, (1, 72, 255), 1.1)
        return f

    def cleanup(self):
        """Keeps pictures inside the chosen number of days and gigabytes."""
        old = time.strftime("%Y-%m-%d", time.localtime(time.time() - self.s["keep_days"] * 86400))
        for p in sorted(db.IMAGES.iterdir()):
            if p.is_dir() and len(p.name) == 10 and p.name < old:
                shutil.rmtree(p, ignore_errors=True)
        dirs = sorted((q for p in db.IMAGES.iterdir() if p.is_dir() for q in p.iterdir() if q.is_dir()), key=lambda q: (q.parent.name, q.name))
        size = {q: sum(f.stat().st_size for f in q.iterdir()) for q in dirs}
        total, free = sum(size.values()), shutil.disk_usage(db.DATA).free
        for q in dirs:
            if total <= self.s["max_gb"] * 1e9 and free > 1e9:
                break
            shutil.rmtree(q, ignore_errors=True)
            total, free = total - size[q], free + size[q]
        self.c.execute("DELETE FROM events WHERE ts<?", (time.time() - 90 * 86400,))
        self.c.execute("DELETE FROM commands WHERE ts<?", (time.time() - 86400,))
        if free < 1e9:
            self.event("error", "The disk is almost full")

    # ------------------------------------------------------------ main loop
    def run(self):
        while not self.quit:
            if not self.s["camera_url"] and not self.video:
                self.status(False, 0)
                self.set_period("NO CAMERA", self.off_since())
                time.sleep(1)
                if self.commands() == "restart":
                    self.load()
                continue
            if self.loop() != "restart":
                break
            self.end_job()
            self.load()
        self.close()

    def loop(self):
        size = self.cam.size
        self.reader = FFmpegReader(self.video or self.s["camera_url"], size, self.s["fps"], color=True, decoder=self.s["decoder"] or None, ticks=True)
        before = last_live = last_status = None
        last_period = 0.0
        lost = True
        gray_rows = size[1]
        for t, f in self.reader:
            if self.quit:
                break
            if self.commands() == "restart":
                self.reader.close()
                return "restart"
            if f is None:                                  # a heartbeat without a picture
                if before is not None and t - before > SHORT_CUT and not lost:
                    lost = True
                    self.now = t
                    self.cut(t)
                    self.set_period("NO CAMERA", self.wall() - (t - before))
                    self.event("error", "Camera lost, trying to connect again")
                if lost:
                    self.set_period("NO CAMERA", self.wall())
                    self.status(False, t)
                    if self.stop_at_end and before is not None and t - before > 20:
                        break
                continue
            c0 = time.perf_counter()
            self.now = t
            gap = t - before if before is not None else 0
            before = t
            if lost:
                lost, self.connected = False, t
                self.machine = Machine(self.cam, self.s["stop_after_s"])
                self.event("info", "Camera connected" + (f" after {gap:.0f} s" if gap else ""))
            if gap > SHORT_CUT:
                self.cut(t)
            pic = self.cam.straighten(f)
            e = self.learner.engine if self.learner else self.engine
            edges = (int(e.pat.lines[0]), int(e.pat.lines[-1])) if e else self.cam.info["cotton"]
            y = e.track.Y if e and e.cross and not e.covered else None
            if y is not None and (self.mismatch or e.pat.match and e.track.fit < UNSURE_FIT * e.pat.match and t - self.connected > 5):
                y = None                                   # perhaps another cloth: its rows mean nothing, the rod decides
            feed = self.machine.update(f[:gray_rows], pic[0], t, edges, y)
            was = self.still.moved
            if self.still.update(f[:gray_rows], t) != was:
                self.event("info" if was else "error", "The camera is in its place again" if was else "The camera was moved")
            if self.learner:
                try:
                    self.learner.feed(pic, t, self.machine.state, feed, f)
                    if self.learner.pattern:
                        self.learned, self.learner = self.learner, None
                        self.event("info", f"Learning finished: {self.learned.pattern.kind} pattern. Please confirm it on the Patterns page.")
                except LearnError as x:
                    self.learner, self.learn_error = None, str(x)
                    self.event("error", str(x))
            elif self.engine and not self.learned:
                self.deliver(self.engine.process(pic, t, feed, f), t)
                if not self.compare(f, pic, t):
                    self.fits(min(gap, 1.0))
                if not self.warm:
                    self.count_rows()
            m = self.machine
            if m.since is not None and (self.period is None or m.state != self.period[1] or t - last_period >= 1):
                last_period = t
                # the few seconds that the first decision takes belong to that state
                since = self.connected if m.since - self.connected < 10 else m.since
                self.set_period(m.state, self.wall() - (t - since))
            self.pictures += 1
            viewer = db.RUN / "viewer"
            watched = viewer.exists() and time.time() - viewer.stat().st_mtime < 8
            if self.record_path or last_live is None or t - last_live >= (.15 if watched else 5):
                last_live = t
                img = self.picture(f, t)
                stamp(img, self.wall())
                if self.record_path:
                    self.writer = self.writer or FFmpegWriter(self.record_path, size, self.s["fps"])
                    self.writer.write(img)
                small = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_AREA)
                db.write(db.RUN / "live.jpg", cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 72])[1].tobytes())
            if last_status is None or t - last_status >= 1:
                last_status = t
                self.status(True, t)
            if time.time() - self.last_clean > 3600:
                self.last_clean = time.time()
                self.cleanup()
            self.ms += .05 * (1000 * (time.perf_counter() - c0) - self.ms)
        self.reader.close()
        return "end"

    def cut(self, t):
        """No picture for a while: how far the cloth moved is unknown. Saves what was seen and begins to count anew."""
        if self.learner and self.learner.engine and self.learner.engine.track.Y is not None:
            self.learner = Learner(self.cam, self.learner.name, self.s["fps"], self.s["warmup_s"])
        old = self.engine
        if old is None or old.track.Y is None:
            return
        found = [d for _, d in self.waiting] + old.finish(t)
        self.waiting, self.scouts, self.low_since = [], None, None
        if self.bad_s == 0 and not self.mismatch:
            self.warm, self.held, found = False, [], self.held + found
        self.save(found, t)
        count = max([n for n, *_ in old.done], default=old.number0)
        self.count_rows()
        self.engine = Engine(self.cam, self.pattern, limits(self.s), self.s["fps"])
        self.engine.recent, self.engine.number0 = old.recent, count
        self.painter.e, self.open, self.recent = self.engine, {}, []
        self.begin()

    def close(self):
        self.end_job()
        if self.period:
            self.c.execute("UPDATE periods SET ended=? WHERE id=?", (self.wall(), self.period[0]))
        if self.writer:
            self.writer.close()
        if self.reader:
            self.reader.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--record", help="also write the marked live picture to this video (for tests)")
    p.add_argument("--video", help="check this recording as fast as possible instead of the camera")
    p.add_argument("--start", help='when the recording began, like "2026-12-15 18:03:53"')
    p.add_argument("--stop-at-end", action="store_true", help="finish when the camera stays away for 20 s (for tests)")
    a = p.parse_args()
    cv2.setNumThreads(2)
    warnings.filterwarnings("ignore", "(All-NaN|Mean of empty)", RuntimeWarning)
    start = time.mktime(time.strptime(a.start, "%Y-%m-%d %H:%M:%S")) if a.start else None
    i = Inspector(a.record, a.stop_at_end, a.video, start)

    def stop(*_):
        i.quit = True
        if i.reader:
            i.reader._stop.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)
    try:
        i.run()
    except Exception:
        traceback.print_exc()
        db.event(i.c, "error", "The inspection stopped because of an internal error and starts again: " + traceback.format_exc().strip().splitlines()[-1][:200])
        try:
            i.close()
        finally:
            sys.exit(1)


if __name__ == "__main__":
    main()
