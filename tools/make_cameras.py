"""Writes the two camera profiles (straightening map + where the bars and the cotton are)."""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent.parent
OLD = HERE.parent
(HERE / "cameras").mkdir(exist_ok=True)
K = 1.0567


def pts(q):
    return [[round(x * K), round(y * K)] for x, y in q]


z = np.load(OLD / "cloth_inspector/cameras/line1.npz")
np.savez_compressed(HERE / "cameras/line1.npz", mx=z["mx"], my=z["my"])
z = np.load(OLD / "quilt_inspector/calibration.npz")
np.savez_compressed(HERE / "cameras/line1_15dec.npz", mx=z["mx"], my=z["my"])

line1 = {
    "name": "Line 1 (fixed camera)", "size": [1920, 1080], "lean": None, "cotton": [88, 1120],
    "rod": [{"box": [400, 8, 540, 56], "limit": 3.75}, {"box": [1670, 62, 1840, 150], "limit": 3.3}],
    "bars": [
        {"top": pts([(310, 316), (750, 290), (950, 288), (1210, 293), (1565, 308)]),
         "bottom": pts([(335, 357), (715, 338), (950, 336), (1170, 337), (1550, 349)]), "x": [420, 1600], "limit": 5.3},
        {"top": pts([(200, 832), (690, 865), (900, 867), (1240, 850), (1670, 797)]),
         "bottom": pts([(230, 888), (680, 923), (900, 924), (1250, 906), (1700, 843)]), "x": [420, 1600], "limit": 3.04}],
}
old = {
    "name": "Line 1 (temporary camera, 15 Dec)", "size": [1920, 1080], "cotton": [76, 806],
    "lean": [[0, 8, 20, 30, 38, 48, 60], [-.01, -.03, -.01, .01, .03, .095, .085]],
    "rod": [{"box": [110, 98, 250, 132], "limit": 4.96}, {"box": [1560, 165, 1700, 215], "limit": 4.68}], "bars": [],
}
for name, d in (("line1", line1), ("line1_15dec", old)):
    (HERE / f"cameras/{name}.json").write_text(json.dumps(d, indent=1), encoding="utf-8")
print("camera profiles written")
