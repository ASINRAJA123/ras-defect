"""Draws rows, boxes and defects on the camera picture."""
import time

import cv2
import numpy as np

from .settings import DEFECTS

RED, YELLOW, GREEN, GREY, DARK, ORANGE = (40, 40, 225), (0, 175, 235), (80, 175, 60), (150, 150, 150), (12, 12, 12), (1, 72, 255)
ALARM = {"red": RED, "yellow": YELLOW}


def tag(f, text, x, y, color, scale=.75, th=2):
    (w, h), _ = cv2.getTextSize(text, 0, scale, th)
    x, y = int(np.clip(x, 4, f.shape[1] - w - 14)), int(np.clip(y, h + 10, f.shape[0] - 10))
    cv2.rectangle(f, (x - 7, y - h - 8), (x + w + 7, y + 9), color, -1)
    cv2.putText(f, text, (x, y), 0, scale, (255, 255, 255), th, cv2.LINE_AA)


def stamp(f, t):
    """Writes date and time of this computer over the camera's own clock, which may be wrong."""
    cv2.rectangle(f, (36, 48), (640, 108), (0, 0, 0), -1)
    cv2.putText(f, time.strftime("%d-%m-%Y  %H:%M:%S", time.localtime(t)), (50, 92), 0, 1.35, (255, 255, 255), 3, cv2.LINE_AA)


def bgr(yuv):
    return cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420)


class Painter:
    def __init__(self, cam, engine):
        self.cam, self.e = cam, engine

    def camera(self, p, A):
        """Cloth pixels -> camera pixels."""
        p = np.asarray(p, np.float32)
        return self.cam.to_camera(np.c_[p @ A[0, :2] + A[0, 2], p[:, 1]])

    def box(self, f, r, A, color, th, grow=0):
        H = self.e.H
        x0, x1 = r[0] - grow, r[2] + grow
        y0, y1 = np.clip([r[1] - grow, r[3] + grow], 1, H - 2)
        if y1 - y0 < 3:
            return None
        xs = np.linspace(x0, x1, 6)
        p = self.camera([(x, y0) for x in xs] + [(x, y1) for x in xs[::-1]], A)
        cv2.polylines(f, [np.round(p).astype(np.int32)], True, color, th, cv2.LINE_AA)
        return p

    def defect(self, f, d, alarm, Y, A):
        """Marks one defect. Returns its box in camera pixels, or None when it is out of view."""
        top, col, out = Y - self.e.P * (d.row_key + 1), ALARM[alarm], []
        if d.line is not None:
            p = d.line + [0, top]
            p = p[(p[:, 1] > 8) & (p[:, 1] < self.e.H - 8)]
            if len(p) > 4:
                q = self.camera(np.r_[p - [0, 8], (p + [0, 8])[::-1]], A)
                cv2.polylines(f, [np.round(q).astype(np.int32)], True, col, 3, cv2.LINE_AA)
                out.append(q)
        elif d.shape:                                      # a mark of any form: draw its outline
            for c in d.shape:
                c = c + [0, top]
                if c[:, 1].max() > 4 and c[:, 1].min() < self.e.H - 4:
                    q = self.camera(np.c_[c[:, 0], np.clip(c[:, 1], 2, self.e.H - 3)], A)
                    cv2.polylines(f, [np.round(q).astype(np.int32)], True, col, 3, cv2.LINE_AA)
                    out.append(q)
        else:
            for x0, y0, x1, y1 in d.rects:
                q = self.box(f, (x0, y0 + top, x1, y1 + top), A, col, 3, 4)
                if q is not None:
                    out.append(q)
        if not out:
            return None
        q = np.concatenate(out)
        a, b = q.min(0), q.max(0)
        word = "row" if self.e.cross else "section"
        tag(f, f"{DEFECTS[d.kind][0].upper()}  {word} {d.row}{f'-{d.row_end}' if d.row_end > d.row else ''}  {d.place}", a[0], a[1] - 14, col, .7)
        return float(a[0]), float(a[1]), float(b[0]), float(b[1])

    def live(self, f, alarms, state, name, mismatch=False):
        e = self.e
        if mismatch:                                       # a grid of the wrong pattern only confuses
            tag(f, "CLOTH DOES NOT MATCH THE PATTERN", 560, 560, RED, 1.1)
        elif e.first_row is not None and not e.covered:
            Y, A = e.track.Y, e.track.shape()
            for k, r in sorted(e.rows.items()):
                b = Y - e.P * k
                a = b - e.P
                if min(b, e.H - 1) - max(a, 1) < 14:
                    continue
                col = RED if r.state == "defect" else GREEN
                if e.cross:
                    for c0, c1 in e.cols:
                        self.box(f, (e.x0 + c0 + 5, a + 5, e.x0 + c1 - 5, b - 5), A, col, 1)
                else:
                    self.box(f, (e.x0 + 6, a + 4, e.x0 + e.wc - 6, b - 4), A, (190, 190, 190), 1)
                q = self.camera([(max(e.x0 - 4, 2), (max(a, 2) + min(b, e.H - 4)) / 2)], A)[0]
                tag(f, f"{'ROW' if e.cross else 'SEC'} {e.number(k)}", q[0] - 150, q[1] + 8, RED if r.state == "defect" else DARK, .65)
            for d, alarm in alarms:
                self.defect(f, d, alarm, Y, A)
        elif e.covered:
            tag(f, "VIEW BLOCKED", 820, 560, YELLOW, 1.1)
        tag(f, state, 1180, 1010, {"RUNNING": (60, 150, 40), "STOPPED": RED}.get(state, (110, 110, 110)), 1.0)
        tag(f, name, 1180, 1058, DARK, .7)
        return f
