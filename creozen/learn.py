"""Learns a new pattern from running cloth, in two steps:
1. geometry: which lines run along the cloth, and do lines cross it (box / vertical / horizontal)?
2. normal cloth: strength of every stitch and the brightness of good cloth, from at least ten rows.
"""
import cv2
import numpy as np

from .engine import DARK, Engine
from .machine import RUNNING
from .pattern import Pattern

BANDS = 12
WIDE = .93             # share of the usual cloth width that must be free, else somebody stands at the side
SAME = 14              # px: measured closer together than this, two lines are the two sides of one stitch
NEAR = 24              # px: so close to a stitch twice as strong, a line is only its shadow or the hem
EDGE_SEEN = .3         # share of pictures with cloth at a place; enough for a grid line of a box pattern
LEANS = np.arange(-.06, .1401, .01)


class LearnError(Exception):
    pass


def _profiles(R):
    """Row-free view of the lines along the cloth, and the mean of every picture row."""
    f = cv2.GaussianBlur(R, (0, 0), .8).astype(np.float32)
    h = np.clip(f - cv2.GaussianBlur(f, (0, 0), 6), -12, 12)
    ok = cv2.erode((R >= DARK).astype(np.uint8), np.ones((9, 9), np.uint8))
    H, W = R.shape
    n = H // BANDS
    P = np.stack([np.clip(np.median(np.where(ok[i * n:i * n + n] > 0, h[i * n:i * n + n], 0), 0), -12, 12) for i in range(BANDS)])
    inner = slice(int(W * .2), int(W * .8))
    rows = np.median(np.where(ok[:, inner] > 0, h[:, inner], 0), 1)
    return P, rows, ok.mean(0), ok[:, inner].mean()


def lines_along(P, H):
    """Undoes the swing and lean of every picture. Returns the typical line profile and the sideways positions."""
    W = P.shape[2]
    yb = (np.arange(BANDS) + .5) * H / BANDS - H / 2
    ix = np.clip(np.round(np.arange(W)[None, None] - LEANS[:, None, None] * yb[None, :, None]), 0, W - 1).astype(int)
    raw = np.stack([P[:, np.arange(BANDS)[:, None], ix[k]].mean(1) for k in range(len(LEANS))], 1)   # picture, lean, x
    S = np.clip(raw, -4, 4)
    sharp = (S ** 2).sum(2)
    i = int(sharp.max(1).argmax())
    T = S[i, int(sharp[i].argmax())].copy()
    r, X, lo, hi = np.arange(-70, 71), np.zeros(len(P)), 72, W - 72
    for _ in range(4):
        A = []
        for i in range(len(P)):
            c = cv2.matchTemplate(S[i][:, lo + r[0]:hi + r[-1]].astype(np.float32), T[None, lo:hi].astype(np.float32), cv2.TM_CCORR_NORMED).T
            j = np.unravel_index(int((c - .0008 * np.abs(r)[:, None]).argmax()), c.shape)
            X[i] = r[j[0]]
            A.append(np.interp(np.arange(W) + X[i], np.arange(W), raw[i, j[1]]))
        full = np.median(A, 0)
        T = np.clip(full, -4, 4)
    mid = float(np.median(X))
    return np.interp(np.arange(W) - mid, np.arange(W), full), X - mid


def steady_cloth(cloth, X):
    """Share of pictures with cloth at each position, after undoing the swing."""
    x = np.arange(cloth.shape[1])
    return np.mean([np.interp(x + d, x, c) for c, d in zip(cloth, X)], 0)


def find_lines(T, cloth, W):
    """Peaks that stand clearly above plain cloth and have cloth on both sides."""
    m = np.abs(T)
    noise = np.median(m[int(W * .2):int(W * .8)]) * 1.5 + .03
    good = cloth > .85
    pk = [x for x in range(24, W - 24) if m[x] == m[x - 3:x + 4].max() and m[x] > max(5 * noise, .35, .1 * m[good].max())
          and good[x - 20] and good[x + 20]]
    out = []
    for x in sorted(pk, key=lambda x: -m[x]):               # every stitch has a dark and a bright side: keep the stronger
        if all(abs(x - v) > 12 for v in out):
            out.append(x)
    return sorted(out)


def even_grid(pk, T, cloth):
    """If most lines are evenly spaced, returns the complete grid up to the edges of the cloth."""
    if len(pk) < 4:
        return None
    best = (0, 0, 0)
    pts = np.array(pk)[:, None]
    for step in np.arange(40, 301, .25):
        d = np.abs((pts - np.arange(0, step, 1.0) + step / 2) % step - step / 2)      # line, offset
        near = d < 5
        hits = near.sum(0) - .02 * (d * near).sum(0) / np.maximum(near.sum(0), 1)
        o = int(hits.argmax())
        if hits[o] > best[0] + 1e-6 or (hits[o] > best[0] - .3 and step > best[1] * 1.8):
            best = (float(hits[o]), step, float(o))
    hit, step, o = best
    # a box grid is always complete, from the edge line on one side to the edge line on the other. The cloth swings,
    # so the edge columns are in view only part of the time: the grid goes wherever the cloth is seen now and then
    inside = np.where(cloth > EDGE_SEEN)[0]
    a, b = inside[0] + 8, inside[-1] - 8
    n = np.arange(np.ceil((a - o) / step), np.floor((b - o) / step) + 1)
    if hit < .6 * len(pk) or len(n) < 3 or hit < .4 * (len(n) - 2):
        return None
    x = o + step * n
    near = np.array([np.arange(int(v) - 6, int(v) + 7) for v in x])
    inner = near[1:-1]
    sign = 1.0 if np.maximum(T[inner], 0).max(1).sum() >= np.maximum(-T[inner], 0).max(1).sum() else -1.0
    q = sign * T[near]
    got = np.where(q.max(1) > .3, near[np.arange(len(x)), q.argmax(1)], x)
    k = np.ones(len(x), bool)
    k[[0, -1]] = False                                     # edge lines often look different
    k &= np.abs(got - x) < 6
    c = np.polyfit(n[k], got[k], 1)
    return np.polyval(c, n), np.full(len(n), sign)


def cross_period(rows, H):
    """Row height from lines that cross the cloth AND move with it. None = no such lines."""
    r = rows - np.median(rows, 0)                          # shadows and bars do not move
    e = np.abs(r[:, 1:-1] * 2 - r[:, :-2] - r[:, 2:]) / 2
    e = np.pad(e, ((0, 0), (1, 1)))
    e[:, :3] = e[:, -3:] = 0
    e = np.minimum(e, 8)
    if np.median(e.max(1)) < .8:
        return None, float(np.median(e.max(1)))
    e = e[np.linspace(0, len(e) - 1, min(len(e), 80)).astype(int)]
    Ps, score = np.arange(36, H * .85, .25), []
    for P in Ps:
        n = int(np.ceil(P))
        ph = (np.arange(H) % P).astype(int)
        F = np.stack([np.bincount(ph, q, n) for q in e]) / np.bincount(ph, minlength=n)
        F = F + .6 * (np.roll(F, 1, 1) + np.roll(F, -1, 1))
        score.append(np.mean(F.max(1)))
    score = np.array(score)
    ok = np.where(score > .66 * score.max())[0]          # the double height always scores a little higher
    first = ok[Ps[ok] < Ps[ok[0]] + 8]
    top = score[first].max()
    P = float(np.mean(Ps[first][score[first] > .97 * top]))
    return (float(round(P)) if abs(P - round(P)) < .4 else P), float(np.median(e.max(1)))


class Learner:
    """Feed it every picture; `progress` runs from 0 to 1. When `pattern` is set, learning is finished."""

    def __init__(self, cam, name, fps=5.0, seconds=120):
        self.cam, self.name, self.fps = cam, name, fps
        self.geometry_s = max(30.0, seconds * .35)
        self.normal_s = max(45.0, seconds * .65)
        self.P, self.rows, self.cloth = [], [], []
        self.used, self.last_t, self.engine, self.pattern = 0.0, None, None, None
        self.step = "Looking for the stitch lines"
        self.strength = 0.0
        self.pattern_draft = None
        self.single = False                                # checked that no stitch was counted twice

    @property
    def progress(self):
        a = min(self.used / self.geometry_s, 1) * .35
        if self.engine:
            a = .35 + .65 * min((self.used - self.t1) / self.normal_s, len(self.engine.kept) / 10, 1)
        return 1.0 if self.pattern else min(a, .99)

    def feed(self, pic, t, state, feed=0.0, frame=None):
        dt = 0 if self.last_t is None else min(t - self.last_t, 1.0)
        self.last_t = t
        if self.pattern or state != RUNNING:               # a stopped machine teaches nothing
            return
        self.used += dt
        if self.engine is None:
            P, r, c, share = _profiles(pic[0])
            if share > .97:                                # nobody in front of the cloth
                self.P.append(P)
                self.rows.append(r)
                self.cloth.append(c)
            if self.used >= self.geometry_s and len(self.P) >= 60:
                self._geometry(t)
            return
        self.engine.process(pic, t, feed, frame)
        if not self.single and len(self.engine.kept) >= 3:
            self.single = self._single(t)
        if self.used - self.t1 >= self.normal_s and len(self.engine.kept) >= 10:
            self._normal()

    def _geometry(self, t):
        H, W = self.cam.H, self.cam.W
        P, rows, seen = np.array(self.P), np.array(self.rows), np.array(self.cloth)
        wide = (seen > .85).sum(1)
        free = wide >= WIDE * np.percentile(wide, 75)
        if free.sum() >= 30:
            P, rows, seen = P[free], rows[free], seen[free]
        pick = np.linspace(0, len(P) - 1, min(len(P), 120)).astype(int)
        T, X = lines_along(P[pick], H)
        cloth = steady_cloth(seen[pick], X)
        period, self.strength = cross_period(rows, H)
        pk = find_lines(T, cloth, W)
        grid = even_grid(pk, T, cloth) if period else None
        if len(pk) < 2 and period is None:
            raise LearnError("No stitch lines were found. Check that the cloth is in view, then learn again.")
        if grid:
            kind, (lines, sign) = "box", grid
        elif len(pk) >= 2:
            kind, lines = "box" if period else "vertical", np.array(pk)
            sign = np.where(T[pk] >= 0, 1.0, -1.0)
        else:
            kind, c = "horizontal", np.where(cloth > .9)[0]
            lines, sign = np.array([c[0] + 12, c[-1] - 12]), np.ones(2)
        lines, sign = lines.astype(np.float32), sign.astype(np.float32)
        swing = (float(np.percentile(X, 1)), float(np.percentile(X, 99)))
        self.pattern_draft = Pattern(self.name, self.cam.id, kind, lines, sign, period or 80.0, swing)
        self.engine = Engine(self.cam, self.pattern_draft, fps=self.fps, learning=True)
        self.t1 = self.used
        self.P = self.rows = self.cloth = None
        self.step = "Learning how good cloth looks"

    def _single(self, t):
        """A stitch has a dark and a bright side. When the cloth leaned while the lines were looked for, both can look like a line
        of their own. Measured on single sections they lie on the same stitch: the weaker one goes. Returns True when all are real."""
        e, p = self.engine, self.pattern_draft
        if p.kind != "vertical":
            return True
        got = [r.stats for _, r in e.kept]
        with np.errstate(all="ignore"):
            at = p.lines + np.nanmedian(np.array([s["lx"] for s in got]), (0, 1, 3))
            power = np.nanmedian(np.array([s["ls"] for s in got]), (0, 1, 3))
        keep = np.ones(len(at), bool)
        for i in range(len(at) - 1):
            weak, strong = sorted((power[i], power[i + 1]))
            if abs(at[i + 1] - at[i]) < SAME or p.lines[i + 1] - p.lines[i] < NEAR and weak < .5 * strong:
                keep[i if power[i] < power[i + 1] else i + 1] = False
        if keep.all():
            return True
        p.lines, p.sign = p.lines[keep], p.sign[keep]
        self.engine = Engine(self.cam, p, fps=self.fps, learning=True)       # measure again with the right lines
        self.t1 = self.used
        return False

    def _normal(self):
        e, p = self.engine, self.pattern_draft
        kept = [r for _, r in e.kept][-24:]
        if e.cross:
            v = np.array([e.pieces(r) for r in kept])
            p.seam_ref = np.nanmedian(v, 0).astype(np.float32)
            if not np.isfinite(p.seam_ref).all():
                raise LearnError("The cloth was covered too often while learning. Please learn again.")
        if e.along:
            with np.errstate(all="ignore"):
                p.line_ref = np.nanmedian(np.array([r.stats["ls"] for r in kept]), (0, 3)).T.astype(np.float32)
                p.line_pos = np.nanmedian(np.array([r.stats["lx"] for r in kept]), (0, 1, 3)).astype(np.float32)
            if not np.isfinite(p.line_ref).all():
                raise LearnError("The edge of the cloth was not visible while learning. Please learn again.")
        p.normal = np.nanmedian(np.array([r.stats["half"] for r in kept]), 0).astype(np.float32)
        p.match = float(e.track.fit)
        self.pattern = p
        self.step = "Finished"

    def checked_rows(self, limits):
        """Cloth that passed while learning is checked afterwards with the new pattern."""
        e = Engine(self.cam, self.pattern, limits, self.fps)
        e.first_row, out = self.engine.first_row, []
        for k, r in self.engine.kept:
            if e.cross:
                out += e._seam(k, r, r.first, True) + e._extra(k, r, r.first)
            out += e.judge(k, r, r.first)
        return out + e._marks(final=True), e.done
