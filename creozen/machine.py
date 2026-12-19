"""Is the machine running? Watches the black rod, the white bars and the cotton on both sides of the cloth."""
from collections import deque

import cv2
import numpy as np

RUNNING, STOPPED, UNKNOWN = "RUNNING", "STOPPED", "UNKNOWN"
START_S = 5.0          # seconds of steady movement before a standing machine counts as running
START_SHARE = .7       # share of those pictures that must show movement


class Patch:
    """One area of the camera picture that changes only while the machine turns."""

    def __init__(self, limit):
        self.limit, self.ref, self.hidden_since, self.value, self.hidden = limit, None, None, 0.0, False

    def covered(self, soft, t):
        """A person in front changes the whole area, not only the threads on it."""
        soft = cv2.GaussianBlur(soft, (0, 0), 5)
        if self.ref is None:
            self.ref = soft
        away = (np.abs(soft - self.ref) > 22).mean() > .25
        if not away:
            self.ref = .98 * self.ref + .02 * soft
            self.hidden_since = None
        elif self.hidden_since is None:
            self.hidden_since = t
        elif t - self.hidden_since > 90:                   # the light changed for good
            self.ref, self.hidden_since, away = soft, None, False
        self.hidden = away
        return away


class Machine:
    def __init__(self, cam, stop_after=10.0):
        self.cam, self.stop_after = cam, stop_after
        self.rods = [(r["box"], Patch(r["limit"])) for r in cam.info["rod"]]
        self.bars = []
        for b in cam.info["bars"]:
            x = np.arange(*b["x"], dtype=np.float32)
            top, low = (np.polyval(np.polyfit(*np.array(b[k], float).T, 2), x) for k in ("top", "bottom"))
            r = np.linspace(.2, .8, 36)[:, None]
            m = cv2.convertMaps(np.tile(x, (36, 1)).astype(np.float32), (top * (1 - r) + low * r).astype(np.float32), cv2.CV_16SC2)
            self.bars.append((m, Patch(b["limit"])))
        self.past = deque()
        self.votes = deque()
        self.start_votes = deque()
        self.rod_move = False
        self.speeds = deque()
        self.speed = 22.0                                  # straightened pixels per second, updated all the time
        self.last_move = self.last_seen = None
        self.state, self.since, self.t = UNKNOWN, None, None
        self.row_y = deque()
        self.why = ""

    def _cotton(self, R, edges):
        out = []
        for a, b in ((0, edges[0] - 4), (edges[1] + 8, self.cam.W)):
            if b - a < 25:
                continue
            e = np.maximum(R[:, max(a, b - 90) if a == 0 else a:b if a == 0 else min(b, a + 90)], 100).astype(np.float32)
            out.append(cv2.GaussianBlur(e, (0, 0), 1) - cv2.GaussianBlur(e, (0, 0), 6))
        return out

    def update(self, gray, R, t, edges, row_y=None):
        """row_y: position of the rows when the pattern has them and they are visible.
        Returns how far the cloth moved since the last picture."""
        dt = 0.0 if self.t is None else t - self.t
        self.t = t
        now = dict(t=t, rods=[], bars=[], cotton=self._cotton(R, edges))
        for (x0, y0, x1, y1), _ in self.rods:
            now["rods"].append(cv2.GaussianBlur(gray[y0:y1, x0:x1], (0, 0), 1).astype(np.float32))
        for m, _ in self.bars:
            s = cv2.remap(gray, *m, cv2.INTER_LINEAR).astype(np.float32)
            now["bars"].append((s, (cv2.GaussianBlur(s, (0, 0), 1) - cv2.GaussianBlur(s, (0, 0), 5))[3:-3, 10:-10]))
        while len(self.past) > 1 and t - self.past[1]["t"] >= .95:
            self.past.popleft()
        old = self.past[0] if self.past and .7 <= t - self.past[0]["t"] <= 2.5 else None
        self.past.append(now)
        if len(self.past) > 12:
            self.past.popleft()
        hid_r = [p.covered(a, t) for a, (_, p) in zip(now["rods"], self.rods)]
        hid_b = [p.covered(a, t) for (a, _), (_, p) in zip(now["bars"], self.bars)]
        if old is None:
            return 0.0

        seen, move, why = False, False, []
        for a, b, (_, p) in zip(now["rods"], old["rods"], self.rods):
            p.value = float(np.abs(a - b).mean())
        for (_, a), (_, b), (_, p) in zip(now["bars"], old["bars"], self.bars):
            d = np.abs(a - b).ravel()
            p.value = float(np.partition(d, -200)[-200:].mean())
        self.rod_move = False
        if self.rods and not any(hid_r):
            seen = True
            if all(p.value >= p.limit for _, p in self.rods):
                move = self.rod_move = True
                why.append("rod")
        elif len(self.bars) > 1 and not any(hid_b):        # rod hidden: the white bars decide together
            seen = True
            if all(p.value >= p.limit for _, p in self.bars):
                move = True
                why.append("bars")
        sides = self._feed(now["cotton"], old["cotton"], t - old["t"])
        if any(s is not None for s in sides):
            seen = True
            good = [s for s in sides if s]
            # the rod decides whenever it can be seen; the cotton is asked only when a person hides the rod,
            # because a hand can move the cotton while the machine stands still
            if good and not (self.rods and not any(hid_r)) and (len(good) == 2 or self.state != STOPPED):
                move = True
                why.append("cotton")
            if move:
                self.speeds += [(t, s) for s in good]
        while self.speeds and (t - self.speeds[0][0] > 60 or len(self.speeds) > 120):
            self.speeds.popleft()
        if len(self.speeds) >= 8:
            self.speed = float(np.median([s for _, s in self.speeds]))
        if row_y is not None:                              # rows decide first: nothing is clearer than the cloth itself
            self.row_y.append((t, row_y))
            while t - self.row_y[0][0] > 2.2:
                self.row_y.popleft()
            step = np.diff([y for _, y in self.row_y])
            # cloth moves on in many small steps; one jump is only a person in front of it
            seen, move = True, step.sum() >= 3 and (step >= 1).sum() >= 3 and step.max() <= .6 * step.sum()
            why = ["rows"] if move else []
        else:
            self.row_y.clear()
        self.why = " + ".join(why)
        self._decide(t, seen, move)
        return self.speed * dt if move or (self.state == RUNNING and t - self.last_move < 1.5) else 0.0

    def _feed(self, now, old, dt):
        """Speed seen in each side's cotton: a number, 0 = clearly still, None = cannot tell."""
        out = []
        reach = int(min(70 * dt, 90))
        for a, b in zip(now, old):
            if a.shape != b.shape or a.std() < 1.0:
                out.append(None)
                continue
            c = cv2.matchTemplate(a, b[:a.shape[0] - reach], cv2.TM_CCOEFF_NORMED)[:, 0]
            j = int(c.argmax())
            if c[j] < .55:
                out.append(None)
            elif j >= 4 and c[j] - c[0] > .08:             # a straight edge looks the same when it moves: no vote
                out.append(j / dt)
            elif j <= 1 and c[0] - c[min(12, len(c) - 1)] > .25:
                out.append(0.0)
            else:
                out.append(None)
        return out

    def _decide(self, t, seen, move):
        self.votes.append((t, seen, move))
        while t - self.votes[0][0] > 2.5:
            self.votes.popleft()
        v = [m for _, s, m in self.votes if s]
        if self.last_move is None:
            self.last_move = self.last_seen = t
        if seen:
            self.last_seen = t
        moving = len(v) >= 3 and sum(v) >= .5 * len(v)     # one flash of movement is not enough
        if moving:
            self.last_move = t
        # stopped -> running only after steady movement: a person walking past moves the rod area for a moment only
        # only the rods can start a run: a person moves one rod area, the white bars and the cotton, never both rods together
        self.start_votes.append((t, seen, self.rod_move))
        while t - self.start_votes[0][0] > START_S:
            self.start_votes.popleft()
        sv = [m for _, s, m in self.start_votes if s]
        steady = len(sv) >= 3 and t - self.start_votes[0][0] >= .8 * START_S and sum(sv) >= START_SHARE * len(sv)
        old = self.state
        if t - self.last_seen >= self.stop_after:
            self.state = UNKNOWN
        elif t - self.last_move >= self.stop_after:
            self.state = STOPPED
        elif moving and (old == RUNNING or steady):
            self.state = RUNNING
        if self.state != old:
            # a stop began when the last movement was seen, not when it was noticed; a run when the steady movement began
            first = next((tt for tt, s_, m in self.start_votes if s_ and m), t)
            self.since = self.last_move if self.state == STOPPED else self.last_seen if self.state == UNKNOWN else first
