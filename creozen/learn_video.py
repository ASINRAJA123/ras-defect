"""Learns a pattern from an uploaded video of the same fixed camera. Started by the web server; runs with low priority."""
import json
import os
import sys
import time

import cv2

from . import db
from .camera import Camera
from .learn import LearnError, Learner
from .machine import Machine
from .video import FFmpegReader


def main(path, name):
    if hasattr(os, "nice"):
        os.nice(15)                                        # the live inspection always goes first
    cv2.setNumThreads(1)
    c = db.connect()
    s = db.settings(c)
    out = dict(name=name, progress=0.0, done=False, error="")

    def tell(**k):
        out.update(k)
        db.write(db.RUN / "learn_video.json", json.dumps(out).encode())
    last = 0
    try:
        cam = Camera(s["camera_profile"])
        machine, learner = Machine(cam, s["stop_after_s"]), Learner(cam, name, 5, s["warmup_s"])
        for t, f in FFmpegReader(path, cam.size, 5, color=True, safe=True):
            pic, e = cam.straighten(f), learner.engine
            edges = (int(e.pat.lines[0]), int(e.pat.lines[-1])) if e else cam.info["cotton"]
            feed = machine.update(f[:cam.size[1]], pic[0], t, edges, e.track.Y if e and e.cross and not e.covered else None)
            learner.feed(pic, t, machine.state, feed)
            if learner.pattern:
                break
            if time.time() - last > 1:
                last = time.time()
                tell(progress=round(learner.progress, 3))
        if not learner.pattern:
            raise LearnError(f"The video has only {learner.used:.0f} seconds of running cloth. At least {s['warmup_s']} are needed.")
        pid = db.add_pattern(c, learner.pattern)
        db.event(c, "info", f"Pattern '{learner.pattern.name}' learned from a video")
        tell(done=True, progress=1.0, id=pid, kind=learner.pattern.kind, name=learner.pattern.name)
    except LearnError as e:
        tell(done=True, error=str(e))
    except RuntimeError:
        tell(done=True, error="This file is not a video that can be read")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
