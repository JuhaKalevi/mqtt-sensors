#!/usr/bin/env python3
import os

def load_dotenv(path=".env"):
    if not os.path.isfile(path):
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

def env_raw(name):
    load_dotenv()
    val = os.getenv(name)
    return "" if val is None else val.strip()

def env_str(name, default=""):
    return env_raw(name) or default

def env_required(name):
    val = env_raw(name)
    if not val:
        raise SystemExit(f"{name} is required")
    return val

def env_int(name, default):
    val = env_raw(name)
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        raise SystemExit(f"{name} must be an integer, got {val!r}")

def env_float(name, default):
    val = env_raw(name)
    if not val:
        return default
    try:
        return float(val)
    except ValueError:
        raise SystemExit(f"{name} must be a number, got {val!r}")

def env_choice(name, allowed, default):
    val = env_raw(name) or default
    if val not in allowed:
        raise SystemExit(f"{name} must be one of {', '.join(allowed)}, got {val!r}")
    return val

def env_on(name, default=True):
    val = env_raw(name).lower()
    if not val:
        return default
    if val in ("1", "on", "true", "yes"):
        return True
    if val in ("0", "off", "false", "no"):
        return False
    raise SystemExit(f"{name} must be on or off, got {val!r}")

_COMBINE = {
    "avg": lambda values: sum(values) / len(values),
    "max": max,
    "min": min,
}

def price_combine(pair, default="avg"):
    name = f"{pair}_PRICE_COMBINE"
    mode = env_choice(name, ("avg", "max", "min", "off"), default)
    if mode == "off":
        return None
    title = "Price" if mode == "avg" else f"Price ({mode})"
    return mode, title, _COMBINE[mode]
