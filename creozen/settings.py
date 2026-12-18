"""Every setting the operator can change, with its safe range. The web page is built from this list."""
import re

# kind: (name on screen, default alarm, explanation)
DEFECTS = {
    "missing_stitch": ("Missing stitch", "red", "A stitch line is not there"),
    "stitch_gap": ("Stitch gap", "red", "A short piece of stitch is missing"),
    "extra_line": ("Extra / double stitch", "red", "A stitch line where the pattern has none"),
    "cloth_join": ("Cloth join", "red", "A stitch over the full width where two cloths are joined"),
    "heavy_stitch": ("Heavy stitch", "yellow", "A stitch much darker or wider than normal"),
    "fold": ("Fold / V mark", "red", "A long, thin dark line of any shape. Soft shadows are left out"),
    "stain": ("Stain", "red", "A really dark area: dirt or oil. Soft shadows are left out"),
    "black_spot": ("Black spot", "red", "A small, very dark spot"),
    "colour_stain": ("Colour stain", "red", "Purple or any other colour on white cloth"),
    "wrinkle": ("Wrinkle / puffy cotton", "yellow", "A soft dark mark, often only loose cloth"),
    "open_edge": ("Open edge", "yellow", "The edge stitch line is hidden, missing or has opened into two. A visible edge line is no defect, also when it is wavy or cotton lies beside it"),
    "no_filling": ("No filling", "red", "Many stitch lines are flat at the same place: the cotton filling is missing"),
}
# sensitivity 1 (only strong defects) .. 5 (also weak ones): factor on the limit
FACTOR = {1: 1.6, 2: 1.25, 3: 1.0, 4: .85, 5: .7}


def _schema():
    g = [
        dict(group="General", items=[
            dict(key="agree_percent", label="Mark must be seen at", unit="% of heights", type="int", default=75, min=50, max=100,
                 help="Your 75 % rule. Higher = fewer false alarms, but weak marks can be missed."),
            dict(key="stop_after_s", label="Show STOPPED after", unit="seconds", type="int", default=10, min=5, max=120,
                 help="How long nothing may move before the machine counts as stopped."),
            dict(key="stop_warn_min", label="Warn when stopped longer than", unit="minutes", type="int", default=10, min=1, max=240,
                 help="Shows a warning on the live page."),
            dict(key="auto_pattern", label="Change the pattern by itself", type="bool", default=True,
                 help="When another saved pattern fits the cloth clearly better, the unit changes to it and starts a new job."),
            dict(key="warmup_s", label="Learning time for a new pattern", unit="seconds of running cloth", type="int", default=120, min=80, max=600,
                 help="Longer is safer. Stopped time is not counted."),
            dict(key="mark_min_size", label="Smallest mark", unit="(1 = small, 5 = large)", type="int", default=3, min=1, max=5,
                 help="For folds, stains and wrinkles. Black spots have their own check."),
        ]),
        dict(group="Shifts", items=[
            dict(key="shifts", label="Shifts per day", unit="", type="int", default=2, min=1, max=3, help="Used in the master table. A shift over midnight counts for the day on which it starts."),
            dict(key="shift_a", label="Shift 1 starts at", type="time", default="06:00", help="Start of the first shift."),
            dict(key="shift_b", label="Shift 2 starts at", type="time", default="14:00", help="Only used with 2 or 3 shifts."),
            dict(key="shift_c", label="Shift 3 starts at", type="time", default="22:00", help="Only used with 3 shifts."),
            dict(key="shift_end", label="Last shift ends at", type="time", default="22:00", help="Only used with 1 or 2 shifts. After this time a standing machine is not counted as idle."),
        ]),
        dict(group="Saving", items=[
            dict(key="keep_days", label="Keep defect pictures for", unit="days", type="int", default=60, min=1, max=730, help="Older pictures are deleted."),
            dict(key="max_gb", label="Most disk space for pictures", unit="GB", type="int", default=10, min=1, max=2000,
                 help="When full, the oldest pictures are deleted first."),
        ]),
        dict(group="Camera", items=[
            dict(key="camera_url", label="Camera address", type="secret", default="", help="Example: rtsp://user:password@192.168.1.64:554/Streaming/Channels/101"),
            dict(key="camera_profile", label="Camera position", type="camera", default="line1", help="Change only when the camera was moved and measured again."),
            dict(key="fps", label="Pictures checked per second", type="int", default=5, min=3, max=10, unit="", help="5 is tested. Lower it if the Pi is too slow."),
            dict(key="decoder", label="Video decoder", type="choice", default="", choices=["", "h264_v4l2m2m"],
                 help="Raspberry Pi 4: h264_v4l2m2m is faster. Raspberry Pi 5: leave empty."),
        ]),
    ]
    for k, (name, alarm, text) in DEFECTS.items():
        g.append(dict(group="Defects", sub=name, kind=k, help=text, items=[
            dict(key=f"{k}.on", label="Check", type="bool", default=k != "wrinkle"),
            dict(key=f"{k}.alarm", label="Alarm", type="choice", default=alarm, choices=["red", "yellow"]),
            dict(key=f"{k}.sensitivity", label="Sensitivity", type="int", default=3, min=1, max=5)]))
    return g


SCHEMA = _schema()
ITEMS = {i["key"]: i for g in SCHEMA for i in g["items"]}
DEFAULTS = {k: i["default"] for k, i in ITEMS.items()}


def clean(key, value, cameras=()):
    """Returns a safe value or raises ValueError."""
    i = ITEMS.get(key)
    if i is None:
        raise ValueError("unknown setting")
    t = i["type"]
    if t == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
            raise ValueError(f"{i['label']}: a whole number is needed")
        if not i["min"] <= value <= i["max"]:
            raise ValueError(f"{i['label']}: must be between {i['min']} and {i['max']}")
        return int(value)
    if t == "bool":
        if not isinstance(value, bool):
            raise ValueError("on or off is needed")
        return value
    if t == "choice":
        if value not in i["choices"]:
            raise ValueError(f"{i['label']}: not a valid choice")
        return value
    if t == "time":
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value)):
            raise ValueError(f"{i['label']}: a time like 06:00 is needed")
        return value
    if t == "camera":
        if value not in cameras:
            raise ValueError("unknown camera position")
        return value
    value = str(value).strip()
    if value and not value.lower().startswith(("rtsp://", "rtsps://", "http://", "https://", "tcp://")):
        raise ValueError("the camera address must start with rtsp://")
    if len(value) > 400 or any(ord(c) < 33 for c in value):
        raise ValueError("the camera address is not valid")
    return value


def limits(s):
    """Turns the simple settings into the engine's limits."""
    from .engine import Limits                                 # here, because the online page has no image tools
    d, f = Limits(), {k: FACTOR[s[f"{k}.sensitivity"]] for k in DEFECTS}
    return Limits(
        missing_ratio=min(d.missing_ratio / f["missing_stitch"], .6), gap_ratio=min(d.gap_ratio / f["stitch_gap"], .5),
        line_ratio=min(d.line_ratio / f["missing_stitch"], .5), line_pieces=d.line_pieces,
        extra_contrast=d.extra_contrast * f["extra_line"], extra_length=d.extra_length,
        heavy_ratio=1 + (d.heavy_ratio - 1) * f["heavy_stitch"],
        mark_dark=d.mark_dark * min(f["fold"], f["wrinkle"]), kind_dark={k: d.mark_dark * f[k] for k in ("fold", "wrinkle")},
        thin_dark=d.thin_dark * f["fold"], stain_dark=d.stain_dark * f["stain"],
        mark_area=int(d.mark_area * {1: .4, 2: .7, 3: 1, 4: 1.6, 5: 2.5}[s["mark_min_size"]]), fold_width=d.fold_width,
        spot_dark=d.spot_dark * f["black_spot"], spot_dark_line=d.spot_dark_line * f["black_spot"],
        colour=d.colour * f["colour_stain"], edge_line=1 - (1 - d.edge_line) * f["open_edge"], agree=s["agree_percent"] / 100)
