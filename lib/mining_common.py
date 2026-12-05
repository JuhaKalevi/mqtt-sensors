import os, time

XMRIG_MODES = {
    "auto": "Auto",
    "auto_manual": "Auto (Manual Intensity)",
    "on": "Force On",
    "on_manual": "Force On (Manual Intensity)",
    "off": "Force Off",
}
WILDRIG_MODES = {
    "auto": "Auto",
    "on": "Force On",
    "off": "Force Off",
}
BREAK_EVEN = 1.0
WARMUP_SEC = 60.0
MIN_DWELL_SEC = 300.0
INPUT_STALE_SEC = 180.0
AUTO = {"auto", "auto_manual"}
FORCE_ON = {"on", "on_manual"}
AUTO_INTENSITY = {"auto", "on"}


def load_mode(path, key, modes):
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        name, _, value = line.strip().partition("=")
        if name.strip() == key:
            value = value.strip()
            if value not in modes:
                raise SystemExit(f"{path}: {key} must be one of {', '.join(modes)}, got {value!r}")
            return value
    return None

def save_mode(path, key, mode):
    try:
        with open(path) as f:
            lines = [line for line in f.read().splitlines() if line.partition("=")[0].strip() != key]
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines = []
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        f.write("".join(f"{line}\n" for line in lines) + f"{key}={mode}\n")
    os.replace(tmp, path)

class MiningMode:
    def __init__(self, path, key, modes):
        self.path = path
        self.key = key
        self.modes = modes
        self.value = load_mode(path, key, modes)
        self.started = time.monotonic()
        self.acted = None

    def label(self):
        return self.modes.get(self.value)

    def auto(self):
        return self.value in AUTO

    def auto_intensity(self):
        return self.value in AUTO_INTENSITY

    def choose(self, label):
        value = next((k for k, v in self.modes.items() if v == label), None)
        if value is None:
            return False
        save_mode(self.path, self.key, value)
        self.value = value
        self.acted = None
        return True

    def wanted(self, factor, running, now, probe=False):
        if self.value is None:
            return None
        if self.value in FORCE_ON:
            want = True
        elif self.value == "off":
            want = False
        elif self.value in AUTO:
            if factor is None and not probe:
                return None
            want = factor is None or factor >= BREAK_EVEN
            if now - self.started < WARMUP_SEC or (self.acted is not None and now - self.acted < MIN_DWELL_SEC):
                return None
        else:
            return None
        if want == running:
            return None
        self.acted = now
        return want

def on_mode_command(tag, mining_mode, switch, topic, payload):
    if switch != "control":
        print(f"{tag}: ignored {payload!r} on {topic} (mode={switch})", flush=True)
        return False
    try:
        chosen = mining_mode.choose(payload)
    except OSError as err:
        print(f"{tag}: could not save mining mode: {err}", flush=True)
        return False
    if not chosen:
        print(f"{tag}: ignored unknown mining mode {payload!r}", flush=True)
    else:
        print(f"{tag}: mining mode {payload}", flush=True)
    return chosen

def parse_positive(payload):
    try:
        value = float(payload)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0:
        return None
    return value

def parse_number(payload):
    try:
        value = float(payload)
    except (TypeError, ValueError):
        return None
    if value != value:
        return None
    return value

def fresh(seen, now, stale=INPUT_STALE_SEC):
    return seen is not None and now - seen <= stale
