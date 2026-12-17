"""Starts the whole unit and keeps it alive: one inspection process and one web server.
python -m creozen.unit"""
import os
import signal
import subprocess
import sys
import time

from . import db, recorded

HANG = 60                   # seconds without a sign of life before the inspection is started again


class Part:
    def __init__(self, module, args=()):
        self.cmd = [sys.executable, "-u", "-m", module, *args]
        self.name, self.p, self.started, self.wait, self.next = module, None, 0, 1, 0

    def keep(self):
        now = time.monotonic()
        if self.p and self.p.poll() is None:
            if now - self.started > 120:
                self.wait = 1
            return
        if self.p:
            print(f"[unit] {self.name} ended with code {self.p.returncode}, starts again in {self.wait} s", flush=True)
            self.p, self.next, self.wait = None, now + self.wait, min(self.wait * 2, 30)
        if now >= self.next:
            self.p, self.started = subprocess.Popen(self.cmd), now

    def stop(self, kill=False):
        if self.p and self.p.poll() is None:
            self.p.kill() if kill else self.p.terminate()


def first_start(c):
    """A new unit begins with the patterns that came with it."""
    if db.get(c, "installed"):
        return
    from pathlib import Path
    from .pattern import Pattern
    for f in sorted((Path(__file__).resolve().parent.parent / "patterns").glob("*.pattern")):
        db.add_pattern(c, Pattern.from_bytes(f.read_bytes()))
    db.put(c, "installed", time.time())


def wait_for_clock(most=90):
    """A Raspberry Pi has no clock of its own: after a power cut it starts with an old time until the network tells the right one.
    Waits for that, so that no running time or defect is stored with a wrong time. Without network it goes on after `most` s."""
    sync, t0 = "/run/systemd/timesync", time.monotonic()
    if not os.path.isdir(sync):                                # another computer
        return
    while not os.path.exists(sync + "/synchronized") and time.monotonic() - t0 < most:
        time.sleep(.5)
    print(f"[unit] clock checked after {time.monotonic() - t0:.0f} s", flush=True)


def main():
    wait_for_clock()
    c = db.connect()
    first_start(c)
    recorded.add(c)
    parts = [Part("creozen.inspector", sys.argv[1:]), Part("creozen.server")]
    if os.environ.get("MONGODB_URI"):
        parts.append(Part("creozen.cloud"))                    # sends the results to the online page
    status = db.RUN / "status.json"
    quit = []
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: quit.append(1))
    while not quit:
        for p in parts:
            p.keep()
        i = parts[0]
        if i.p and time.monotonic() - i.started > HANG:
            try:
                age = time.time() - status.stat().st_mtime
            except OSError:
                age = HANG + 1
            if age > HANG:
                print("[unit] the inspection hangs, starting it again", flush=True)
                db.event(c, "error", "The inspection did not answer and was started again")
                i.stop(kill=True)
        time.sleep(.5)
    for p in parts:
        p.stop()
    end = time.time() + 15
    while any(p.p and p.p.poll() is None for p in parts) and time.time() < end:
        time.sleep(.1)
    for p in parts:
        p.stop(kill=True)


if __name__ == "__main__":
    main()
