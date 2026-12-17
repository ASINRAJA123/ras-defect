"""A saved pattern: where the stitch lines are and how normal cloth looks."""
import io
import json
import re
import time
from dataclasses import dataclass, field

import numpy as np

KINDS = ("box", "vertical", "horizontal")


@dataclass
class Pattern:
    name: str
    camera: str
    kind: str
    lines: np.ndarray                 # x of every line along the cloth (first and last = edge lines)
    sign: np.ndarray                  # +1 bright line, -1 dark line
    period: float                     # row height in straightened pixels (vertical: section length)
    swing: tuple                      # sideways range seen while learning
    seam_ref: np.ndarray = None       # normal strength of every piece of a cross seam
    line_ref: np.ndarray = None       # normal strength [line, height zone]
    line_pos: np.ndarray = None       # normal sideways offset [line]
    normal: np.ndarray = None         # normal cloth brightness [zone, y, x], half size
    match: float = 0.0                # how well the lines fit on good cloth
    created: float = field(default_factory=time.time)

    ARRAYS = ("lines", "sign", "seam_ref", "line_ref", "line_pos", "normal")

    def to_bytes(self):
        meta = dict(format=1, name=self.name, camera=self.camera, kind=self.kind, period=float(self.period),
                    swing=[float(v) for v in self.swing], match=float(self.match), created=self.created)
        b = io.BytesIO()
        np.savez_compressed(b, meta=np.frombuffer(json.dumps(meta).encode(), np.uint8),
                            **{k: np.asarray(getattr(self, k), np.float32) for k in self.ARRAYS
                               if getattr(self, k) is not None})
        return b.getvalue()

    @classmethod
    def from_bytes(cls, data):
        """Raises ValueError for anything that is not a healthy pattern file."""
        try:
            z = np.load(io.BytesIO(data), allow_pickle=False)
            m = json.loads(bytes(z["meta"]).decode())
            a = {k: z[k] for k in cls.ARRAYS if k in z.files}
            p = cls(name=str(m["name"])[:60], camera=re.sub(r"[^\w-]", "", str(m["camera"])), kind=m["kind"],
                    period=float(m["period"]), swing=tuple(map(float, m["swing"])), match=float(m["match"]),
                    created=float(m["created"]), **a)
        except Exception as e:
            raise ValueError("this is not a pattern file") from e
        ok = (p.kind in KINDS and p.lines.ndim == 1 and 2 <= len(p.lines) <= 60 and p.sign.shape == p.lines.shape
              and np.isfinite(p.lines).all() and np.all(np.diff(p.lines) > 3) and p.lines[0] >= 0
              and 30 <= p.period <= 400 and len(p.swing) == 2 and -200 < p.swing[0] <= p.swing[1] < 200
              and (p.line_ref is None or p.line_ref.shape == (len(p.lines), 4))
              and (p.line_pos is None or p.line_pos.shape == p.lines.shape)
              and (p.normal is None or (p.normal.ndim == 3 and p.normal.shape[0] == 4)))
        if not ok:
            raise ValueError("the pattern file is damaged")
        return p
