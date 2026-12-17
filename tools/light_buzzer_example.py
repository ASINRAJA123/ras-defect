"""Light and buzzer for the Creozen unit. Fill in red(), yellow() and off(); the rest is ready.
Runs on the same Raspberry Pi:  python3 light_buzzer_example.py
(From another device use http://<address of the Pi>:8080)"""
import json
import time
import urllib.request

UNIT = "http://127.0.0.1:8080"
RED_SECONDS, YELLOW_SECONDS = 10, 3

# Example for a relay board:
#   from gpiozero import LED, Buzzer
#   red_light, yellow_light, buzzer = LED(17), LED(27), Buzzer(22)


def red():
    print("RED light and buzzer ON")        # red_light.on(); buzzer.beep()


def yellow():
    print("YELLOW light ON")                # yellow_light.on()


def off():
    print("all OFF")                        # red_light.off(); yellow_light.off(); buzzer.off()


def ask(after):
    url = UNIT + "/api/alarms" + ("" if after is None else f"?after={after}")
    with urllib.request.urlopen(url, timeout=3) as r:
        return json.load(r)


last, until, level = None, 0.0, 0           # level: 0 off, 1 yellow, 2 red
off()
while True:
    try:
        d = ask(last)                       # the first time: only the newest number, so old defects give no alarm
        last = d["last"]
        for a in d["alarms"]:
            print(f"{a['name']}  row {a['row']}  {a['place']}")
            new = 2 if a["alarm"] == "red" else 1
            if new > level:
                red() if new == 2 else yellow()
                level = new
            if new >= level:
                until = time.monotonic() + (RED_SECONDS if new == 2 else YELLOW_SECONDS)
    except (OSError, ValueError) as e:
        print("The unit does not answer, trying again:", e)
    if level and time.monotonic() > until:
        off()
        level = 0
    time.sleep(1)
