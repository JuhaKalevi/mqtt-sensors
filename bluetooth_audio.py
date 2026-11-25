#!/usr/bin/env python3

import json, os, re, subprocess, threading, time
from datetime import datetime
from pathlib import Path
from lib.env_common import env_int, env_str
from lib.mqtt_common import (
    get_machine_id, get_mqtt_settings, make_device, create_client, make_sensor_discovery,
    make_switch_discovery, switch_mode, make_switch_on_message, slot_id
)
from lib.system_common import service_manager
from lib.user_common import run_as_desktop_user

SERVICE = "bluetooth"
MACHINE_ID = get_machine_id()
DEVICE, _ = make_device()
CLIENT_ID = f"bluetooth_audio-{MACHINE_ID}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]
SERVICES = service_manager()
MODE = switch_mode("BLUETOOTH_SWITCH_MODE")
INTERVAL_SEC = env_int("BLUETOOTH_AUDIO_INTERVAL_SEC", 10)
ERRORS_WINDOW_SEC = env_int("BLUETOOTH_ERRORS_WINDOW_SEC", 3600)
ERRORS_IGNORE = re.compile(env_str("BLUETOOTH_ERRORS_IGNORE", r"plugin_init|sap_server|sap-server"), re.I)
KERNEL_BLUETOOTH = re.compile(r"bluetooth|btusb|btintel|btrtl|btbcm|btmtk|hci\d", re.I)
AVAIL_T = f"{PREFIX}/sensor/{slot_id('bluetooth_audio')}/availability"

def entity(platform, key, name, **extra):
    obj = slot_id(key)
    base = f"{PREFIX}/{platform}/{obj}"
    e = {"state": f"{base}/state", "attrs": f"{base}/attributes", "config": f"{base}/config", "cmd": f"{base}/set"}
    if platform == "switch":
        e["discovery"] = make_switch_discovery(name, e["state"], e["cmd"], AVAIL_T, obj, DEVICE,
                                               json_attributes_topic=e["attrs"], **extra)
    else:
        e["discovery"] = make_sensor_discovery(name, e["state"], AVAIL_T, obj, DEVICE,
                                               json_attributes_topic=e["attrs"], **extra)
    return e

SERVICE_SWITCH = entity("switch", "bluetooth_service", "Bluetooth Service")
RADIO_SWITCH = entity("switch", "bluetooth_radio", "Bluetooth Radio")
CONNECTED = entity("sensor", "bluetooth_connected_devices", "Bluetooth Connected Devices", state_class="measurement")
ERRORS = entity("sensor", "bluetooth_errors", "Bluetooth Errors", state_class="measurement", entity_category="diagnostic")
OUTPUTS = entity("sensor", "pulseaudio_outputs", "Audio Outputs", state_class="measurement")
INPUTS = entity("sensor", "pulseaudio_inputs", "Audio Inputs", state_class="measurement")
DEFAULT_OUTPUT = entity("sensor", "pulseaudio_default_output", "Audio Default Output")
ENTITIES = (SERVICE_SWITCH, RADIO_SWITCH, CONNECTED, ERRORS, OUTPUTS, INPUTS, DEFAULT_OUTPUT)

RFKILL = Path("/sys/class/rfkill")
ADAPTERS = Path("/sys/class/bluetooth")
action_lock = threading.Lock()

def read_text(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""

def bluetoothctl(*args):
    try:
        return subprocess.run(["bluetoothctl", *args], capture_output=True, text=True, timeout=5,
                              env={**os.environ, "LANG": "C"}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""

def pactl(*args):
    try:
        result = run_as_desktop_user(["pactl", *args])
    except (OSError, KeyError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None

def rfkill_bluetooth():
    nodes = [n for n in RFKILL.glob("rfkill*") if read_text(n / "type") == "bluetooth"]
    return {
        "soft_blocked": any(read_text(n / "soft") == "1" for n in nodes),
        "hard_blocked": any(read_text(n / "hard") == "1" for n in nodes),
        "nodes": nodes,
    }

def adapter_present():
    return any(ADAPTERS.glob("hci*"))

def service_active():
    return SERVICES.is_active(SERVICE)

def radio_powered():
    return service_active() and adapter_present() and "Powered: yes" in bluetoothctl("show")

def field(text, key):
    m = re.search(rf"^\s*{key}: (.*)$", text, re.M)
    return m.group(1).strip() if m else None

def connected_devices():
    if not service_active() or not adapter_present():
        return []
    names = []
    for line in bluetoothctl("devices", "Paired").splitlines():
        parts = line.split(" ", 2)
        if len(parts) < 2 or parts[0] != "Device":
            continue
        info = bluetoothctl("info", parts[1])
        if field(info, "Connected") == "yes":
            names.append(field(info, "Alias") or field(info, "Name") or parts[1])
    return sorted(names)

def pulse_devices(kind):
    out = pactl("list", kind)
    if out is None:
        return None
    devices, name = {}, None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Name: "):
            name = line[6:]
        elif line.startswith("Description: ") and name:
            devices[name] = line[13:]
            name = None
    return {n: d for n, d in devices.items() if not n.endswith(".monitor")}

def pulse_defaults():
    out = pactl("info") or ""
    return field(out, "Default Sink"), field(out, "Default Source")

def recent_errors():
    entries = SERVICES.recent_log(SERVICE, ERRORS_WINDOW_SEC)
    entries += [e for e in SERVICES.recent_kernel_log(ERRORS_WINDOW_SEC) if KERNEL_BLUETOOTH.search(e[1])]
    return sorted(e for e in entries if not ERRORS_IGNORE.search(e[1]))

def publish(client, e, state, attrs=None):
    client.publish(e["state"], "None" if state is None else state)
    if attrs is not None:
        client.publish(e["attrs"], json.dumps(attrs))

def publish_service(client):
    publish(client, SERVICE_SWITCH, "ON" if service_active() else "OFF", {"adapter": "present" if adapter_present() else "missing"})

def publish_radio(client):
    rfkill = rfkill_bluetooth()
    publish(client, RADIO_SWITCH, "ON" if radio_powered() else "OFF", {
        "adapter": "present" if adapter_present() else "missing",
        "soft_blocked": rfkill["soft_blocked"],
        "hard_blocked": rfkill["hard_blocked"],
    })

def publish_audio(client):
    sinks, sources = pulse_devices("sinks"), pulse_devices("sources")
    default_sink, default_source = pulse_defaults()
    if sinks is None:
        publish(client, OUTPUTS, None, {})
        publish(client, DEFAULT_OUTPUT, None)
    else:
        default = sinks.get(default_sink)
        publish(client, OUTPUTS, len(sinks), {"outputs": sorted(sinks.values()), "default": default})
        publish(client, DEFAULT_OUTPUT, default)
    if sources is None:
        publish(client, INPUTS, None, {})
    else:
        publish(client, INPUTS, len(sources), {"inputs": sorted(sources.values()), "default": sources.get(default_source)})

def publish_all(client):
    publish_service(client)
    publish_radio(client)
    devices = connected_devices()
    publish(client, CONNECTED, len(devices), {"devices": devices})
    publish_audio(client)
    errors = recent_errors()
    last = errors[-1] if errors else None
    publish(client, ERRORS, len(errors), {
        "last_message": last[1] if last else None,
        "last_time": datetime.fromtimestamp(last[0]).astimezone().isoformat(timespec="seconds") if last else None,
        "window_sec": ERRORS_WINDOW_SEC,
    })

def in_background(client, work, done):
    def run():
        try:
            work()
        finally:
            action_lock.release()
            done(client)
    if not action_lock.acquire(blocking=False):
        print("bluetooth_audio: previous command still running, ignored", flush=True)
        return
    threading.Thread(target=run, daemon=True).start()

def service_act(payload):
    work = (lambda: SERVICES.restart(SERVICE)) if payload == "ON" else (lambda: SERVICES.stop(SERVICE))
    in_background(client, work, publish_service)

def unblock_rfkill():
    for node in rfkill_bluetooth()["nodes"]:
        try:
            (node / "soft").write_text("0")
        except OSError as e:
            print(f"bluetooth_audio: rfkill unblock {node.name} failed: {e}", flush=True)

def power(state):
    lines = bluetoothctl("power", state).strip().splitlines()
    print(f"bluetooth_audio: bluetoothctl power {state}: {lines[-1] if lines else 'no output'}", flush=True)

def radio_work(payload):
    if payload == "ON":
        unblock_rfkill()
        power("on")
    else:
        power("off")

def radio_act(payload):
    in_background(client, lambda: radio_work(payload), publish_radio)

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        for e in ENTITIES:
            client.publish(e["config"], json.dumps(e["discovery"]))
        client.subscribe(SERVICE_SWITCH["cmd"])
        client.subscribe(RADIO_SWITCH["cmd"])
        client.publish(AVAIL_T, "online")

print(f"bluetooth_audio: machine={MACHINE_ID} mode={MODE} interval={INTERVAL_SEC}s errors_window={ERRORS_WINDOW_SEC}s", flush=True)

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T, replay_states=True)
client.on_connect = on_connect
client.message_callback_add(SERVICE_SWITCH["cmd"], make_switch_on_message(
    "bluetooth_service", MODE, SERVICE_SWITCH["state"], lambda: "ON" if service_active() else "OFF", service_act))
client.message_callback_add(RADIO_SWITCH["cmd"], make_switch_on_message(
    "bluetooth_radio", MODE, RADIO_SWITCH["state"], lambda: "ON" if radio_powered() else "OFF", radio_act))
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

try:
    while True:
        publish_all(client)
        time.sleep(INTERVAL_SEC)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
