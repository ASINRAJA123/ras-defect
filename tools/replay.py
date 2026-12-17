"""Development tool: checks a recording as fast as possible and prints what was found.
python tools/replay.py <video> <camera> <pattern file> [--learn NAME] [--start S] [--duration S]"""
import argparse
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creozen.camera import Camera
from creozen.engine import Engine
from creozen.learn import Learner
from creozen.machine import Machine
from creozen.pattern import Pattern
from creozen.video import FFmpegReader

a = argparse.ArgumentParser()
a.add_argument("video")
a.add_argument("camera")
a.add_argument("pattern")
a.add_argument("--learn")
a.add_argument("--start", type=float, default=0)
a.add_argument("--duration", type=float)
a = a.parse_args()
mm = lambda s: "%d:%04.1f" % divmod(s, 60)
cam = Camera(a.camera)
mc = Machine(cam)
learner = Learner(cam, a.learn) if a.learn else None
eng = None if learner else Engine(cam, Pattern.from_bytes(Path(a.pattern).read_bytes()))
n, work, found, state, t = 0, 0.0, [], None, 0
for t, f in FFmpegReader(a.video, cam.size, 5.0, color=True, start=a.start, duration=a.duration):
    c0 = time.perf_counter()
    pic = cam.straighten(f)
    e = eng or (learner.engine if learner else None)
    edges = cam.info["cotton"] if e is None else (int(e.pat.lines[0]), int(e.pat.lines[-1]))
    y = e.track.Y if e and e.cross and not e.covered else None
    feed = mc.update(f[:cam.size[1]], pic[0], t, edges, y)
    if learner:
        had = learner.engine
        learner.feed(pic, t, mc.state, feed)
        if learner.engine and not had:
            p = learner.pattern_draft
            print(f"geometry at {mm(t)}: {p.kind} period {p.period} lines {np.round(p.lines).astype(int).tolist()} sign {p.sign.astype(int).tolist()} swing {p.swing} cross {learner.strength:.1f}", flush=True)
        if learner.pattern:
            p = learner.pattern
            Path(a.pattern).write_bytes(p.to_bytes())
            print(f"learned at {mm(t)} (running {learner.used:.0f}s): {p.kind}, row {p.period}, lines {np.round(p.lines).astype(int).tolist()}, "
                  f"sign {p.sign.astype(int).tolist()}, swing {p.swing}, match {p.match:.2f}, cross strength {learner.strength:.1f}")
            print("  line_ref", p.line_ref.round(1).tolist() if p.line_ref is not None else None)
            for d in learner.checked_rows(None)[0]:
                print("  while learning:", mm(d.t), d.kind, "row", d.row, d.place, round(d.strength, 2))
            break
    else:
        for d in eng.process(pic, t, feed):
            found.append(d)
            print(f"{mm(t)} {d.kind:15s} row {d.row:4d} {d.place:22s} {d.strength:.2f}", flush=True)
    if mc.state != state:
        state = mc.state
        print(f"   [{mm(t)}] {state} since {mm(mc.since or 0)} ({mc.why}) speed {mc.speed:.1f}", flush=True)
    work += time.perf_counter() - c0
    n += 1
if eng:
    for d in eng.finish(t):
        found.append(d)
        print(f"end {d.kind} row {d.row} {d.place} {d.strength:.2f}")
    print(Counter(d.kind for d in found), Counter(s for _, s, _, _ in eng.done), "Y", eng.track.Y, "relocks", eng.track.relocks)
print(f"{n} pictures, {1000 * work / max(n, 1):.1f} ms each")
