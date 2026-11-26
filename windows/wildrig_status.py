#!/usr/bin/env python3

import json, os, sys, time, http.client
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.chdir(Path(__file__).resolve().parents[1])
from lib.mqtt_common import (
    get_machine_id, get_mqtt_settings, make_device, make_sensor_discovery, make_switch_discovery, make_number_discovery,
    create_client, slot_id, switch_mode
)
from lib.nvidia_common import gpu_device, gpu_inventory, gpu_stat_id
from lib.env_common import env_str, env_int
from lib.system_common import service_manager
from lib.wildrig_common import SERVICE, env_file, read_env, write_env, revenue_eur_per_hour, live_gpu_stats

ENV_FILE = env_file()
GPU_METRICS = (
    ("switch", "wildrig_mining"), ("number", "wildrig_intensity"), ("sensor", "wildrig_hashrate"),
    ("sensor", "wildrig_reject_ratio"), ("sensor", "wildrig_profitability_factor"),
)
MACHINE_ID = get_machine_id()
DEVICE, _ = make_device("windows")
CLIENT_ID = f"wildrig-{MACHINE_ID}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]
OBJ_SW = slot_id("wildrig_mining")
OBJ_AVAIL = slot_id("wildrig")

SERVICES = service_manager()
MODE = switch_mode("WILDRIG_SWITCH_MODE")
WILDRIG_HOST = env_str("WILDRIG_HOST", "127.0.0.1")
WILDRIG_PORT = env_int("WILDRIG_PORT", 60061)
SPOT_TOPIC = env_str("ELECTRICITY_EUR_PER_KWH_TOPIC") or None
SPOT_FIXED = env_str("ELECTRICITY_EUR_PER_KWH")
SPOT_FIXED = float(SPOT_FIXED) if SPOT_FIXED not in (None, "") else None
PROFIT_WANTED = SPOT_TOPIC is not None or SPOT_FIXED is not None

AVAIL_T = f"{PREFIX}/sensor/{OBJ_AVAIL}/availability"
STATE_SW = f"{PREFIX}/switch/{OBJ_SW}/state"
CMD_SW = f"{PREFIX}/switch/{OBJ_SW}/set"
CONFIG_SW = f"{PREFIX}/switch/{OBJ_SW}/config"
DISCOVERY_SW = make_switch_discovery("WildRig Mining", STATE_SW, CMD_SW, AVAIL_T, OBJ_SW, DEVICE)
TOPIC_RATE = f"{PREFIX}/sensor/pearl_per_hs_day/state"
TOPIC_PEARL_USDT = f"{PREFIX}/sensor/pearl_usdt_price/state"
TOPIC_PEARL_USDT_ATTRS = f"{PREFIX}/sensor/pearl_usdt_price/attributes"
TOPIC_USDT_EUR = f"{PREFIX}/sensor/usdt_eur_price/state"
TOPIC_USDT_EUR_ATTRS = f"{PREFIX}/sensor/usdt_eur_price/attributes"

def gpu_card(g):
    device = gpu_device(g["uuid"], g["name"], DEVICE, g.get("sub_device_id"))
    t = {}
    for component, metric in GPU_METRICS:
        obj = gpu_stat_id(g["uuid"], g["name"], metric)
        t[metric] = {"obj": obj, "state": f"{PREFIX}/{component}/{obj}/state", "set": f"{PREFIX}/{component}/{obj}/set", "config": f"{PREFIX}/{component}/{obj}/config"}
    def disc(metric):
        return t[metric]["obj"], t[metric]["state"], AVAIL_T
    obj, state, avail = disc("wildrig_mining")
    t["wildrig_mining"]["discovery"] = make_switch_discovery("WildRig Enabled", state, t["wildrig_mining"]["set"], avail, obj, device)
    obj, state, avail = disc("wildrig_intensity")
    t["wildrig_intensity"]["discovery"] = make_number_discovery("WildRig Intensity", state, t["wildrig_intensity"]["set"], avail, obj, device, min_value=0, max_value=31, step=1, mode="slider")
    obj, state, avail = disc("wildrig_hashrate")
    t["wildrig_hashrate"]["discovery"] = make_sensor_discovery("WildRig Hashrate", state, avail, obj, device, unit="H/s", state_class="measurement", suggested_display_precision=0)
    obj, state, avail = disc("wildrig_reject_ratio")
    t["wildrig_reject_ratio"]["discovery"] = make_sensor_discovery("WildRig Reject Ratio", state, avail, obj, device, unit="%", state_class="measurement")
    obj, state, avail = disc("wildrig_profitability_factor")
    t["wildrig_profitability_factor"]["discovery"] = make_sensor_discovery("WildRig Profitability Factor", state, avail, obj, device, state_class="measurement", suggested_display_precision=3)
    return {"g": g, "t": t, "last_hr": 0.0, "last_power": 0.0, "pf_discovered": False}

CARDS = [gpu_card(g) for g in gpu_inventory()]
BY_BUS = {c["g"]["bus"]: c for c in CARDS}
COMMANDS = {c["t"][m]["set"]: (m, i) for i, c in enumerate(CARDS) for m in ("wildrig_mining", "wildrig_intensity")}

gpu_list, intensity = read_env(ENV_FILE, len(CARDS))
conn = http.client.HTTPConnection(WILDRIG_HOST, WILDRIG_PORT, timeout=5)
rate = None
prices = {}
slippage = {}
spot = SPOT_FIXED
last_missing_print = 0.0
pending_main = None
pending_mining = {}
pending_intensity = {}
noted = set()

def note(message):
    if message not in noted:
        noted.add(message)
        print(f"wildrig_status: {message}", flush=True)

def summary():
    try:
        conn.request("GET", "/")
        resp = conn.getresponse()
        data = resp.read()
    except (ConnectionError, http.client.HTTPException):
        conn.close()
        return None
    if resp.status != 200:
        raise SystemExit(f"WildRig HTTP {resp.status}")
    return json.loads(data)

def save_env(new_list, new_intensity):
    global gpu_list, intensity
    gpu_list, intensity = write_env(ENV_FILE, new_list, new_intensity, len(CARDS))

def mining_set(active):
    return set(gpu_list) if active else set()

def flush_pending():
    global pending_main
    if pending_main is None and not pending_mining and not pending_intensity:
        return
    active = SERVICES.is_active(SERVICE)
    run = active if pending_main is None else pending_main
    pending_main = None
    new_intensity = list(intensity)
    for i in list(pending_intensity):
        new_intensity[i] = max(0, min(31, pending_intensity.pop(i)))
    selected = set(gpu_list)
    for i in list(pending_mining):
        (selected.add if pending_mining.pop(i) else selected.discard)(i)
    if not selected:
        print(f"wildrig_status: ignored turning off the last enabled GPU {gpu_list}; use the WildRig Mining switch", flush=True)
        selected = set(gpu_list)
    restart = active and run and (selected != set(gpu_list) or any(new_intensity[i] != intensity[i] for i in selected))
    save_env(sorted(selected), new_intensity)
    if active and (not run or restart):
        SERVICES.stop(SERVICE)
    if run and (not active or restart):
        SERVICES.start(SERVICE)

def profit_rate(hr):
    return revenue_eur_per_hour(hr, rate, prices, slippage)

def missing_inputs(card):
    missing = []
    if rate is None:
        missing.append(f"mqtt {TOPIC_RATE}")
    for pair, topic in (("pearl_usdt", TOPIC_PEARL_USDT), ("usdt_eur", TOPIC_USDT_EUR)):
        if pair not in prices:
            missing.append(f"mqtt {topic}")
        if pair not in slippage:
            missing.append(f"mqtt {topic.rsplit('/', 1)[0]}/attributes")
    if spot is None or spot <= 0:
        missing.append(f"mqtt {SPOT_TOPIC}" if SPOT_TOPIC else "ELECTRICITY_EUR_PER_KWH")
    if card["last_hr"] <= 0:
        missing.append(f"GPU {card['g']['idx']} hashrate (live or last mining)")
    if card["last_power"] <= 0:
        missing.append(f"GPU {card['g']['idx']} hwmon.power (live or last mining)")
    return missing

def publish_profit(card, now):
    global last_missing_print
    missing = missing_inputs(card)
    t = card["t"]["wildrig_profitability_factor"]
    if missing:
        if now - last_missing_print >= 60.0:
            print(f"wildrig_status: profitability waiting on: {', '.join(missing)}", flush=True)
            last_missing_print = now
        return
    factor = profit_rate(card["last_hr"]) / (card["last_power"] / 1000.0 * spot)
    if not card["pf_discovered"]:
        client.publish(t["config"], json.dumps(t["discovery"]))
        card["pf_discovered"] = True
        print(f"wildrig_status: GPU {card['g']['idx']} profitability factor online (value {factor:.6g})", flush=True)
    client.publish(t["state"], format(factor, ".15g"))

def publish_stats():
    data = summary()
    active = SERVICES.is_active(SERVICE) or data is not None
    mining = mining_set(active)
    live = live_gpu_stats(data, BY_BUS, mining, gpu_list, note)
    client.publish(STATE_SW, "ON" if active else "OFF")
    now = time.monotonic()
    for card in CARDS:
        g, t = card["g"], card["t"]
        on = g["idx"] in mining
        client.publish(t["wildrig_mining"]["state"], "ON" if g["idx"] in gpu_list else "OFF")
        client.publish(t["wildrig_intensity"]["state"], str(intensity[g["idx"]]))
        if g["bus"] in live:
            hr, power, rej = live[g["bus"]]
            client.publish(t["wildrig_hashrate"]["state"], format(hr, ".15g"))
            client.publish(t["wildrig_reject_ratio"]["state"], format(rej, ".15g"))
            if hr > 0:
                card["last_hr"] = hr
                if power > 0:
                    card["last_power"] = power
        elif not on:
            client.publish(t["wildrig_hashrate"]["state"], "0")
        if PROFIT_WANTED:
            publish_profit(card, now)

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG_SW, json.dumps(DISCOVERY_SW))
        for card in CARDS:
            for _, metric in GPU_METRICS:
                t = card["t"][metric]
                if metric != "wildrig_profitability_factor" or card["pf_discovered"]:
                    client.publish(t["config"], json.dumps(t["discovery"]))
        for topic in (CMD_SW, *COMMANDS):
            client.subscribe(topic)
        if PROFIT_WANTED:
            for topic in (TOPIC_RATE, TOPIC_PEARL_USDT, TOPIC_PEARL_USDT_ATTRS, TOPIC_USDT_EUR, TOPIC_USDT_EUR_ATTRS):
                client.subscribe(topic)
            if SPOT_TOPIC:
                client.subscribe(SPOT_TOPIC)
        client.publish(AVAIL_T, "online")

def on_message(client, userdata, msg):
    global rate, spot, pending_main
    topic = msg.topic
    payload = msg.payload.decode()
    if topic == CMD_SW:
        if MODE != "control":
            print(f"wildrig_status: ignored {payload!r} on {topic} (mode={MODE})", flush=True)
        elif payload in ("ON", "OFF"):
            pending_main = payload == "ON"
        return
    if topic in COMMANDS:
        metric, i = COMMANDS[topic]
        if MODE != "control":
            print(f"wildrig_status: ignored {payload!r} on {topic} (mode={MODE})", flush=True)
        elif metric == "wildrig_intensity":
            pending_intensity[i] = int(float(payload))
        elif payload in ("ON", "OFF"):
            pending_mining[i] = payload == "ON"
        return
    if topic == TOPIC_RATE:
        rate = float(payload)
    elif topic == TOPIC_PEARL_USDT:
        prices["pearl_usdt"] = float(payload)
    elif topic == TOPIC_USDT_EUR:
        prices["usdt_eur"] = float(payload)
    elif topic == TOPIC_PEARL_USDT_ATTRS:
        slippage["pearl_usdt"] = float(json.loads(payload)["slippage_pct"])
    elif topic == TOPIC_USDT_EUR_ATTRS:
        slippage["usdt_eur"] = float(json.loads(payload)["slippage_pct"])
    elif SPOT_TOPIC and topic == SPOT_TOPIC:
        spot = float(payload)

print(
    f"wildrig_status: machine={MACHINE_ID} mode={MODE} profit_wanted={PROFIT_WANTED} api={WILDRIG_HOST}:{WILDRIG_PORT} env={ENV_FILE} "
    f"gpus={[(c['g']['idx'], c['g']['name'], c['g']['bus']) for c in CARDS]} gpu_list={gpu_list} intensity={intensity}",
    flush=True,
)
if not PROFIT_WANTED:
    print("wildrig_status: basic stats only (no spot topic / fixed EUR per kWh)", flush=True)

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T)
client.on_connect = on_connect
client.on_message = on_message
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

try:
    while True:
        flush_pending()
        publish_stats()
        time.sleep(1.0)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
    conn.close()
