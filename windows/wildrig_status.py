#!/usr/bin/env python3

import json, os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.chdir(Path(__file__).resolve().parents[1])
from lib.mqtt_common import (
    get_machine_id, get_mqtt_settings, make_device, make_sensor_discovery, make_switch_discovery, make_number_discovery,
    create_client, make_select_discovery, slot_id, switch_mode
)
from lib.nvidia_common import gpu_device, gpu_inventory, gpu_stat_id
from lib.env_common import env_str, env_int
from lib.system_common import service_manager
from lib.wildrig_common import SERVICE, MODE_KEY, env_file, read_env, write_env, revenue_eur_per_hour, live_gpu_stats
from lib.http_common import HTTP_ERRORS, HeldHttp
from lib.mining_common import WILDRIG_MODES, MiningMode, on_mode_command, parse_positive, fresh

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
OBJ_MODE = slot_id("wildrig_mining_mode")
OBJ_AVAIL = slot_id("wildrig")

SERVICES = service_manager()
MODE = switch_mode("WILDRIG_MODE")
WILDRIG_HOST = env_str("WILDRIG_HOST", "127.0.0.1")
WILDRIG_PORT = env_int("WILDRIG_PORT", 60061)
SPOT_TOPIC = env_str("ELECTRICITY_EUR_PER_KWH_TOPIC") or None
SPOT_FIXED = env_str("ELECTRICITY_EUR_PER_KWH")
SPOT_FIXED = float(SPOT_FIXED) if SPOT_FIXED not in (None, "") else None
PROFIT_WANTED = SPOT_TOPIC is not None or SPOT_FIXED is not None

AVAIL_T = f"{PREFIX}/sensor/{OBJ_AVAIL}/availability"
STATE_MODE = f"{PREFIX}/select/{OBJ_MODE}/state"
CMD_MODE = f"{PREFIX}/select/{OBJ_MODE}/set"
CONFIG_MODE = f"{PREFIX}/select/{OBJ_MODE}/config"
CONFIG_SW_REMOVED = f"{PREFIX}/switch/{slot_id('wildrig_mining')}/config"
DISCOVERY_MODE = make_select_discovery("WildRig Mining Mode", STATE_MODE, CMD_MODE, AVAIL_T, OBJ_MODE, DEVICE, WILDRIG_MODES.values())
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
MINING_MODE = MiningMode(ENV_FILE, MODE_KEY, WILDRIG_MODES)
conn = HeldHttp(WILDRIG_HOST, WILDRIG_PORT, timeout=5)
rate = None
prices = {}
slippage = {}
spot = SPOT_FIXED
rate_seen = pearl_seen = usdt_seen = None
spot_seen = None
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
        status, data = conn.request_json("GET", "/")
    except HTTP_ERRORS:
        return None
    if status != 200:
        raise SystemExit(f"WildRig HTTP {status}")
    return data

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
        print(f"wildrig_status: ignored turning off the last enabled GPU {gpu_list}; use the WildRig Mining Mode select", flush=True)
        selected = set(gpu_list)
    restart = active and run and (selected != set(gpu_list) or any(new_intensity[i] != intensity[i] for i in selected))
    save_env(sorted(selected), new_intensity)
    if active and (not run or restart):
        SERVICES.stop(SERVICE)
    if run and (not active or restart):
        SERVICES.start(SERVICE)

def profit_rate(hr):
    return revenue_eur_per_hour(hr, rate, prices, slippage)

def market_ready(now):
    return (
        PROFIT_WANTED
        and rate is not None and fresh(rate_seen, now)
        and "pearl_usdt" in prices and fresh(pearl_seen, now)
        and "usdt_eur" in prices and fresh(usdt_seen, now)
        and all(pair in slippage for pair in ("pearl_usdt", "usdt_eur"))
        and spot is not None and spot > 0 and (not SPOT_TOPIC or fresh(spot_seen, now))
    )

def missing_inputs(card, now):
    missing = []
    if rate is None or not fresh(rate_seen, now):
        missing.append(f"mqtt {TOPIC_RATE}" + ("" if rate is None else " (stale or invalid)"))
    for pair, topic, seen in (("pearl_usdt", TOPIC_PEARL_USDT, pearl_seen), ("usdt_eur", TOPIC_USDT_EUR, usdt_seen)):
        if pair not in prices or not fresh(seen, now):
            missing.append(f"mqtt {topic}" + ("" if pair not in prices else " (stale or invalid)"))
        if pair not in slippage:
            missing.append(f"mqtt {topic.rsplit('/', 1)[0]}/attributes")
    if spot is None or spot <= 0 or (SPOT_TOPIC and not fresh(spot_seen, now)):
        if SPOT_TOPIC:
            missing.append(f"mqtt {SPOT_TOPIC}" + ("" if spot is None or spot <= 0 else " (stale or invalid)"))
        else:
            missing.append("ELECTRICITY_EUR_PER_KWH")
    if card["last_hr"] <= 0:
        missing.append(f"GPU {card['g']['idx']} hashrate (live or last mining)")
    if card["last_power"] <= 0:
        missing.append(f"GPU {card['g']['idx']} hwmon.power (live or last mining)")
    return missing

def publish_profit(card, now):
    global last_missing_print
    missing = missing_inputs(card, now)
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

def machine_factor(now):
    if not market_ready(now):
        return None
    cards = [c for c in CARDS if c["g"]["idx"] in gpu_list]
    if not cards or any(c["last_hr"] <= 0 or c["last_power"] <= 0 for c in cards):
        return None
    cost = sum(c["last_power"] for c in cards) / 1000.0 * spot
    return sum(profit_rate(c["last_hr"]) for c in cards) / cost

def apply_mode(running):
    global pending_main
    if MODE != "control":
        return
    now = time.monotonic()
    cards = [c for c in CARDS if c["g"]["idx"] in gpu_list]
    probe = not cards or any(c["last_hr"] <= 0 or c["last_power"] <= 0 for c in cards)
    want = MINING_MODE.wanted(machine_factor(now), running, now, probe=probe)
    if want is None:
        return
    print(f"wildrig_status: mining mode {MINING_MODE.label()}: {'start' if want else 'stop'}", flush=True)
    pending_main = want

def publish_stats():
    data = summary()
    active = SERVICES.is_active(SERVICE) or data is not None
    mining = mining_set(active)
    live = live_gpu_stats(data, BY_BUS, mining, gpu_list, note)
    if MINING_MODE.label():
        client.publish(STATE_MODE, MINING_MODE.label())
    now = time.monotonic()
    for card in CARDS:
        g, t = card["g"], card["t"]
        on = g["idx"] in mining
        client.publish(t["wildrig_mining"]["state"], "ON" if g["idx"] in gpu_list else "OFF")
        client.publish(t["wildrig_intensity"]["state"], str(intensity[g["idx"]]))
        if g["bus"] in live:
            hr, power, rej, hr10 = live[g["bus"]]
            client.publish(t["wildrig_hashrate"]["state"], format(hr, ".15g"))
            client.publish(t["wildrig_reject_ratio"]["state"], format(rej, ".15g"))
            if hr10 > 0 and hr > 0:
                card["last_hr"] = hr
                if power > 0:
                    card["last_power"] = power
        elif not on:
            client.publish(t["wildrig_hashrate"]["state"], "0")
        if PROFIT_WANTED:
            publish_profit(card, now)
    return active

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG_MODE, json.dumps(DISCOVERY_MODE))
        client.publish(CONFIG_SW_REMOVED, "", retain=True)
        for card in CARDS:
            for _, metric in GPU_METRICS:
                t = card["t"][metric]
                if metric != "wildrig_profitability_factor" or card["pf_discovered"]:
                    client.publish(t["config"], json.dumps(t["discovery"]))
        for topic in (CMD_MODE, *COMMANDS):
            client.subscribe(topic)
        if PROFIT_WANTED:
            for topic in (TOPIC_RATE, TOPIC_PEARL_USDT, TOPIC_PEARL_USDT_ATTRS, TOPIC_USDT_EUR, TOPIC_USDT_EUR_ATTRS):
                client.subscribe(topic)
            if SPOT_TOPIC:
                client.subscribe(SPOT_TOPIC)
        client.publish(AVAIL_T, "online")

def on_message(client, userdata, msg):
    global rate, spot, rate_seen, pearl_seen, usdt_seen, spot_seen
    topic = msg.topic
    payload = msg.payload.decode()
    now = time.monotonic()
    if topic == CMD_MODE:
        if on_mode_command("wildrig_status", MINING_MODE, MODE, topic, payload):
            client.publish(STATE_MODE, payload)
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
        value = parse_positive(payload)
        if value is None:
            rate_seen = None
        else:
            rate = value
            rate_seen = now
    elif topic == TOPIC_PEARL_USDT:
        value = parse_positive(payload)
        if value is None:
            pearl_seen = None
        else:
            prices["pearl_usdt"] = value
            pearl_seen = now
    elif topic == TOPIC_USDT_EUR:
        value = parse_positive(payload)
        if value is None:
            usdt_seen = None
        else:
            prices["usdt_eur"] = value
            usdt_seen = now
    elif topic == TOPIC_PEARL_USDT_ATTRS:
        slippage["pearl_usdt"] = float(json.loads(payload)["slippage_pct"])
    elif topic == TOPIC_USDT_EUR_ATTRS:
        slippage["usdt_eur"] = float(json.loads(payload)["slippage_pct"])
    elif SPOT_TOPIC and topic == SPOT_TOPIC:
        value = parse_positive(payload)
        if value is None:
            spot_seen = None
        else:
            spot = value
            spot_seen = now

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
        apply_mode(publish_stats())
        time.sleep(1.0)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
    conn.close()
