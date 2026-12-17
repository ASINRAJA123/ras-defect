"""Makes the reference for "camera moved": python tools/make_still.py <video> <camera profile>"""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

video, name = sys.argv[1:3]
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from creozen.still import _edges  # noqa: E402

d = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video]))
F = []
for t in np.linspace(5, d - 10, 60):
    b = subprocess.check_output(["ffmpeg", "-v", "error", "-ss", f"{t:.1f}", "-i", video, "-frames:v", "1", "-vf", "scale=960:540:flags=area", "-pix_fmt", "gray", "-f", "rawvideo", "-"])
    F.append(np.frombuffer(b, np.uint8).reshape(540, 960))
F = np.array(F, np.float32)
med = np.median(F, 0)
spread = np.median(np.abs(F - med), 0)
h = np.abs(cv2.GaussianBlur(med, (0, 0), 1) - cv2.GaussianBlur(med, (0, 0), 5))
still = (cv2.blur(spread, (9, 9)) < 4).astype(np.uint8)
busy = cv2.dilate((h > 5).astype(np.uint8), np.ones((7, 7), np.uint8))
cloth = cv2.morphologyEx((med > 120).astype(np.uint8), cv2.MORPH_OPEN, np.ones((61, 61), np.uint8))
cloth = cv2.dilate(cloth, np.ones((41, 41), np.uint8))
mask = still & busy & (1 - cloth)
mask[:52, :330] = 0                                        # clock text of the camera
mask[470:515, 680:830] = 0                                 # camera name
np.savez_compressed(ROOT / "cameras" / f"{name}_still.npz", edges=np.round(_edges(med) * mask * 8).astype(np.int8), mask=mask)      # only the lines that are compared, no photo
print(name, "fixed area", f"{mask.mean():.1%}")
cv2.imwrite(sys.argv[3], np.hstack([med.astype(np.uint8), mask * 255])) if len(sys.argv) > 3 else None
