#!/usr/bin/env python3

import json, os, time
from urllib.parse import urlparse
from lib.mqtt_common import (
    get_machine_id, get_mqtt_settings, make_device, make_sensor_discovery, make_select_discovery, make_number_discovery,
    create_client, slot_id, switch_mode
)
from lib.xmrig_common import MiningIntensity, Contention, MODE_KEY, mode_file
from lib.mining_common import XMRIG_MODES, MiningMode, on_mode_command, parse_positive, parse_number, fresh
from lib.env_common import env_str, env_int
from lib.http_common import HTTP_ERRORS, HeldHttp

MACHINE_ID = get_machine_id()
DEVICE, DEVICE_ID = make_device()
CLIENT_ID = f"xmrig-{MACHINE_ID}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]
XMRIG_HOST = env_str("XMRIG_HOST", "127.0.0.1")
XMRIG_PORT = env_int("XMRIG_PORT", 44444)
XMRIG_TOKEN = env_str("XMRIG_TOKEN") or None
SWITCH = switch_mode("XMRIG_MODE")
MINING_MODE = MiningMode(mode_file(), MODE_KEY, XMRIG_MODES)
IDLE_THREADS = env_int("XMRIG_IDLE_THREADS", 0)
if IDLE_THREADS < 0:
    raise SystemExit("XMRIG_IDLE_THREADS must be >= 0")
SPOT_TOPIC = env_str("ELECTRICITY_EUR_PER_KWH_TOPIC") or None
SPOT_FIXED = env_str("ELECTRICITY_EUR_PER_KWH")
SPOT_FIXED = float(SPOT_FIXED) if SPOT_FIXED not in (None, "") else None
HA_URL = env_str("ELECTRICITY_HA_URL", "http://127.0.0.1:8123").rstrip("/")
HA_TOKEN = env_str("ELECTRICITY_HA_TOKEN") or None
HA_SPOT_ENTITY = env_str("ELECTRICITY_HA_ENTITY", "sensor.porssisahko_electricity_price")
HA_SPOT = HA_TOKEN is not None and SPOT_TOPIC is None and SPOT_FIXED is None
PROFIT_WANTED = SPOT_TOPIC is not None or SPOT_FIXED is not None or HA_TOKEN is not None

OBJ_HR = slot_id("xmrig_hashrate")
OBJ_REJ = slot_id("xmrig_reject_ratio")
OBJ_MODE = slot_id("xmrig_mining_mode")
OBJ_INT = slot_id("xmrig_intensity")
OBJ_PF = slot_id("xmrig_profitability_factor")
AVAIL_T = f"{PREFIX}/sensor/{slot_id('xmrig')}/availability"
STATE_HR = f"{PREFIX}/sensor/{OBJ_HR}/state"
STATE_REJ = f"{PREFIX}/sensor/{OBJ_REJ}/state"
STATE_MODE = f"{PREFIX}/select/{OBJ_MODE}/state"
STATE_INT = f"{PREFIX}/number/{OBJ_INT}/state"
STATE_PF = f"{PREFIX}/sensor/{OBJ_PF}/state"
CMD_MODE = f"{PREFIX}/select/{OBJ_MODE}/set"
CMD_INT = f"{PREFIX}/number/{OBJ_INT}/set"
CONFIG_HR = f"{PREFIX}/sensor/{OBJ_HR}/config"
CONFIG_REJ = f"{PREFIX}/sensor/{OBJ_REJ}/config"
CONFIG_MODE = f"{PREFIX}/select/{OBJ_MODE}/config"
CONFIG_SW_REMOVED = f"{PREFIX}/switch/{slot_id('xmrig_mining')}/config"
CONFIG_INT = f"{PREFIX}/number/{OBJ_INT}/config"
CONFIG_PF = f"{PREFIX}/sensor/{OBJ_PF}/config"
TOPIC_POWER = f"{PREFIX}/sensor/{slot_id('cpu_package_power')}/state"
TOPIC_RATE = f"{PREFIX}/sensor/xmr_per_hs_day/state"
TOPIC_EUR = f"{PREFIX}/sensor/xmr_eur_price/state"

DISCOVERY_HR = make_sensor_discovery("XMRig Hashrate", STATE_HR, AVAIL_T, OBJ_HR, DEVICE, unit="H/s", state_class="measurement", suggested_display_precision=0)
DISCOVERY_REJ = make_sensor_discovery("XMRig Reject Ratio", STATE_REJ, AVAIL_T, OBJ_REJ, DEVICE, unit="%", state_class="measurement")
DISCOVERY_MODE = make_select_discovery("XMRig Mining Mode", STATE_MODE, CMD_MODE, AVAIL_T, OBJ_MODE, DEVICE, XMRIG_MODES.values())
DISCOVERY_INT = make_number_discovery(
    "XMRig Intensity", STATE_INT, CMD_INT, AVAIL_T, OBJ_INT, DEVICE,
    min_value=0, max_value=100, step=1, mode="slider", unit="%",
)
DISCOVERY_PF = make_sensor_discovery("XMRig Profitability Factor", STATE_PF, AVAIL_T, OBJ_PF, DEVICE, state_class="measurement", suggested_display_precision=3)

last_hr = 0.0
last_factor = None
last_power = 0.0
power_w = None
xmr_rate = None
xmr_eur = None
spot = SPOT_FIXED
rate_seen = eur_seen = power_seen = None
spot_seen = None
pf_discovered = False
last_ha_spot = 0.0
last_missing_print = 0.0
max_threads = None
baseline_profile = None
profile_key = None
core_step = None
pending_intensity = None
idle = False
idle_restore_n = None
MINING = MiningIntensity(env_str("XMRIG_POWER_BASELINE_W"), env_str("XMRIG_HASHRATE_PLATEAU_HS"))
CONTENTION = Contention(MINING)

def auth_headers():
    h = {"Content-Type": "application/json"}
    if XMRIG_TOKEN:
        h["Authorization"] = f"Bearer {XMRIG_TOKEN}"
    return h

conn = HeldHttp(XMRIG_HOST, XMRIG_PORT, timeout=5)
conn.connect()

ha_conn = None
if HA_SPOT:
    ha = urlparse(HA_URL)
    ha_conn = HeldHttp(
        ha.hostname or "127.0.0.1",
        ha.port or (443 if ha.scheme == "https" else 80),
        timeout=5,
        tls=ha.scheme == "https",
    )

def api(method, path, body=None):
    payload = None if body is None else json.dumps(body).encode()
    status, data = conn.request_json(method, path, body=payload, headers=auth_headers())
    if not 200 <= status < 300:
        raise SystemExit(f"XMRig HTTP {status} {path}")
    return data

def summary():
    return api("GET", "/2/summary")

def rpc(method):
    api("POST", "/json_rpc", {"method": method, "id": 1})

def backends():
    return api("GET", "/2/backends")

def get_config():
    return api("GET", "/2/config")

def put_config(cfg):
    api("PUT", "/2/config", cfg)

def active_cpu():
    for b in backends():
        if b.get("type") == "cpu":
            return b
    raise KeyError("cpu")

def ensure_baseline():
    global max_threads, baseline_profile, profile_key, core_step
    if max_threads is not None:
        return
    info = summary()["cpu"]
    core_step = info["threads"] // info["cores"]
    cpu = active_cpu()
    profile_key = cpu["profile"]
    cfg = get_config()
    max_threads = os.cpu_count()
    baseline_profile = json.loads(json.dumps(cfg["cpu"][profile_key]))
    print(f"xmrig_status: max threads {max_threads} (logical CPUs), {core_step} per core, profile {profile_key} running {len(cpu.get('threads') or [])}", flush=True)

def intensity_threads(n):
    if isinstance(baseline_profile, list):
        pad = [-1 if isinstance(t, int) else [t[0], -1] for t in baseline_profile[-1:]] * n
        return (baseline_profile + pad)[:n]
    out = dict(baseline_profile)
    out["threads"] = n
    return out

def apply_intensity(percent):
    ensure_baseline()
    if SWITCH == "control" and MINING_MODE.auto_intensity():
        CONTENTION.manual(percent)
    percent = max(0, min(100, int(percent)))
    set_threads(max(1, percent * max_threads // 100))

def set_threads(n):
    cfg = get_config()
    cfg["cpu"][profile_key] = intensity_threads(n)
    put_config(cfg)

def current_intensity_percent(paused=False):
    if paused:
        return 0
    cpu = active_cpu()
    n = len(cpu.get("threads") or [])
    if max_threads is None:
        return 100 if n else 0
    if max_threads == 0:
        return 0
    return min(100, n * 100 // max_threads)


def running_threads():
    ensure_baseline()
    return len(active_cpu().get("threads") or [])

def set_idle_threads():
    set_threads(min(IDLE_THREADS, max_threads or IDLE_THREADS))
    if bool(summary()["paused"]):
        rpc("resume")

def enter_idle():
    global idle, idle_restore_n
    n = running_threads()
    if not idle:
        idle_restore_n = n if n > IDLE_THREADS else (idle_restore_n or max_threads)
        idle = True
        print(f"xmrig_status: mining mode {MINING_MODE.label()}: idle at {min(IDLE_THREADS, max_threads or IDLE_THREADS)} thread(s)", flush=True)
    set_idle_threads()

def leave_idle():
    global idle, idle_restore_n
    if bool(summary()["paused"]):
        rpc("resume")
    n = idle_restore_n
    if n and (idle or running_threads() != n):
        set_threads(n)
    idle_restore_n = None
    idle = False

def flush_pending_intensity():
    global pending_intensity, idle_restore_n
    if pending_intensity is None:
        return
    percent = pending_intensity
    pending_intensity = None
    ensure_baseline()
    if int(percent) <= 0:
        if SWITCH != "control":
            print(f"xmrig_status: ignored intensity 0% (mode={SWITCH})", flush=True)
            return
        n = running_threads()
        if not summary()["paused"] and n > (IDLE_THREADS or 0):
            idle_restore_n = n
        if on_mode_command("xmrig_status", MINING_MODE, SWITCH, CMD_INT, "Force Off"):
            client.publish(STATE_MODE, "Force Off")
        return
    if idle:
        idle_restore_n = max(1, max(0, min(100, int(percent))) * max_threads // 100)
        if SWITCH == "control" and MINING_MODE.auto_intensity():
            CONTENTION.manual(percent)
        return
    apply_intensity(percent)

def apply_mode(data):
    global idle, idle_restore_n
    if SWITCH != "control":
        return
    if IDLE_THREADS and MINING_MODE.auto() and not data["paused"] and not idle and running_threads() == IDLE_THREADS:
        idle = True
        idle_restore_n = idle_restore_n or max_threads
    running = not data["paused"] if MINING_MODE.value == "off" else (not data["paused"] and not idle)
    want = MINING_MODE.wanted(last_factor, running, time.monotonic(), probe=last_hr <= 0)
    if want is True:
        print(f"xmrig_status: mining mode {MINING_MODE.label()}: resume", flush=True)
        leave_idle()
        return
    if want is False:
        if MINING_MODE.auto() and IDLE_THREADS:
            enter_idle()
        else:
            idle = False
            print(f"xmrig_status: mining mode {MINING_MODE.label()}: pause", flush=True)
            rpc("pause")
        return
    if idle:
        set_idle_threads()

def refresh_ha_spot():
    global spot, spot_seen
    status, data = ha_conn.request_json(
        "GET",
        f"/api/states/{HA_SPOT_ENTITY}",
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
    )
    if status != 200:
        raise RuntimeError(f"HA {HA_SPOT_ENTITY} HTTP {status}: {data!r}"[:200])
    value = parse_positive(data["state"])
    if value is None:
        raise RuntimeError(f"HA {HA_SPOT_ENTITY} is not a positive number: {data.get('state')!r}")
    spot = value
    spot_seen = time.monotonic()

def inputs_ready(now):
    return (
        PROFIT_WANTED
        and xmr_rate is not None and fresh(rate_seen, now)
        and xmr_eur is not None and fresh(eur_seen, now)
        and spot is not None and spot > 0 and (not (SPOT_TOPIC or HA_SPOT) or fresh(spot_seen, now))
        and power_w is not None and fresh(power_seen, now)
    )

def missing_inputs(eff_hr, eff_power, now):
    missing = []
    if not PROFIT_WANTED:
        missing.append("spot source (set ELECTRICITY_HA_TOKEN, ELECTRICITY_EUR_PER_KWH_TOPIC, or ELECTRICITY_EUR_PER_KWH)")
        return missing
    if xmr_rate is None or not fresh(rate_seen, now):
        missing.append(f"mqtt {TOPIC_RATE}" + ("" if xmr_rate is None else " (stale or invalid)"))
    if xmr_eur is None or not fresh(eur_seen, now):
        missing.append(f"mqtt {TOPIC_EUR}" + ("" if xmr_eur is None else " (stale or invalid)"))
    if power_w is None or not fresh(power_seen, now):
        missing.append(f"mqtt {TOPIC_POWER}" + ("" if power_w is None else " (stale or invalid)"))
    if spot is None or spot <= 0 or ((SPOT_TOPIC or HA_SPOT) and not fresh(spot_seen, now)):
        if HA_SPOT:
            missing.append(f"ha {HA_SPOT_ENTITY} via {HA_URL}" + ("" if spot is None or spot <= 0 else " (stale or invalid)"))
        elif SPOT_TOPIC:
            missing.append(f"mqtt {SPOT_TOPIC}" + ("" if spot is None or spot <= 0 else " (stale or invalid)"))
        else:
            missing.append("ELECTRICITY_EUR_PER_KWH")
    if eff_hr <= 0:
        missing.append("hashrate (live or last mining)")
    if eff_power <= 0:
        missing.append("package watts (live or last mining)")
    return missing

def auto_threads(n, target):
    try:
        set_threads(target)
    except BaseException as err:
        print(f"xmrig_status: XMRig thread change {n} -> {target} failed: {err!r}", flush=True)
        raise
    info = client.publish(STATE_INT, str(target * 100 // max_threads))
    if info.rc != 0:
        print(f"xmrig_status: intensity slider publish failed rc={info.rc}", flush=True)

def contend(now, paused, n, hr10, data):
    conn = data["connection"]
    pool = (f"{conn['pool']} {conn['ip']}", conn["uptime"])
    CONTENTION.tick(now, paused, n, max_threads or 0, core_step, power_w, hr10, auto_threads, os.getloadavg()[1], pool)

def attributed_power(paused, data):
    if power_w is None:
        return None
    ensure_baseline()
    n = len(active_cpu().get("threads") or [])
    now = time.monotonic()
    hr10 = float(data["hashrate"]["total"][0] or 0)
    mining_w = MINING.sample(now, paused, n, max_threads or 0, power_w, hr10)
    if SWITCH == "control" and MINING_MODE.auto_intensity() and not idle:
        contend(now, paused, n, hr10, data)
    return mining_w

def profitability(eff_hr, eff_power, now):
    if not inputs_ready(now) or eff_hr <= 0 or eff_power <= 0:
        return None
    revenue = eff_hr * xmr_rate / 24.0 * xmr_eur
    cost = eff_power / 1000.0 * spot
    return revenue / cost

def publish_stats(data):
    global last_hr, last_power, last_factor, pf_discovered, last_ha_spot, last_missing_print
    total = data["hashrate"]["total"]
    hr = float(total[1] if len(total) > 1 and total[1] is not None else (total[0] or 0))
    good = int(data["results"]["shares_good"])
    shares = int(data["results"]["shares_total"])
    rej = 0.0 if shares == 0 else (shares - good) * 100.0 / shares
    paused = bool(data["paused"])
    client.publish(STATE_HR, format(hr, ".15g"))
    client.publish(STATE_REJ, format(rej, ".15g"))
    mining_w = attributed_power(paused or idle, data)
    client.publish(STATE_INT, str(current_intensity_percent(paused)))
    if not PROFIT_WANTED:
        return
    now = time.monotonic()
    if HA_SPOT and now - last_ha_spot >= 60.0:
        try:
            refresh_ha_spot()
        except Exception as err:
            print(f"xmrig_status: HA spot refresh failed: {err}", flush=True)
        last_ha_spot = now
    profit_paused = paused or idle
    hr10 = float(total[0] or 0)
    uptime = (data.get("connection") or {}).get("uptime")
    sample_ok = (not profit_paused) and hr10 > 0 and (uptime is None or uptime > 0)
    if sample_ok:
        last_hr = hr
        if mining_w is not None and mining_w > 0:
            last_power = mining_w
    factor = profitability(last_hr, last_power, now)
    last_factor = factor
    if factor is None:
        missing = missing_inputs(last_hr, last_power, now)
        if missing and now - last_missing_print >= 60.0:
            print(f"xmrig_status: profitability waiting on: {', '.join(missing)}", flush=True)
            last_missing_print = now
        return
    if not pf_discovered:
        client.publish(CONFIG_PF, json.dumps(DISCOVERY_PF))
        pf_discovered = True
        print(f"xmrig_status: profitability factor online (value {factor:.6g})", flush=True)
    client.publish(STATE_PF, format(factor, ".15g"))


def publish_mode():
    label = MINING_MODE.label()
    if label:
        client.publish(STATE_MODE, label)

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG_HR, json.dumps(DISCOVERY_HR))
        client.publish(CONFIG_REJ, json.dumps(DISCOVERY_REJ))
        client.publish(CONFIG_MODE, json.dumps(DISCOVERY_MODE))
        client.publish(CONFIG_SW_REMOVED, "", retain=True)
        client.publish(CONFIG_INT, json.dumps(DISCOVERY_INT))
        if pf_discovered:
            client.publish(CONFIG_PF, json.dumps(DISCOVERY_PF))
        client.subscribe(CMD_MODE)
        client.subscribe(CMD_INT)
        client.subscribe(TOPIC_POWER)
        if PROFIT_WANTED:
            client.subscribe(TOPIC_RATE)
            client.subscribe(TOPIC_EUR)
            if SPOT_TOPIC:
                client.subscribe(SPOT_TOPIC)
        client.publish(AVAIL_T, "online")

def on_message(client, userdata, msg):
    global power_w, xmr_rate, xmr_eur, spot, pending_intensity, rate_seen, eur_seen, power_seen, spot_seen
    topic = msg.topic
    payload = msg.payload.decode()
    now = time.monotonic()
    if topic == CMD_MODE:
        if on_mode_command("xmrig_status", MINING_MODE, SWITCH, topic, payload):
            client.publish(STATE_MODE, payload)
        return
    if topic == CMD_INT:
        pending_intensity = int(float(payload))
        return
    if topic == TOPIC_POWER:
        value = parse_number(payload)
        if value is None:
            power_seen = None
        else:
            power_w = value
            power_seen = now
    elif topic == TOPIC_RATE:
        value = parse_positive(payload)
        if value is None:
            rate_seen = None
        else:
            xmr_rate = value
            rate_seen = now
    elif topic == TOPIC_EUR:
        value = parse_positive(payload)
        if value is None:
            eur_seen = None
        else:
            xmr_eur = value
            eur_seen = now
    elif SPOT_TOPIC and topic == SPOT_TOPIC:
        value = parse_positive(payload)
        if value is None:
            spot_seen = None
        else:
            spot = value
            spot_seen = now

print(
    f"xmrig_status: machine={MACHINE_ID} profit_wanted={PROFIT_WANTED} "
    f"ha_spot={HA_SPOT} ha_url={HA_URL if HA_SPOT else '-'} power_topic={TOPIC_POWER}",
    flush=True,
)
if IDLE_THREADS:
    print(f"xmrig_status: Auto pause leaves {IDLE_THREADS} thread(s) running (Force Off still pauses)", flush=True)
if not PROFIT_WANTED:
    print("xmrig_status: basic stats only (no ELECTRICITY_HA_TOKEN / spot topic / fixed EUR per kWh)", flush=True)

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T)
client.on_connect = on_connect
client.on_message = on_message
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

try:
    while True:
        try:
            flush_pending_intensity()
            data = summary()
            publish_stats(data)
            publish_mode()
            apply_mode(data)
        except HTTP_ERRORS as err:
            print(f"xmrig_status: XMRig HTTP failed: {err!r}", flush=True)
        time.sleep(1.0)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
    conn.close()
    if ha_conn is not None:
        ha_conn.close()
