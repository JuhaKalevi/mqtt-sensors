#!/usr/bin/env python3

import time, glob, re, json
from lib.mqtt_common import (
    get_machine_id, get_mqtt_settings, make_device, make_power_discovery, make_energy_discovery,
    create_client, slot_id
)

MACHINE_ID = get_machine_id()
DEVICE, DEVICE_ID = make_device()
OBJECT = slot_id("cpu_package_power")
CLIENT_ID = f"cpu-power-{MACHINE_ID}"

def get_cpu_model():
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    model = re.sub(r"\s+", " ", line.split(":", 1)[1].strip())
                    model = re.sub(r"\(R\)|\(TM\)|CPU @.*|with Radeon.*", "", model, flags=re.I).strip()
                    return model or "CPU"
    except OSError:
        pass
    return "CPU"

CPU_MODEL = get_cpu_model()
settings = get_mqtt_settings()
PREFIX = settings["prefix"]

STATE_POWER = f"{PREFIX}/sensor/{OBJECT}/state"
STATE_ENERGY = f"{PREFIX}/sensor/{OBJECT}_energy/state"
CONFIG_POWER = f"{PREFIX}/sensor/{OBJECT}/config"
CONFIG_ENERGY = f"{PREFIX}/sensor/{OBJECT}_energy/config"
AVAIL_T = f"{PREFIX}/sensor/{OBJECT}/availability"

DISCOVERY_POWER = make_power_discovery(
    f"{CPU_MODEL} Package Power", STATE_POWER, AVAIL_T, OBJECT, DEVICE
)
DISCOVERY_ENERGY = make_energy_discovery(
    f"{CPU_MODEL} Package Energy", STATE_ENERGY, AVAIL_T, f"{OBJECT}_energy", DEVICE
)

def package_energy_file():
    for d in glob.glob("/sys/class/powercap/intel-rapl:*"):
        try:
            if open(f"{d}/name").read().strip().startswith("package"):
                energy_f = open(f"{d}/energy_uj")
                try:
                    range_uj = int(open(f"{d}/max_energy_range_uj").read().strip())
                except (OSError, ValueError):
                    range_uj = 1 << 32
                return energy_f, range_uj
        except OSError:
            continue
    raise SystemExit("no package RAPL domain found")

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG_POWER, json.dumps(DISCOVERY_POWER))
        client.publish(CONFIG_ENERGY, json.dumps(DISCOVERY_ENERGY))
        client.publish(AVAIL_T, "online")

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T)
client.on_connect = on_connect
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

energy_file, range_uj = package_energy_file()
prev_uj = int(energy_file.read())
energy_file.seek(0)
energy_wh = 0.0
t_prev = time.monotonic()

try:
    while True:
        time.sleep(1.0)
        t_now = time.monotonic()
        elapsed_sec = max(t_now - t_prev, 0.001)
        t_prev = t_now

        curr_uj = int(energy_file.read())
        energy_file.seek(0)

        wrapped_uj = (curr_uj - prev_uj) % range_uj
        prev_uj = curr_uj

        power_w = (wrapped_uj / 1e6) / elapsed_sec
        energy_wh += power_w * (elapsed_sec / 3600.0)

        client.publish(STATE_POWER, f"{power_w:.1f}")
        client.publish(STATE_ENERGY, f"{energy_wh / 1000.0:.6f}")
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
