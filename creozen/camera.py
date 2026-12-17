"""Camera profile: how to straighten this camera's picture, and where the bars and cotton are."""
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent


def available():
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))["name"] for p in sorted((ROOT / "cameras").glob("*.json"))}


class Camera:
    def __init__(self, name):
        if name not in available():
            raise ValueError(f"unknown camera profile {name!r}")
        self.id = name
        self.info = json.loads((ROOT / "cameras" / f"{name}.json").read_text(encoding="utf-8"))
        z = np.load(ROOT / "cameras" / f"{name}.npz")
        self.mx, self.my = z["mx"].astype(np.float32), z["my"].astype(np.float32)
        self.H, self.W = self.mx.shape
        self.size = tuple(self.info["size"])
        self._g = cv2.convertMaps(self.mx, self.my, cv2.CV_16SC2)
        h = (self.W // 2, self.H // 2)
        self._c = cv2.convertMaps(cv2.resize(self.mx, h) / 2 - .25, cv2.resize(self.my, h) / 2 - .25, cv2.CV_16SC2)

    @staticmethod
    def planes(yuv, size):
        """Splits FFmpeg's yuv420p picture into brightness and the two half-size colour planes."""
        w, h = size
        return (yuv[:h], yuv[h:h + h // 4].reshape(h // 2, w // 2), yuv[h + h // 4:].reshape(h // 2, w // 2))

    def straighten(self, yuv):
        y, u, v = self.planes(yuv, self.size)
        return (cv2.remap(y, *self._g, cv2.INTER_LINEAR), cv2.remap(u, *self._c, cv2.INTER_LINEAR),
                cv2.remap(v, *self._c, cv2.INTER_LINEAR))

    def to_camera(self, pts):
        q = np.asarray(pts, np.float32).reshape(-1, 1, 2)
        return np.stack([cv2.remap(m, q[..., 0], q[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[:, 0]
                         for m in (self.mx, self.my)], 1)
