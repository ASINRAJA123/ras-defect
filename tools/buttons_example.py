"""The two buttons at the machine: REAL defect / FALSE alarm. They give the accuracy in the master table.
Fill in pressed(); the rest is ready.   python3 buttons_example.py          Try it without buttons:   python3 buttons_example.py real"""
import json
import sys
import time
import urllib.error
import urllib.request

UNIT = "http://127.0.0.1:8080"

# Example:  from gpiozero import Button
#           real, false = Button(5), Button(6)


def pressed():
    """Return "real", "false" or None."""
    return None                              # "real" if real.is_pressed else "false" if false.is_pressed else None


def send(answer, alarm=None, pressed_at=None):
    """Without a number the answer belongs to the newest alarm. With alarm=42 it belongs to alarm 42 (the "id" in /api/alarms)."""
    d = {"answer": answer}
    if alarm is not None:
        d["alarm"] = alarm
    if pressed_at is not None:
        d["time"] = pressed_at
    q = urllib.request.Request(UNIT + "/api/button", json.dumps(d).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(q, timeout=3) as r:
            print(json.load(r))
    except urllib.error.HTTPError as e:
        print("not stored:", e.read().decode())


if len(sys.argv) > 1:
    send(sys.argv[1])
else:
    while True:
        a = pressed()
        if a:
            try:
                send(a)
            except OSError as e:
                print("The unit does not answer:", e)
            while pressed():                 # one press = one answer
                time.sleep(.05)
        time.sleep(.05)
