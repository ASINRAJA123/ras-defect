"""Checks a complete recording at full speed and stores the result like a live run, with the true times of the recording.
python tools/check_recording.py <video> <camera profile> <pattern name> "<YYYY-MM-DD HH:MM:SS>"      (data folder: CREOZEN_DATA)"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creozen import db, unit

video, camera, pattern, start = sys.argv[1:5]
c = db.connect()
unit.first_start(c)
r = c.execute("SELECT id FROM patterns WHERE name=?", (pattern,)).fetchone()
if r is None:
    sys.exit(f"no pattern with the name {pattern}")
db.put(c, "camera_profile", camera)
db.put(c, "active_pattern", r["id"])
sys.exit(subprocess.call([sys.executable, "-u", "-m", "creozen.inspector", "--video", video, "--start", start, *sys.argv[5:]]))
