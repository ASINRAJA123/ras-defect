# Creozen cloth inspection unit

Checks quilted cloth under one fixed camera in real time. Runs on a Raspberry Pi 4 or 5 (4 GB) without a graphics card and without internet.

## Install on the Raspberry Pi

1. Install **Raspberry Pi OS 64-bit** (Bookworm or newer). A USB SSD is safer than an SD card, because pictures are written all day.
2. Get the program: `git clone https://github.com/ASINRAJA123/ras-defect.git`
3. Run `cd ras-defect && sudo bash install_pi.sh`. This step needs internet once.
4. Open `http://<address of the Pi>:8080` on a phone or computer in the same network.
5. Open **Settings**, choose your PIN at once, then **Camera**: enter the address, press *Test this camera*, press *Save*.
   Example: `rtsp://user:password@192.168.1.64:554/Streaming/Channels/101`
6. Open **Patterns** and press *Use* on a saved pattern, or *Learn new pattern*.

After that the unit starts by itself when it gets power, with the last pattern.

**Update later:** in the folder, run `git pull && sudo bash install_pi.sh`. Results, patterns, settings and PIN stay.

## Two recorded days are included

The results of two checked recordings come with the program: Box 9 of 15 December 2026 and Vertical 6 of 16 December 2026 (results and pictures, no videos).
To see them, open **Daily log** and press the button of the day, or choose the date. New live days appear next to them.
A unit that is already installed gets them with the next update; its own results stay.
The unit uses Indian time, also when the Pi itself has another clock zone. Other zone: `sudo ZONE=Europe/London bash install_pi.sh`
Their pictures are deleted after 60 days like all others; change "Keep defect pictures for" in Settings to keep them longer.
To leave them out, delete the folder `recorded_days` before the installation.

## Try it on a PC (Windows, Linux)

Needs Python 3.11 or newer and ffmpeg. Then:

```
pip install -r requirements.txt
python -m creozen.unit
```

Open `http://127.0.0.1:8080`, choose a PIN in Settings and enter the camera address.
Without a camera, play a recording: `python tools/fake_camera.py VIDEO 9991`, camera address `tcp://127.0.0.1:9991`.

Without internet the clock of the Pi is wrong after a power cut. Connect a clock battery (Pi 5) or a network time server.

## Daily use

| Page | What it does |
|---|---|
| Live | Picture with rows and marks, running/stopped, latest defects |
| Daily log | Filter by date. Total machine time, running, idle, defects, accuracy; master table per day, shift and pattern; which pattern ran from when to when (click it to see its defects); all idle times; the full log from start to end with pictures. Mark each defect as *Real* or *False*. CSV files |
| Patterns | Choose, learn, rename, delete, download and upload patterns; learn from a video |
| Settings | Every defect on/off, red/yellow, sensitivity; times; shifts; saving; camera; PIN. The System tab shows temperature, memory, disk |

**Accuracy** counts only alarms that a person checked: real defects ÷ (real defects + false alarms). Defects that the unit did not see are not in this number.

## What happens when something goes wrong

| Problem | What the unit does |
|---|---|
| Camera cut | Shows "Camera lost", tries again after 1, 2 and then every 5 seconds, for ever. Cloth that passed is not called OK |
| Camera picture frozen for 20 s | Connects again |
| Inspection crashes, or hangs for 60 s | Starts again by itself |
| Power cut | Starts again with the last pattern; saved results stay |
| Disk full | Deletes the oldest pictures first |
| Camera moved | Red warning on the Live page |
| Another saved pattern comes | Changes to it by itself after about 13 seconds and starts a new job. These seconds are not checked |
| A cloth that was never learned | Red or yellow warning: learn it once on the Patterns page |
| Somebody in front of the cloth | Covered rows count as "not checked" |

## Times

- New pattern: about 2 minutes of running cloth. Stopped time is not counted.
- Saved pattern, power cut or long camera cut: about 20 seconds.

## Light and buzzer

Run an own small program next to the unit. `tools/light_buzzer_example.py` is ready to use: fill in the pins.
It asks `http://127.0.0.1:8080/api/alarms?after=<last number>` every second. No PIN is needed. Answer:

```
{"last": 42, "machine": "RUNNING", "camera": true,
 "alarms": [{"id": 42, "time": 1797445868.1, "alarm": "red", "kind": "fold", "name": "Fold / V mark", "row": 105, "row_end": 107,
             "place": "box 1-9", "pattern": "Box 9", "picture": "/images/42/marked.jpg"}]}
```

**Buttons real / false:** `tools/buttons_example.py`. A press sends `{"answer": "real"}` or `{"answer": "false"}` to `POST /api/button` (JSON, no PIN).
It belongs to the newest alarm of the last 10 minutes without an answer, or to a certain one with `"alarm": 42`. The accuracy comes from these answers.

The stored data (read only, never write into it): table `defects` in `/var/lib/creozen/creozen.db`, pictures in `/var/lib/creozen/images/<date>/<number>_<defect>/`.

## Limits to know

- Patterns and camera positions belong together. After the camera was moved, its position must be measured again (`tools/make_cameras.py`).
- Two camera positions are included: `line1` (fixed camera) and `line1_15dec` (temporary camera of 15 December).
- The web page has no encryption. Use it only inside the factory network, never directly on the internet.

## For developers

```
python -m creozen.unit                     # whole unit (PC or Pi), page on port 8080
python tools/fake_camera.py VIDEO 9991     # plays a recording like a camera: tcp://127.0.0.1:9991
python tools/replay.py VIDEO CAMERA PATTERN   # checks a recording as fast as possible
cd web && npm install && npm run build     # builds the page into web/dist
```

Folders: `creozen/` program, `web/` page, `cameras/` camera positions, `patterns/` patterns for a new unit, `data/` results (on the Pi: `/var/lib/creozen`).
Service on the Pi: `sudo systemctl status creozen`, messages: `journalctl -u creozen -f`.
Forgotten PIN: `sudo systemctl stop creozen`, then `sudo sqlite3 /var/lib/creozen/creozen.db "DELETE FROM settings WHERE key='pin'"` (needs `sudo apt install sqlite3`), then `sudo systemctl start creozen` and choose a new one at once.

## Online page (Vercel and MongoDB)

The unit works without it. When `/etc/creozen.env` exists on the Pi, the unit also sends its results to MongoDB, and the page on Vercel shows them from anywhere.

    MONGODB_URI=...      # the address from MongoDB Atlas
    CREOZEN_KEY=...      # a long random text, the same on the Pi and on Vercel

On Vercel: the same two values and `CREOZEN_ONLINE_PASSWORD` (the password of the online page). Never write them into this repository.
Online you can do everything except: camera address, camera test, PIN, and uploading files. Without internet the unit goes on checking and sends the rest later.
