"""FFmpeg video input/output. Decoding, frame-rate reduction and cropping all happen inside FFmpeg."""
import queue
import subprocess
import threading
import time
from collections import deque

import numpy as np


def is_live(source):
    return "://" in source and not source.startswith("file:")


class FFmpegReader:
    """Iterate over (time_in_seconds, frame).

    Files: every frame is delivered, in order.
    Live cameras: only the newest frame is kept, so processing never falls behind,
    and the connection is reopened when the camera stops sending.
    """

    def __init__(self, source, size, fps=5.0, crop_rows=None, color=False, decoder=None,
                 hwaccel=None, start=0.0, duration=None, stall_timeout=10.0, ticks=False, safe=False, ffmpeg="ffmpeg"):
        self.source, self.fps, self.live = source, fps, is_live(source)
        self.width, self.full_height = size
        self.rows = crop_rows or (0, self.full_height)
        self.height = self.rows[1] - self.rows[0]
        # colour = planar yuv420p: full-size brightness, then the two half-size colour planes
        self.shape = (self.height * 3 // 2, self.width) if color else (self.height, self.width)
        self.bytes = int(np.prod(self.shape))
        self.color, self.decoder, self.hwaccel, self.ffmpeg = color, decoder, hwaccel, ffmpeg
        self.start, self.duration, self.stall_timeout = start, duration, stall_timeout
        self.ticks = ticks              # live: also yield (time, None) every second without a picture
        self.safe = safe                # file came from outside: allow only plain video files
        self.reconnects = 0
        self.dropped = 0
        self._proc = None
        self._stop = threading.Event()
        self._errors = deque(maxlen=5)

    def _command(self):
        c = [self.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error"]
        if self.hwaccel:
            c += ["-hwaccel", self.hwaccel]
        if self.live:
            if self.source.lower().startswith("rtsp"):
                c += ["-rtsp_transport", "tcp"]
            c += ["-fflags", "nobuffer", "-flags", "low_delay"]
        elif self.start:
            c += ["-ss", str(self.start)]
        if self.decoder:
            c += ["-c:v", self.decoder]
        if self.safe:
            c += ["-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm,mpegts,avi,mpeg"]
        c += ["-i", self.source]
        if self.duration:
            c += ["-t", str(self.duration)]
        # scale is a no-op when the camera already sends the calibrated size
        vf = (f"fps={self.fps},scale={self.width}:{self.full_height},"
              f"crop={self.width}:{self.height}:0:{self.rows[0]}")
        return c + ["-an", "-sn", "-vf", vf, "-pix_fmt", "yuv420p" if self.color else "gray",
                    "-f", "rawvideo", "pipe:1"]

    def _open(self):
        self._proc = subprocess.Popen(self._command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      bufsize=self.bytes)
        threading.Thread(target=self._drain, args=(self._proc,), daemon=True).start()

    def _drain(self, proc):
        for line in proc.stderr:
            text = line.decode(errors="replace").strip()
            self._errors.append(text.replace(self.source, "<source>"))  # the URL may hold a password

    def _read(self):
        b = self._proc.stdout.read(self.bytes)
        return np.frombuffer(b, np.uint8).reshape(self.shape) if len(b) == self.bytes else None

    def last_error(self):
        return self._errors[-1] if self._errors else "no message from FFmpeg"

    def _kill(self):
        p = self._proc
        if p and p.poll() is None:
            p.kill()
        if p:
            p.wait()

    def close(self):
        self._stop.set()
        self._kill()

    def __iter__(self):
        return self._live() if self.live else self._file()

    def _file(self):
        self._open()
        i = 0
        while not self._stop.is_set():
            f = self._read()
            if f is None:
                break
            yield self.start + i / self.fps, f
            i += 1
        code = self._proc.wait()
        if not self._stop.is_set() and (i == 0 or code != 0):
            time.sleep(.1)
            raise RuntimeError(f"FFmpeg stopped after {i} frames: {self.last_error()}")

    def _live(self):
        box = queue.Queue(maxsize=1)
        beat = [time.monotonic()]

        def pump():
            tries, last, same = 0, None, None
            while not self._stop.is_set():
                beat[0] = time.monotonic()
                self._open()
                got = False
                while not self._stop.is_set():
                    f = self._read()
                    if f is None:
                        break
                    now = time.monotonic()
                    look = f[7::31, 5::23].copy()        # a real camera picture always has some noise
                    if last is None or not np.array_equal(look, last):
                        last, same = look, now
                    elif now - same > 2 * self.stall_timeout:
                        self._errors.append("the picture is frozen")
                        last = None
                        break
                    got, beat[0] = True, now
                    try:
                        box.get_nowait()
                        self.dropped += 1
                    except queue.Empty:
                        pass
                    box.put((beat[0], f))
                self._kill()
                if self._stop.is_set():
                    return
                self.reconnects += 1
                tries = 0 if got else tries + 1
                wait = (1, 2, 5)[min(tries, 2)]
                print(f"[video] camera lost ({self.last_error()}), reconnecting in {wait:.0f}s", flush=True)
                self._stop.wait(wait)

        threading.Thread(target=pump, daemon=True).start()
        t0 = time.monotonic()
        while not self._stop.is_set():
            try:
                t, f = box.get(timeout=1.0)
            except queue.Empty:
                if time.monotonic() - beat[0] > self.stall_timeout:
                    beat[0] = time.monotonic()
                    if self._proc and self._proc.poll() is None:
                        self._errors.append("no picture for too long")
                        self._proc.kill()  # frozen stream: pump() reopens it
                if self.ticks:
                    yield time.monotonic() - t0, None
                continue
            if self.duration and t - t0 > self.duration:
                return
            yield t - t0, f


class FFmpegWriter:
    def __init__(self, path, size, fps, encoder="libx264", ffmpeg="ffmpeg"):
        extra = ["-preset", "veryfast", "-crf", "23"] if encoder == "libx264" else ["-b:v", "6M"]
        self._p = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{size[0]}x{size[1]}", "-r", str(fps), "-i", "pipe:0", "-c:v", encoder, *extra,
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", path], stdin=subprocess.PIPE)

    def write(self, frame):
        self._p.stdin.write(frame.tobytes())

    def close(self):
        self._p.stdin.close()
        if self._p.wait() != 0:
            raise RuntimeError("FFmpeg could not finish the output video")
