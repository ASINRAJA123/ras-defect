"""Follows the cloth: forward position Y, sideways position X and lean."""
import cv2
import numpy as np


class Tracker:
    """X keeps a score for every possible position, so a short bad moment cannot lock it onto a wrong one."""
    BANDS = 12
    PLAY = (-.02, -.01, 0., .01, .02)

    def __init__(self, cam, pat, fps):
        self.pat, self.fps = pat, fps
        self.H, self.W = cam.H, cam.W
        lo, hi = pat.swing
        far = pat.period if pat.kind == "box" else 0         # box: a far swing gets its own place instead of a look-alike one box over
        self.off = np.arange(np.floor(lo) - 4 - far, np.ceil(hi) + 4.1 + far, .5)
        lean = cam.info.get("lean")                       # some cameras see the cloth lean while it swings
        lean = lean if pat.kind != "vertical" else None   # measured on swinging box cloth; vertical cloth does not swing
        self.lean0 = np.interp(pat.lines[0] + self.off - 80, *lean) if lean else np.zeros(len(self.off))
        self.Y = None
        self.X = self.lean = self.fit = 0.0
        self.now = 0.0                                    # fit of this picture alone; fit is smoothed
        self.score = self.last_t = None
        self.bad = self.relocks = 0
        yb = (np.arange(self.BANDS) + .5) * self.H / self.BANDS - self.H / 2
        inner = slice(1, -1) if pat.kind == "box" and len(pat.lines) > 3 else slice(None)
        self.sign = pat.sign[inner].astype(np.float32)
        x = self.off[:, None] + pat.lines[inner]
        self.ixl = np.stack([np.stack([np.clip(np.round(x - (self.lean0[:, None] + p) * y), 0, self.W - 1) for y in yb])
                             for p in self.PLAY]).astype(np.int32)

    seam = 0.0

    def lock(self, h, clean, t, feed):
        """Uses only the cloth that is visible. Returns False when too little is visible."""
        dt = 1 / self.fps if self.last_t is None else max(t - self.last_t, 1e-3)
        a, b = int(self.pat.lines[0]) + 60, int(self.pat.lines[-1]) - 40
        cols = np.where(clean[:, a:b].mean(0) > .95)[0] + a
        if len(cols) < (b - a) * .19:
            return False
        self.last_t = t
        if self.pat.kind == "vertical":
            self.Y = float(self.H) if self.Y is None else self.Y + feed
            use = clean
        else:
            self._forward(h, cols, dt)
            p = (np.arange(self.H) - self.Y) % self.pat.period
            use = ((p > 8) & (p < self.pat.period - 8))[:, None] & clean
        self._side(h, use, dt, clean if self.pat.kind == "box" else None)
        return True

    slip = 0                                              # whole boxes between the matched grid and the real cloth
    slip_votes = 0

    def _ends(self, clean):
        """A uniform box grid matches as well one box to the side. The cloth edges are not uniform: the outer stitch lines
        lie on the cloth, close to its edge, so they tell which box is the first one."""
        P, L, W = self.pat.period, self.pat.lines, self.W
        f = clean[self.H // 4:3 * self.H // 4].mean(0)
        at = lambda x: float(f[int(x)]) if 0 <= x < W else 0.0
        def score(k):
            a, b = L[0] + self.X + k * P, L[-1] + self.X + k * P
            return at(a + 10) + at(b - 10) - at(a - .75 * P) - at(b + .75 * P)
        s = {k: score(k) for k in (-1, 0, 1)}
        best = max(s, key=s.get)
        if best != self.slip and s[best] > s.get(self.slip, -9) + .5:
            self.slip_votes += 1
            if self.slip_votes >= 3:                       # three pictures in a row agree
                self.slip, self.slip_votes = best, 0
        else:
            self.slip_votes = 0

    def _forward(self, h, cols, dt):
        P = self.pat.period
        n = int(round(P))
        e = np.abs(np.convolve(np.median(h[:, cols], 1), [-.5, 1, -.5], "same"))
        e[:2] = e[-2:] = 0
        ph = np.minimum((np.arange(self.H) % P).astype(int), n - 1)
        e = np.bincount(ph, e, n) / np.maximum(np.bincount(ph, minlength=n), 1)
        e = np.convolve(e[np.r_[-1:n, 0]], [.5, 1, .5], "same")[1:-1]

        self.seam = float(e.max() / max(np.median(e), 1e-3))     # cross stitches: 25 and more on boxes, about 2 on cloth without them

        def at(y):
            return e[np.minimum(np.mod(y, P).astype(int), n - 1)]

        if self.Y is None:
            self.Y = float(e.argmax())
            return
        c = np.arange(-3, int(np.clip(np.ceil(28. * dt) + 2, 8, P - 4)) + 1)
        s = at(round(self.Y) + c) - .01 * np.abs(c) * e.max()
        self.Y = round(self.Y) + float(c[s.argmax()])
        # lost the seam? move on to the next one; the cloth never runs backwards
        self.bad = self.bad + 1 if at(np.array([self.Y]))[0] < .4 * e.max() else 0
        if self.bad >= 4:
            self.Y += (float(e.argmax()) - self.Y + 3) % P - 3
            self.bad = 0
            self.relocks += 1

    def _edge_cost(self, clean):
        """For every possible place: 0 when the outer stitch lines lie on the cloth, close to its edges; up to 4 when not.
        A uniform grid fits one box over just as well; the cloth edges do not."""
        P, L = self.pat.period, self.pat.lines
        f = np.r_[np.zeros(200), clean[self.H // 4:3 * self.H // 4].mean(0), np.zeros(200)]
        at = lambda x: f[np.clip(np.round(x).astype(int) + 200, 0, len(f) - 1)]
        a, b = L[0] + self.off, L[-1] + self.off
        return (1 - at(a + 10)) + (1 - at(b - 10)) + at(a - .75 * P) + at(b + .75 * P)

    def _side(self, h, use, dt, clean=None):
        n = self.H // self.BANDS
        tot = np.zeros((len(self.PLAY), len(self.off)), np.float32)
        for b in range(self.BANDS):
            s = slice(b * n, b * n + n)
            u = use[s]
            c = u.sum(0)
            if c.max() < 3:
                continue
            p = ((h[s] * u).sum(0) / np.maximum(c, n / 3)).astype(np.float32)
            p = np.clip(cv2.GaussianBlur(p[None], (0, 0), 1)[0], -2, 2)
            tot += (p[self.ixl[:, b]] * self.sign).sum(2) * (c.max() / n)
        tot /= self.BANDS / 2
        play = tot.argmax(0)
        s = tot[play, np.arange(len(play))]
        if clean is not None:
            s = s - .25 * max(float(s.max()), 1.0) * self._edge_cost(clean)
        if self.score is None:
            self.score = s
        else:
            r = int(np.clip(round(60 * dt), 6, 40))
            best = np.full(len(s), -1e9)
            for d in range(-r, r + 1):
                q = np.full(len(s), -1e9)
                if abs(d) >= len(s):
                    continue
                if d >= 0:
                    q[d:] = self.score[:len(s) - d]
                else:
                    q[:d] = self.score[-d:]
                best = np.maximum(best, q - .02 * abs(d))
            self.score = .97 * (best - best.max()) + s      # old evidence slowly fades
        i = int(self.score.argmax())
        self.now = float(s[i])
        self.fit = .95 * self.fit + .05 * float(s[i]) if self.fit else float(s[i])
        self.X = float(self.off[i])
        self.lean = float(self.lean0[i] + self.PLAY[play[i]])

    def shape(self):
        """Matrix: upright cloth picture -> straightened camera picture."""
        X = self.X + self.slip * self.pat.period
        return np.float32([[1, -self.lean, X + self.lean * self.H / 2], [0, 1, 0]])
