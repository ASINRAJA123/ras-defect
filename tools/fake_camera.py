"""Plays a recording at its real speed on a network port, like a camera.
python tools/fake_camera.py <video> <port> [--loop] [--cut AT:SECONDS ...]
Camera address for the unit: tcp://127.0.0.1:<port>

--cut 300:20  = after 300 s the camera disappears for 20 s (the cloth keeps moving, as in reality)."""
import argparse
import subprocess
import time

p = argparse.ArgumentParser()
p.add_argument("video")
p.add_argument("port", type=int)
p.add_argument("--loop", action="store_true")
p.add_argument("--start", type=float, default=0)
p.add_argument("--cut", action="append", default=[])
a = p.parse_args()
cuts = sorted(tuple(map(float, c.split(":"))) for c in a.cut)
t0, offset = None, a.start
while True:
    c = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-re"] + (["-stream_loop", "-1"] if a.loop else [])
    c += (["-ss", str(offset)] if offset else []) + ["-i", a.video, "-an", "-c:v", "copy", "-f", "mpegts", f"tcp://127.0.0.1:{a.port}?listen=1"]
    q = subprocess.Popen(c)
    print(f"playing from {offset:.0f} s on port {a.port}", flush=True)
    t0 = time.monotonic() - offset + a.start if t0 is None else t0
    while q.poll() is None:
        now = time.monotonic() - t0 + a.start
        if cuts and now >= cuts[0][0]:
            at, long = cuts.pop(0)
            q.kill()
            q.wait()
            print(f"camera cut at {at:.0f} s for {long:.0f} s", flush=True)
            time.sleep(long)
            break
        time.sleep(.1)
    else:
        if q.returncode == 0:
            print("the recording is over", flush=True)
            break
        print(f"the unit disconnected (code {q.returncode}), waiting for it again", flush=True)
        time.sleep(.3)
    offset = time.monotonic() - t0 + a.start
