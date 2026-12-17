"""Was the camera moved? Compares the things that never move (frame, beams, ladder) with a saved reference."""
from pathlib import Path

import cv2
import numpy as np

REACH = 12                  # half-size pixels searched in every direction


def _edges(g):
    g = g.astype(np.float32)
    h = np.clip(cv2.GaussianBlur(g, (0, 0), 1) - cv2.GaussianBlur(g, (0, 0), 5), -15, 15)
    return h


class Still:
    def __init__(self, cam, root):
        self.last, self.sum, self.n, self.bad, self.moved, self.shift = None, None, 0, 0, False, (0, 0)
        p = Path(root) / "cameras" / f"{cam.id}_still.npz"
        self.ok = p.exists()
        if self.ok:
            z = np.load(p)
            self.ref, self.mask = z["edges"].astype(np.float32) / 8, z["mask"].astype(np.float32)
            self.mask[:REACH] = self.mask[-REACH:] = 0
            self.mask[:, :REACH] = self.mask[:, -REACH:] = 0

    def update(self, gray, t):
        """Call with every picture; one picture per 2 s is used and every 20 s the place is compared."""
        if not self.ok or (self.last is not None and t - self.last < 2):
            return self.moved
        self.last = t
        s = cv2.resize(gray, (self.ref.shape[1], self.ref.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32)
        self.sum = s if self.sum is None else self.sum + s
        self.n += 1
        if self.n == 10:
            e = _edges(self.sum / self.n)
            self.sum, self.n = None, 0
            shift, best, here = self.compare(e)
            away = (max(map(abs, shift)) >= 3 and best > .4 and best - here > .12) or best < .2
            self.bad = self.bad + 1 if away else 0
            self.moved, self.shift = self.bad >= 3, shift
        return self.moved

    def compare(self, e):
        """Best shift and how well it fits, compared with no shift."""
        m, r = self.mask, self.ref
        num = cv2.matchTemplate(cv2.copyMakeBorder(e, REACH, REACH, REACH, REACH, cv2.BORDER_REPLICATE), r * m, cv2.TM_CCORR)
        pow_ = cv2.matchTemplate(cv2.copyMakeBorder(e * e, REACH, REACH, REACH, REACH, cv2.BORDER_REPLICATE), m, cv2.TM_CCORR)
        c = num / np.sqrt(np.maximum(pow_, 1) * max(float((r * r * m).sum()), 1))
        y, x = np.unravel_index(int(c.argmax()), c.shape)
        return (int(x) - REACH, int(y) - REACH), float(c.max()), float(c[REACH, REACH])
