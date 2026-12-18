"""Checks the cloth row by row.

A box pattern has real rows (between two cross seams). A pattern with only vertical lines is cut into sections
of fixed length, which are treated the same way. Every row keeps four separate pictures of itself, one for each
height in the view, because a real mark must be there at 75 % of the heights.
"""
from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

from .track import Tracker

ZONES = 4
ROWS_KEPT = 8       # rows of unrolled cloth in which a long mark is put together
EDGE_NEAR = 60         # px from the usual edge of the cloth: so near, the outermost stitch line is the edge stitch
M = 12              # extra pixels kept above and below each row
EDGE_COTTON = 30       # px inside the outer lines of a box pattern where loose cotton is not judged as a spot or wrinkle
EDGE_KEEP = 44         # px of cloth kept beyond the outer stitch lines of a box pattern
DARK = 85           # cloth is always brighter; darker = person or object


@dataclass
class Limits:
    missing_ratio: float = .35      # box seam weaker than this share of normal = missing
    gap_ratio: float = .22          # same for one piece of it
    line_ratio: float = .25         # same for the lines along the cloth
    line_pieces: int = 2            # weak 20 px pieces in a row
    extra_contrast: float = 2.0
    extra_length: float = .28       # share of the cloth width
    heavy_ratio: float = 2.2
    mark_dark: float = 3.5          # % darker than normal cloth
    mark_low: float = .63           # the weak ends of a mark may be this much weaker
    mark_area: int = 60             # half-size pixels that must be that dark
    fold_width: float = .25         # longer than this share of the width = fold / V mark
    thin_dark: float = 2.0          # a fold has a thin line: this much darker (%) than the cloth on both sides of it
    thin_area: int = 40             # half-size pixels of that line, away from the stitches; a soft shadow has none
    stain_dark: float = 12.0        # % darker; shadows of puffy cotton reach about 8, dirt is far above
    kind_dark: dict = field(default_factory=dict)      # own limit for fold, stain, wrinkle
    spot_dark: float = 20.0         # % darker, small spots
    spot_dark_line: float = 30.0    # same, close to a stitch; and also this much darker than the rest of the stitch
    colour: float = 3.0
    edge_line: float = .95          # share of the edge stitch that must lie on one straight line; less = open edge
    flat_lines: float = .35         # share of the stitch lines that must be gone together = no filling
    edge_split: float = 3.0         # strength of the second line beside it: the edge line has become two = open edge
    agree: float = .75              # share of heights where a mark must be seen
    min_views: int = 8


@dataclass
class Found:
    kind: str
    row: int
    place: str
    strength: float
    t: float
    rects: list                     # cloth pixels: x0, y0, x1, y1 (y from the top of the row)
    row_key: int = 0
    snap: object = None             # (camera picture, Y, matrix, time) when the row was in the middle
    line: object = None
    row_end: int = 0                # last row of a long mark
    shape: list = None              # outlines of a mark, same coordinates as rects


class Row:
    def __init__(self, e, t):
        n, w = e.hp, e.xb - e.xa
        self.first = t
        self.strip = np.zeros((15, e.wc), np.float32)
        self.views = np.zeros(len(e.cols), np.int32)
        self.body = np.zeros((e.pi, e.wc), np.float32)
        self.body_views = 0
        self.sum = np.zeros((ZONES, n, w), np.float32)
        self.cnt = np.zeros((ZONES, n, w), np.float32)
        self.col = np.zeros((2, ZONES, n // 2, w // 2), np.float32)
        self.ccnt = np.zeros((ZONES, n // 2, w // 2), np.float32)
        self.seam_done = self.body_done = self.closed = False
        self.state = "checking"
        self.missing, self.line, self.marks = [], None, []
        self.snap, self.mid, self.stats = None, 1e9, None


def nblur(a, ok, s):
    """Blur that ignores missing pixels."""
    w = cv2.GaussianBlur(ok, (0, 0), s, borderType=cv2.BORDER_REPLICATE)
    b = cv2.GaussianBlur(a * ok, (0, 0), s, borderType=cv2.BORDER_REPLICATE)
    return b / np.maximum(w, 1e-3), w


class Engine:
    def __init__(self, cam, pat, limits=None, fps=5.0, learning=False):
        self.cam, self.pat, self.lim, self.fps, self.learning = cam, pat, limits or Limits(), fps, learning
        self.track = Tracker(cam, pat, fps)
        self.H, self.W = cam.H, cam.W
        L = pat.lines
        self.P, self.pi = pat.period, int(round(pat.period))
        self.hp = self.pi + 2 * M
        self.x0, self.wc = int(round(L[0])), int(round(L[-1])) - int(round(L[0]))
        def strip(m):                                      # cloth kept beside the outer lines
            xa = max(0, self.x0 - m) // 2 * 2
            xb = min(self.W, int(round(L[-1])) + m)
            return xa, xb - (xb - xa) % 2
        self.xa, self.xb = strip(EDGE_KEEP if pat.kind == "box" else 18)   # box: room to see the closing stitch at both ends
        old = strip(18)
        if pat.normal is not None and (self.xa, self.xb) != old and pat.normal.shape[2] == (old[1] - old[0]) // 2:
            l, r = (old[0] - self.xa) // 2, (self.xb - old[1]) // 2      # patterns made with the narrow strip: nothing known there
            pat.normal = np.pad(pat.normal, ((0, 0), (0, 0), (l, r)), constant_values=np.nan)
        self.cross, self.along = pat.kind != "vertical", pat.kind != "horizontal"
        edges = [int(round(v)) - self.x0 for v in L]
        if not self.along:                                 # no real columns: report the place in ten parts
            edges = [int(v) for v in np.linspace(0, self.wc, 11)]
        self.edges = edges
        self.cols = [(a, b) for a, b in zip(edges[:-1], edges[1:]) if b - a >= 38]
        self.seg = [(c, a + 12 + 14 * s) for c, (a, b) in enumerate(self.cols) for s in range(max(1, (b - a - 24) // 14))]
        self.rows, self.first_row, self.covered, self.dark, self.last_acc = {}, None, False, None, None
        self.done = []                                     # (number, state, first seen, finished)
        self.kept = []                                     # finished rows while learning
        self.recent = deque(maxlen=15)
        if pat.normal is not None:
            self.recent.append(pat.normal)
        self.flagged = 0
        self.cloth_map = {}                                # row -> [darkness, picture, time], the last rows
        self.flat = None                                   # last section where most stitch lines were flat
        # the first and last line are edge stitches only where the edge of the cloth usually lies; else they are lines like the others
        usual = zip((0, len(self.pat.lines) - 1), cam.info["cotton"], ("left edge", "right edge"))
        self.edge_lines = {} if self.cross else {i: side for i, at, side in usual if abs(float(self.pat.lines[i]) - at) <= EDGE_NEAR}
        self.edge_signs = [(deque(maxlen=5), deque(maxlen=5)) for _ in range(2)]     # sections with a bent / second edge line
        self.missed, self.joins = {}, deque(maxlen=4)      # rows with a missing stitch / a join
        self.number0 = 0                                   # rows counted before a camera cut
        w2 = (self.xb - self.xa) // 2
        self.near_line = np.zeros(w2, bool)
        if self.along:
            r = 4 if self.cross else 7
            for v in L:
                c = int(round((v - self.xa) / 2))
                self.near_line[max(0, c - r):c + r + 1] = True
        if (L[-1] >= self.W or self.wc < 100 or (pat.seam_ref is not None and len(pat.seam_ref) != len(self.seg))
                or (pat.normal is not None and pat.normal.shape != (ZONES, self.hp // 2, w2))
                or (not learning and ((self.cross and pat.seam_ref is None) or (self.along and pat.line_ref is None)))):
            raise ValueError("the pattern file does not fit this camera position")
        # beside the outer lines: loose cotton bulges there and is no defect. Box cloth: also the cotton strip just inside them
        skip = EDGE_COTTON if pat.kind == "box" else 12
        self.outside = np.zeros(w2, bool)
        self.outside[:int((L[0] - self.xa) / 2) + skip // 2] = True
        self.outside[int((L[-1] - self.xa) / 2) - skip // 2 + 1:] = True
        self.skip = skip

    def number(self, k):
        return self.number0 + k - self.first_row + 1

    # ---------------------------------------------------------------- every picture
    def look(self, R, t, feed=0.0):
        """Finds the cloth in the straightened picture. Enough to see whether a pattern fits."""
        f = cv2.GaussianBlur(R, (0, 0), .8).astype(np.float32)
        h = np.clip(f - cv2.GaussianBlur(f, (0, 0), 6), -12, 12)
        raw = (R < DARK).astype(np.uint8)
        blob = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((13, 13), np.uint8))
        self.covered = not self.track.lock(h, cv2.dilate(raw, np.ones((13, 13), np.uint8)) == 0, t, feed)
        return h, raw, blob

    def process(self, pic, t, feed=0.0, frame=None):
        """pic: straightened (brightness, u, v). Returns newly found defects."""
        R, U, V = pic
        h, raw, blob = self.look(R, t, feed)
        if self.covered:
            return []
        # undo swing and lean: from here on the cloth is upright and in a fixed place
        A, fl = self.track.shape(), cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        size, near = (self.W, self.H), cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP
        h = cv2.warpAffine(h, A, size, flags=fl)
        dark = self.dark = cv2.warpAffine(raw, A, size, flags=near, borderValue=1)
        Y, P, H, x0 = self.track.Y, self.P, self.H, self.x0
        if self.first_row is None:
            self.first_row = int((Y - (H - 4)) // P)
        moved = None
        if self.last_acc is None or abs(Y - self.last_acc) >= 1:
            self.last_acc = Y
            moved = self._pictures(R, U, V, blob, A, size, fl, near)
        out = []
        for k in range(int((Y - (H - 4)) // P), int(Y // P) + 1):
            y = int(round(Y - P * k))
            top = y - self.pi
            r = self.rows.get(k)
            if r is None:
                r = self.rows[k] = Row(self, t)
            if moved:
                self._add(r, top, *moved)
            mid = abs(top + self.pi / 2 - H / 2)
            if frame is not None and (r.snap is None or mid < r.mid - 8):
                r.mid, r.snap = mid, (frame, Y, A, t)
            if r.closed or not self.cross:
                continue
            if 7 <= y <= H - 10:
                for c, (a, b) in enumerate(self.cols):
                    if dark[max(0, y - 20):y + 20, x0 + a:x0 + b].mean() < .01:
                        r.strip[:, a:b] += h[y - 7:y + 8, x0 + a:x0 + b]
                        r.views[c] += 1
            if top >= 2 and y <= H - 2 and dark[top:y, x0 + 5:x0 + self.wc - 5].mean() < .005:
                r.body += h[top:y, x0:x0 + self.wc]
                r.body_views += 1
            if not self.learning:
                if not r.seam_done and y >= .458 * H:
                    out += self._seam(k, r, t, False)
                if y >= .667 * H and (not r.body_done or (r.line is not None and r.body_views % 5 == 0)):
                    out += self._extra(k, r, t)
        for k in sorted(self.rows):
            y = Y - P * k
            if y > H - 2 and not self.learning:
                out += self._close(k, t)
            if y - P > H + M:
                out += self._leave(k, t)
        return out

    def _pictures(self, R, U, V, blob, A, size, fl, near):
        """Brightness relative to the whole cloth, where it is clear, and colour."""
        # a person always reaches in from the side; a dark patch that lies free on the cloth may be a stain. (A head or a
        # hand that looks free does not travel with the cloth, so it is never seen at 75 % of the heights.)
        n, lab, st, _ = cv2.connectedComponentsWithStats(blob)
        for i in range(1, n):
            x, y, w, h, _ = st[i]
            if w <= 160 and h <= 160 and x > self.x0 and x + w < self.x0 + self.wc and y > 1 and y + h < self.H - 1:
                blob = np.where(lab == i, 0, blob).astype(np.uint8)
        big = cv2.dilate(blob, np.ones((25, 25), np.uint8))
        big = cv2.warpAffine(big, A, size, flags=near, borderValue=1)
        g = cv2.warpAffine(R, A, size, flags=fl).astype(np.float32)
        a, b = self.x0 + 20, self.x0 + self.wc - 20
        inner = g[::3, a:b:3][big[::3, a:b:3] == 0]
        if inner.size < 200:
            return None
        B = A.copy()
        B[0, 2] /= 2
        half = (self.W // 2, self.H // 2)
        uv = [cv2.warpAffine(c, B, half, flags=fl).astype(np.float32) for c in (U, V)]
        return g[:, self.xa:self.xb] / float(np.median(inner)), (1 - big[:, self.xa:self.xb]).astype(np.float32), uv

    def _add(self, r, top, gn, ok, uv):
        a, x, w2 = top - M, self.xa // 2, r.col.shape[3]
        for z in range(ZONES):
            s0, s1 = max(z * self.H // ZONES, a), min((z + 1) * self.H // ZONES, a + self.hp)
            if s1 <= s0:
                continue
            d = slice(s0 - a, s1 - a)
            r.sum[z, d] += gn[s0:s1] * ok[s0:s1]
            r.cnt[z, d] += ok[s0:s1]
            h0, h1 = (s0 - a + 1) // 2, (s1 - a) // 2
            o = (a + 2 * h0) // 2
            h1 = min(h1, h0 + self.H // 2 - o)
            if h1 > h0 and o >= 0:
                m = ok[2 * h0 + a:2 * h1 + a:2, ::2]
                r.ccnt[z, h0:h1] += m
                for i in (0, 1):
                    r.col[i, z, h0:h1] += uv[i][o:o + h1 - h0, x:x + w2] * m

    def _close(self, k, t):
        r, out = self.rows[k], []
        if r.closed:
            return out
        if self.cross:
            if not r.seam_done:
                out += self._seam(k, r, t, True)
            if not r.body_done:
                out += self._extra(k, r, t)
        r.closed = True
        return out

    def _leave(self, k, t):
        r = self.rows.pop(k)
        if self.learning:
            r.stats = self.measure(r)
            r.sum = None
            self.kept.append((k, r))
            return []
        return self.judge(k, r, t)

    def finish(self, t):
        out = []
        for k in sorted(self.rows):
            if self.track.Y - self.P * k < .458 * self.H:
                self.rows[k].closed = True                 # only just came into view: too early for a verdict
            out += [] if self.learning else self._close(k, t)
            out += self._leave(k, t)
        return out if self.learning else out + self._marks(final=True)

    # ---------------------------------------------------------------- cross seams (box / horizontal)
    def pieces(self, r):
        v = np.full(len(self.seg), np.nan, np.float32)
        for i, (c, x) in enumerate(self.seg):
            if r.views[c] >= self.lim.min_views:
                p = r.strip[:, x:x + 14].mean(1) / r.views[c]
                v[i] = p.max() - p.min()
        return v

    def _seam(self, k, r, t, last):
        good = r.views >= self.lim.min_views
        if good.sum() < .55 * len(self.cols) or (not last and not good.all()):
            return []
        v = self.pieces(r)
        q = v / self.pat.seam_ref if self.pat.seam_ref is not None else v / np.nanmedian(v)
        q = q / np.nanmedian(q)
        r.seam_done = True
        ci = np.array([c for c, _ in self.seg])
        bad = [int(c) for c in np.where(good)[0]
               if np.nanmean(q[ci == c]) < self.lim.missing_ratio or np.nanmin(q[ci == c]) < self.lim.gap_ratio]
        r.missing = bad
        self.missed[k] = bad
        self.missed.pop(k - 4, None)
        if not bad:
            return []
        worst = min(float(np.nanmin(q[ci == c])) for c in bad)
        whole = any(np.nanmean(q[ci == c]) < self.lim.missing_ratio for c in bad)
        rects = [(self.x0 + self.cols[c][0], self.pi - 13, self.x0 + self.cols[c][1], self.pi + 13) for c in bad]
        name = "box " + " ".join(str(c + 1) for c in bad) if self.along else self.place(rects[0])
        return [self._found("missing_stitch" if whole else "stitch_gap", k, r, name, 1 - worst, t, rects)]

    def _extra(self, k, r, t):
        if r.body_views < self.lim.min_views:
            return []
        r.body_done = True
        b = cv2.blur(cv2.morphologyEx(r.body / r.body_views, cv2.MORPH_BLACKHAT, np.ones((9, 1), np.uint8)), (15, 1))
        b[:12] = 0
        b[-9:] = 0
        b[:, :8] = 0
        b[:, -8:] = 0
        got = self._longest(b)
        if got is None:
            return []
        first = r.line is None
        r.line = got + [self.x0, 0]
        return [self._line_found(k, r, got, t)] if first else []

    def _longest(self, b):
        m = cv2.morphologyEx((b > self.lim.extra_contrast).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 25), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(m)
        if n < 2:
            return None
        j = 1 + int(st[1:, 2].argmax())
        if st[j, 2] < self.lim.extra_length * self.wc:
            return None
        keep = [i for i in range(1, n) if st[i, 2] >= 40 and st[i, 2] >= 3 * st[i, 3]]
        b = b * np.isin(lab, keep + [j])
        return np.array([[i, b[:, i].argmax()] for i in range(0, b.shape[1], 8) if b[:, i].max() > 0], np.float32)

    def _line_found(self, k, r, p, t):
        w = p[-1, 0] - p[0, 0] + 8
        rect = (self.x0 + p[0, 0], p[:, 1].min() - 8, self.x0 + p[-1, 0], p[:, 1].max() + 8)
        join = w >= .8 * self.wc                           # a stitch over the full width joins two cloths
        if join:
            self.joins.append(k)
        return self._found("cloth_join" if join else "extra_line", k, r, "full width" if join else self.place(rect),
                           w / self.wc, t, [rect], p + [self.x0, 0])

    # ---------------------------------------------------------------- everything measured at four heights
    def measure(self, r):
        s = {}
        full = np.where(r.cnt >= 2, r.sum / np.maximum(r.cnt, 1), np.nan).astype(np.float32)
        s["full"] = full
        h2, w2 = self.hp // 2, full.shape[2] // 2
        a = [cv2.resize(np.nan_to_num(z), (w2, h2), interpolation=cv2.INTER_AREA) for z in full]
        o = [cv2.resize(np.isfinite(z).astype(np.float32), (w2, h2), interpolation=cv2.INTER_AREA) for z in full]
        s["half"] = np.where(np.array(o) > .99, np.array(a), np.nan).astype(np.float32)
        c = r.ccnt
        s["uv"] = np.where(c >= 2, r.col[:, :, :h2, :w2] / np.maximum(c, 1), np.nan).astype(np.float32)
        if self.along:
            s["ls"], s["lx"] = self._lines(full)
        return s

    def _lines(self, full):
        """Strength (%) and sideways offset of every line, per height and per 20 px piece."""
        n = max(self.pi // 20, 1)
        S = np.full((ZONES, len(self.pat.lines), n), np.nan, np.float32)
        X = S.copy()
        for i, v in enumerate(self.pat.lines):
            a = int(round(v)) - 14 - self.xa
            if a < 0 or a + 29 > full.shape[2]:
                continue
            for j in range(n):
                y = M + j * self.pi // n
                for z in range(ZONES):
                    q = full[z, y:y + self.pi // n, a:a + 29]
                    if np.isnan(q).any():
                        continue
                    p = q.mean(0)
                    c = (p - np.linspace(p[:4].mean(), p[-4:].mean(), 29))[5:24]
                    S[z, i, j] = 100 * (c.max() - c.min())
                    X[z, i, j] = int(c.argmin() if self.pat.sign[i] < 0 else c.argmax()) - 9
        return S, X

    def agree(self, Z):
        """The value reached at the required share of heights (NaN where fewer than 3 heights are clear)."""
        n = np.isfinite(Z).sum(0)
        s = -np.sort(-np.where(np.isfinite(Z), Z, -np.inf), 0)
        need = np.maximum(np.ceil(self.lim.agree * n - 1e-6).astype(int), 1)
        v = np.take_along_axis(s, np.minimum(need - 1, ZONES - 1)[None], 0)[0]
        return np.where(n >= 3, v, np.nan)

    def normal(self):
        if not self.recent:
            return None
        return np.nanmedian(np.array(self.recent), 0) if len(self.recent) > 1 else self.recent[0]

    def flatten(self, r):
        """Slow light difference between this row and normal rows."""
        h, w = r.shape
        y, x = np.mgrid[0:h:3, 0:w:6]
        v = r[::3, ::6]
        x, y = x / w - .5, y / h - .5
        B = np.stack([np.ones_like(x), x, x * x, y, x * y], -1)
        fine = np.isfinite(v)
        fine[:, self.outside[::6]] = False
        ok = fine
        for _ in range(4):
            if ok.sum() < 60:
                return None
            c = np.linalg.lstsq(B[ok], v[ok], rcond=None)[0]
            d = v - B @ c
            s = np.median(np.abs(d[ok])) * 1.5 + 1e-4
            ok = fine & (np.nan_to_num(d, nan=9) > -2 * s) & (np.nan_to_num(d, nan=9) < 3 * s)
        y, x = np.mgrid[0:h, 0:w]
        x, y = x / w - .5, y / h - .5
        return c[0] + c[1] * x + c[2] * x * x + c[3] * y + c[4] * x * y

    def darkness(self, half, N):
        """% darker than normal cloth at the same height: smooth for marks, and fine for thin lines."""
        out = np.full(half.shape, np.nan, np.float32)
        fine = out.copy()
        for z in range(ZONES):
            r = half[z] / N[z]
            base = self.flatten(r) if np.isfinite(r).mean() > .3 else None
            if base is None:
                continue
            r = r / base
            ok = np.isfinite(r).astype(np.float32)
            ok[:, self.near_line] = 0
            if self.cross:
                m = M // 2
                ok[m - 3:m + 3] = 0
                ok[-m - 3:-m + 3] = 0
            b, w = nblur(np.nan_to_num(r, nan=1.0).astype(np.float32), ok, 2.5)
            d = 100 * (1 - b)
            d[(w < .15) | ~np.isfinite(half[z])] = np.nan
            d[:, self.outside] = np.nan
            out[z] = d
            b, w = nblur(np.nan_to_num(r, nan=1.0).astype(np.float32), ok, 1.2)
            d = 100 * (1 - b)
            d[(w < .3) | (ok == 0)] = np.nan
            d[:, self.outside] = np.nan
            fine[z] = d
        return out, fine

    @staticmethod
    def thin(a):
        """How much darker every pixel is than the cloth on BOTH sides of it, in the best of four directions.
        High on the line of a fold; about zero in a shadow, which fades slowly or ends at a stitch."""
        best, (H, W) = np.full(a.shape, -9, np.float32), a.shape

        def shift(dy, dx):
            o = np.full(a.shape, np.nan, np.float32)
            o[max(dy, 0):H + min(dy, 0), max(dx, 0):W + min(dx, 0)] = a[max(-dy, 0):H + min(-dy, 0), max(-dx, 0):W + min(-dx, 0)]
            return o
        for d in (6, 8, 10):
            q = round(.7 * d)
            for dy, dx in ((d, 0), (0, d), (q, q), (q, -q)):
                best = np.fmax(best, a - np.maximum(shift(dy, dx), shift(-dy, -dx)))
        return best

    def judge(self, k, r, t):
        s = r.stats or self.measure(r)
        clear = np.isfinite(s["half"][:, 4:-4, 12:-12]).mean((1, 2)) > .9
        checked = clear.sum() >= 3
        out = []
        if self.along and self.pat.line_ref is not None:
            out += self._judge_lines(k, r, s, t)
        if not self.cross:
            out += self._judge_join(k, r, s, t)
        out += self._judge_spots(k, r, s, t)
        out += self._judge_colour(k, r, s, t)
        # the seam of a join is thick and dark: no spot or heavy stitch of its own
        out = [m for m in out if not (m.kind in ("black_spot", "fold") and any(abs(k - j) <= 1 for j in self.joins)
                                      or m.kind == "heavy_stitch" and any(abs(k - j) <= 3 for j in self.joins))]
        N = self.normal()
        edges = [0 if m.place == "left edge" else -1 for m in out if m.kind == "open_edge"]
        big, dirt = self._keep_marks(k, r, s, N if checked else None, t, edges)
        if dirt.any():                                     # a big stain is reported once, as a stain, by _marks
            def inside(m):
                x0, y0, x1, y1 = (int(v / 2) for v in m.rects[0])
                return dirt[max(y0, 0):y1 + 1, max(x0 - self.xa // 2, 0):x1 - self.xa // 2 + 1].any()
            twice = [m for m in out if m.kind in ("black_spot", "heavy_stitch") and inside(m)]
            out = [m for m in out if m not in twice]
        out += self._marks()
        # "normal" follows slow light changes; rows with marks are left out, but not forever
        self.flagged = self.flagged + 1 if big else 0
        if checked and (not big or self.flagged > 12):
            self.recent.append(s["half"])
        bad = out or r.missing or r.line is not None
        r.state = "defect" if bad else "ok" if checked else "not_checked"
        self.done.append((self.number(k), r.state, r.first, t))
        r.sum = r.cnt = r.ccnt = r.col = r.body = r.strip = r.stats = None
        return out

    def _judge_lines(self, k, r, s, t):
        out = []
        rel = s["ls"] / self.pat.line_ref.T[:, :, None]
        seen = np.isfinite(rel).sum(0)
        best = np.where(seen >= 3, np.where(np.isfinite(rel), rel, -1).max(0), np.nan)
        # more filling makes all stitches deeper together: only a line that stands out from the others is a heavy stitch
        deep = np.array([np.median(self.agree(rel[:, i])) for i in range(len(self.pat.lines))])
        deep = max(1.0, float(np.nanmedian(deep))) if np.isfinite(deep).any() else 1.0
        for i, x in enumerate(self.pat.lines):
            if self.cross and i in (0, len(self.pat.lines) - 1):
                continue                                   # the side of a box is cloth edge, not a stitch
            # seen clearly at even one height = the stitch is there
            weak = np.nan_to_num(best[i], nan=9) < self.lim.line_ratio
            run = cur = 0
            for w in weak:
                cur = cur + 1 if w else 0
                run = max(run, cur)
            j, h = np.where(weak)[0], self.pi / best.shape[1]
            beside = {c for j in (k - 1, k, k + 1) for c in self.missed.get(j, [])}
            if self.cross and beside & {i - 1, i}:
                continue                                   # the side of a box whose cross stitch is missing: already reported
            if run >= self.lim.line_pieces and not (not self.cross and i not in self.edge_lines and self.shifted(s["full"], i, j)):
                kind = "missing_stitch" if run == best.shape[1] else "stitch_gap"
                out.append(self._found(kind, k, r, f"line {i + 1}", 1 - float(np.nanmin(best[i])), t,
                                       [(x - 12, j[0] * h, x + 12, (j[-1] + 1) * h)]))
            heavy = self.agree(rel[:, i])
            edge = i in self.edge_lines                        # loose cotton and folds darken the edge lines
            if not edge and np.isfinite(heavy).all() and self.pat.line_ref[i].min() >= 4 and np.median(heavy) / deep > self.lim.heavy_ratio:
                out.append(self._found("heavy_stitch", k, r, f"line {i + 1}", float(np.median(heavy)), t,
                                       [(x - 12, 0, x + 12, self.pi)]))
        if not self.cross:
            # many lines flat at the same place: the cotton filling is missing there. One defect, not one for every line
            flat = [m for m in out if m.kind in ("missing_stitch", "stitch_gap")]
            near = self.flat is not None and abs(k - self.flat) <= 2
            if len(flat) >= (2 if near else max(3, round(self.lim.flat_lines * len(self.pat.lines)))):
                self.flat = k
                L = self.pat.lines
                return [self._found("no_filling", k, r, "full width", len(flat) / len(L), t, [(L[0], 0, L[-1], self.pi)])]
            if near:
                return []                                  # its border: single lines and wrinkles say nothing new
            for i, side in self.edge_lines.items():
                x = self.pat.lines[i]
                lost = [m for m in out if m.place == f"line {i + 1}" and m.kind in ("missing_stitch", "stitch_gap")]
                out = [m for m in out if m not in lost]    # no edge stitch to be seen is an open edge too
                gone = float(np.nan_to_num(self.agree(1 - self.straight(s["full"], i)[:, None])[0]))
                # a line that is only wavy is still a line: the edge is open when a second line leaves it into the cloth.
                # The bend and the second line may lie in neighbouring sections
                now = gone > 1 - self.lim.edge_line, self.splits(s["full"], i)
                for seen, yes in zip(self.edge_signs[i != 0], now):
                    if yes:
                        seen.append(k)
                bent, two = self.edge_signs[i != 0]
                if lost or (now[0] and any(abs(j - k) <= 2 for j in two)) or (now[1] and any(abs(j - k) <= 2 for j in bent)):
                    out.append(self._found("open_edge", k, r, side, max([gone] + [m.strength for m in lost]), t, [(x - 18, 0, x + 18, self.pi)]))
        return out

    def _line_pieces(self, full, i, z, a, b, n=8):
        """How clearly a stitch groove is seen at every x of a..b, in n pieces along line i at height z (None = not seen)."""
        h, sign = self.pi // n, -float(self.pat.sign[i])
        q = full[z, M:M + n * h, a:b].reshape(n, h, b - a)
        ok = np.where(np.isfinite(q).all((1, 2)))[0]
        if len(ok) < n - 1:
            return None, ok
        p = cv2.GaussianBlur(q[ok].mean(1).astype(np.float32), (3, 1), 0)
        c = np.pad(p, ((0, 0), (5, 5)), mode="edge") * sign
        c = np.stack([c[:, j:j + p.shape[1]] for j in (0, 1, 2, 8, 9, 10)])
        return np.clip(100 * (np.minimum(c[:3].mean(0), c[3:].mean(0)) - sign * p), 0, None), ok

    def shifted(self, full, i, pieces, reach=22):
        """True when stitch line i is there but lies beside its place: cloth pulled together by a fold or a join moves it."""
        L, v = self.pat.lines, int(round(self.pat.lines[i])) - self.xa
        gap = min([abs(float(L[j] - L[i])) for j in (i - 1, i + 1) if 0 <= j < len(L)], default=99)
        reach = min(reach, int(gap) - 14)                      # the next stitch line is another one
        a, b = max(v - reach - 9, 0), min(v + reach + 10, full.shape[2])
        n, got = max(self.pi // 20, 1), 0
        for z in range(ZONES):
            d, ok = self._line_pieces(full, i, z, a, b, n)
            if d is None:
                continue
            want = [m for m, o in enumerate(ok) if o in pieces]
            if want and np.median(d[want].max(1)) > .5 * self.pat.line_ref[i][z]:
                got += 1
        return got >= 3

    def splits(self, full, i, near=9, far=34):
        """True when a second line runs beside edge stitch i, on the cloth side: the edge has opened and the line has become two.
        It is about as faint as a stitch; a much darker line is a fold of the cloth."""
        L, left = self.pat.lines, i == 0
        v = int(round(L[i])) - self.xa
        far = min(far, int(abs(L[1] - L[0]) if left else abs(L[-1] - L[-2])) - 10)        # not as far as the next stitch line
        if far <= near:
            return True
        a, b = max(v - far - 9, 0), min(v + far + 10, full.shape[2])
        got = []
        for z in range(ZONES):
            d, ok = self._line_pieces(full, i, z, a, b)
            if d is not None:
                side = d[:, v - a + near:v - a + far + 1] if left else d[:, max(v - a - far, 0):v - a - near + 1]
                got.append(np.sort(side.max(1))[-3])       # seen in three pieces
        if len(got) < 3:
            return False
        return self.lim.edge_split < np.sort(got)[-3] < .4 * float(np.median(self.pat.line_ref[i]))

    def straight(self, full, i, n=8, reach=13):
        """Share of stitch line i that lies on one straight line, at every height. Where an edge is open the straight line is
        lost: the cotton covers it or it breaks into bent pieces. A thin, faint or shifted line is still a line."""
        out = np.full(ZONES, np.nan, np.float32)
        v = int(round(self.pat.lines[i])) - self.xa
        a, b = max(v - reach - 9, 0), min(v + reach + 10, full.shape[2])
        for z in range(ZONES):
            d, ok = self._line_pieces(full, i, z, a, b, n)
            if d is None:
                continue
            d = d[:, max(v - a - reach, 0):v - a + reach + 1]
            near = cv2.dilate(d, np.ones((1, 3), np.uint8))                       # one pixel to each side is allowed
            w, best = d.shape[1], 0.0
            for lean in range(-4, 5):
                o = np.round(lean * (ok / (n - 1) - .5)).astype(int)
                x = np.arange(max(0, -o.min()), w - max(0, o.max()))
                best = max(best, float(near[np.arange(len(ok))[:, None], x + o[:, None]].mean(0).max()))
            out[z] = min(best / max(float(d.max(1).mean()), .5), 1.0)
        return out

    def _judge_join(self, k, r, s, t):
        """A stitch across the cloth where the pattern has none."""
        Z, o = [], self.x0 - self.xa
        for f in s["full"][:, :, o:o + self.wc]:
            g = cv2.GaussianBlur(135 * np.nan_to_num(f, nan=1.0), (0, 0), .8)
            b = cv2.blur(cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, np.ones((9, 1), np.uint8)), (15, 1))
            b = cv2.dilate(b, np.ones((7, 1), np.uint8))
            b[np.isnan(f)] = np.nan
            Z.append(b)
        b = np.nan_to_num(self.agree(np.array(Z)))[M - 4:M + self.pi + 4]
        for c in self.edges[1:-1]:                         # the pattern's own lines say nothing here
            a = slice(max(0, c - 8), c + 9)
            b[:, a] = b[:, a].min(1, keepdims=True)
        b[:, :8] = 0
        b[:, -8:] = 0
        got = self._longest(b)
        if got is None:
            return []
        got = got - [0, 4]
        r.line = got + [self.x0, 0]
        return [self._line_found(k, r, got, t)]

    def _judge_spots(self, k, r, s, t):
        Z = []
        for f in s["full"]:
            g = np.nan_to_num(f, nan=1.0)
            c = cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
            d = cv2.dilate(100 * (c - g) / np.maximum(c, .05), np.ones((9, 9), np.uint8))
            d[np.isnan(f)] = np.nan
            Z.append(d)
        a = np.nan_to_num(self.agree(np.array(Z)))
        a[:, :self.x0 - self.xa + self.skip] = 0
        a[:, self.x0 + self.wc - self.xa - self.skip + 1:] = 0
        near = np.zeros(a.shape, bool)
        n = (a > 0).sum(0)                                 # the usual darkness of every column = of the stitch in it
        typical = np.where(n > 0, np.take_along_axis(np.sort(np.where(a > 0, a, 1e3), 0), np.maximum(n - 1, 0)[None] // 2, 0)[0], 0)
        if self.along:
            for v in self.pat.lines:
                c = int(v) - self.xa
                near[:, max(0, c - 14):c + 15] = True
        if self.cross:
            near[:M + 14] = near[-M - 14:] = True
        # a dark stitch is normal; a spot on it must stand out from the rest of that stitch
        m = (a > np.where(near, self.lim.spot_dark_line + typical, self.lim.spot_dark)).astype(np.uint8)
        n, _, st, ce = cv2.connectedComponentsWithStats(m)
        out, crease = [], []
        for i in range(1, n):
            x, y, w, h, _ = st[i]
            if M <= ce[i][1] < M + self.pi and w <= 60 and h <= 60:
                rect = (self.xa + x - 6, y - M - 6, self.xa + x + w + 6, y - M + h + 6)
                if self._crease(a, typical * near, (x, y, w, h)):
                    crease.append((float(a[y:y + h, x:x + w].max()), rect))
                    continue
                out.append(self._found("black_spot", k, r, self.place(rect), float(a[y:y + h, x:x + w].max()), t, [rect]))
        if crease and not self.cross:                      # a fold as dark as a black spot: one defect for the whole section
            v, rect = max(crease)
            out.append(self._found("fold", k, r, self.place(rect), v, t, [rect]))
        return out

    def _crease(self, a, usual, box):
        """True when the dark place is a piece of a long dark line (a fold or wrinkle). A spot is short and stands alone."""
        x, y, w, h = box
        peak = float((a - usual)[y:y + h, x:x + w].max())
        m = (a - usual > .35 * peak).astype(np.uint8)
        if self.cross:                                     # the cross stitches above and below are no part of it
            m[:y][:M + 14] = 0
            m[max(y + h, len(m) - M - 14):] = 0
        _, lab = cv2.connectedComponents(m)
        ids = np.unique(lab[y:y + h, x:x + w])
        for i in ids[ids > 0]:
            pts = cv2.findNonZero((lab == i).astype(np.uint8))
            long, thin = sorted((v - 7 for v in cv2.minAreaRect(pts)[1]), reverse=True)   # every place was widened by 8
            if long > 52 or (long > 20 and long > 2 * min(thin, max(w, h))):     # or fading out far around: wrinkles
                return True
        return False

    def _judge_colour(self, k, r, s, t):
        Z = []
        for z in range(ZONES):
            d = []
            for c in s["uv"][:, z]:
                ok = np.isfinite(c).astype(np.float32)
                ok[:, self.outside] = 0
                q = np.nan_to_num(c, nan=128.0)
                a, w = nblur(q, ok, 1.5)
                e = a - nblur(q, ok, 10)[0]
                e[(w < .4) | (ok == 0)] = np.nan
                d.append(e)
            Z.append(np.hypot(*d))
        a = np.nan_to_num(self.agree(np.array(Z, np.float32)))
        self.last_colour = a
        n, _, st, ce = cv2.connectedComponentsWithStats((a > self.lim.colour).astype(np.uint8))
        out, m = [], M // 2
        for i in range(1, n):
            x, y, w, h, area = st[i]
            if area >= 12 and m <= ce[i][1] < m + self.pi // 2:
                rect = (self.xa + 2 * x - 6, 2 * y - M - 6, self.xa + 2 * (x + w) + 6, 2 * (y + h) - M + 6)
                out.append(self._found("colour_stain", k, r, self.place(rect), float(a[y:y + h, x:x + w].max()), t, [rect]))
        return out

    def _keep_marks(self, k, r, s, N, t, edges):
        """Adds this row's darkness to the unrolled cloth. Returns whether the row has a clear mark, and where it is so
        dark over a large area that it is a stain."""
        a, fine = np.full(s["half"].shape[1:], -9, np.float32), np.full(s["half"].shape[1:], np.nan, np.float32)
        if N is not None:
            d, f = self.darkness(s["half"], N)
            a, fine = np.nan_to_num(self.agree(d), nan=-9), self.agree(f).astype(np.float32)
        a, fine = a[M // 2:M // 2 + self.pi // 2], fine[M // 2:M // 2 + self.pi // 2]
        for side in edges:                                 # an open edge is already reported: do not call it a stain too
            c = int((self.pat.lines[side] - self.xa) / 2)
            a[:, max(0, c - 18):c + 19] = -9
        self.cloth_map[k] = [a, r.snap, t, fine]
        g = self._smooth(a)
        dirt = g > self.lim.stain_dark
        if dirt.sum() < self.lim.mark_area:
            dirt[:] = False
        return (g > self.lim.mark_dark).sum() >= self.lim.mark_area, cv2.dilate(dirt.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0

    @staticmethod
    def _smooth(a):
        """Fills the stitches (they have no value) from both sides and blurs lightly."""
        ok = (a > -8).astype(np.float32)
        w = cv2.GaussianBlur(ok, (0, 0), 3)
        f = cv2.GaussianBlur(a * ok, (0, 0), 3) / np.maximum(w, .05)
        return cv2.GaussianBlur(np.where(ok > 0, a, np.where(w < .1, 0, f)).astype(np.float32), (0, 0), 2)

    def _marks(self, final=False):
        """Finds folds, V marks and stains on the unrolled cloth. A mark may run over many rows and have any shape;
        its pieces are put together and reported once, as soon as the next row shows that it is complete."""
        Q, out, half = self.cloth_map, [], self.pi // 2
        if not Q:
            return out
        new = max(Q)
        ks = [k for k in range(new, new - ROWS_KEPT, -1) if k in Q]
        ks = ks[:next((i for i, k in enumerate(ks) if k != new - i), len(ks))]      # only rows without a hole between them
        for k in [k for k in Q if k not in ks]:
            del Q[k]
        g = self._smooth(np.concatenate([Q[k][0] for k in ks]))
        W = g.shape[1]
        m = cv2.morphologyEx((g > self.lim.mark_low * self.lim.mark_dark).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 11)))
        n, lab, st, _ = cv2.connectedComponentsWithStats(m)
        parts = [i for i in range(1, n) if (g[lab == i] > self.lim.mark_dark).sum() >= self.lim.mark_area]
        if not parts:
            return out
        thin = self.thin(np.concatenate([Q[k][3] for k in ks])) > self.lim.thin_dark
        if self.cross:                                     # at a stitch even a shadow looks like a line
            y = np.arange(len(thin)) % half
            thin[(y < 6) | (y >= half - 8)] = False
        groups = []
        for i in parts:                                    # two legs of one V: same rows, small gap
            big = lambda j: np.hypot(st[j][2], st[j][3]) > self.lim.fold_width * W
            near = [G for G in groups if any(self._close_by(st[i], st[j], *((half, .5 * W) if big(i) or big(j) else (half / 4, .2 * W))) for j in G)]
            groups = [G for G in groups if G not in near] + [[i] + [j for G in near for j in G]]
        for G in groups:
            top = min(st[i][1] for i in G)
            if not final and top < half and len(ks) < ROWS_KEPT:
                continue                                   # it may go on into the next row: wait for that one
            mask = np.isin(lab, G)
            x0, y0 = min(st[i][0] for i in G), top
            x1, y1 = max(st[i][0] + st[i][2] for i in G), max(st[i][1] + st[i][3] for i in G)
            v = g[mask]
            p95 = float(np.percentile(v, 95))
            line = (thin & (cv2.dilate(mask.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0)).sum() >= self.lim.thin_area
            if (v > self.lim.stain_dark).sum() >= self.lim.mark_area:
                kind = "stain"                             # really dark: dirt, oil
            elif line and np.hypot(x1 - x0, y1 - y0) > self.lim.fold_width * W and (v > self.lim.mark_dark).sum() >= 2 * self.lim.mark_area:
                kind = "fold"                              # long, with a thin line
            else:
                kind = "wrinkle"                           # soft shade: puffy or loose cloth
            for k, q in zip(ks, np.split(mask, len(ks))):
                Q[k][0][q] = np.minimum(Q[k][0][q], 0)     # reported: not again
            if (v > self.lim.kind_dark.get(kind, self.lim.mark_dark)).sum() < self.lim.mark_area:
                continue
            yy = int(np.unravel_index(np.where(mask, g, -99).argmax(), g.shape)[0])
            ka = ks[yy // half]                            # the strongest place decides which picture is saved
            if kind != "stain" and any(abs(ka - j) <= 2 for j in self.joins):
                continue                                   # the cloth is never flat beside a join, which is reported itself
            scale, dy = self.P / half, self.P * (ka - new)
            cs, _ = cv2.findContours(cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            shape = [np.float32(c[:, 0]) * [2, scale] + [self.xa, dy] for c in cs]
            rect = (self.xa + 2 * x0 - 4, y0 * scale + dy - 4, self.xa + 2 * x1 + 4, y1 * scale + dy + 4)
            first, last = self.number(ks[min((y1 - 3) // half, len(ks) - 1)]), self.number(ks[min((y0 + 2) // half, len(ks) - 1)])
            snap, t = Q[ka][1:3]
            out.append(Found(kind, first, self.place(rect), p95, snap[3] if snap else t, [tuple(map(float, rect))], ka, snap, None, max(first, last), shape))
        return out

    @staticmethod
    def _close_by(a, b, rows, gap):
        return max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2]) <= gap and max(a[1], b[1]) - min(a[1] + a[3], b[1] + b[3]) <= rows

    # ---------------------------------------------------------------- helpers
    def place(self, rect):
        a, b = rect[0] - self.x0, rect[2] - self.x0
        if not self.along:
            return f"{100 * max(0, (a + b) / 2) / self.wc:.0f}% from left"
        e, n = self.edges, len(self.edges) - 1
        i, j = (int(np.clip(np.searchsorted(e, v, "right"), 1, n)) for v in (a + 8, b - 8))
        return ("box " if self.cross else "part ") + (f"{i}-{j}" if j > i else f"{i}")

    def _found(self, kind, k, r, place, strength, t, rects, line=None):
        f = Found(kind, self.number(k), place, float(strength), r.snap[3] if r.snap else t, [tuple(float(v) for v in q) for q in rects],
                  k, r.snap, line, self.number(k))
        r.marks.append(f)
        r.state = "defect"
        return f
