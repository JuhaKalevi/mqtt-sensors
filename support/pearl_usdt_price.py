#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.mqtt_common import get_hostname, get_mqtt_settings, create_client, make_sensor_discovery
from lib.env_common import env_float, env_on, price_combine
from lib.http_common import HTTP_ERRORS, HeldHttp

HOSTNAME = get_hostname()
DEVICE_ID = "pearl_usdt_price"
DEVICE = {"identifiers": [DEVICE_ID], "name": "PEARL/USDT", "manufacturer": "Gate / NEAR Intents", "model": "Price"}
CLIENT_ID = f"pearl-usdt-{HOSTNAME}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]

OBJ = "pearl_usdt_price"
AVAIL_T = f"{PREFIX}/sensor/pearl_usdt/availability"
ATTRS = f"{PREFIX}/sensor/{OBJ}/attributes"

def sensor(name, obj, **extra):
    return make_sensor_discovery(name, f"{PREFIX}/sensor/{obj}/state", AVAIL_T, obj, DEVICE, unit="USDT", state_class="measurement",
                                 suggested_display_precision=4, **extra)

gate_conn = HeldHttp("api.gateio.ws", timeout=15, tls=True)

def gate():
    status, data = gate_conn.request_json("GET", "/api/v4/spot/tickers?currency_pair=PEARL_USDT")
    if status != 200:
        raise RuntimeError(f"api.gateio.ws HTTP {status}")
    return float(data[0]["last"])

near_intents_conn = HeldHttp("1click.chaindefuser.com", timeout=15, tls=True)

def near_intents():
    status, data = near_intents_conn.request_json("GET", "/v0/tokens", headers={"User-Agent": "mqtt-sensors"})
    if status != 200:
        raise RuntimeError(f"1click.chaindefuser.com HTTP {status}")
    usd = {t["assetId"]: float(t["price"]) for t in data}
    return usd["nep141:prl.omft.near"] / usd["nep141:usdt.tether-token.near"]

ALL_SOURCES = {
    "gate": ("Gate Price", gate, gate_conn, "PEARL_USDT_GATE"),
    "near_intents": ("NEAR Intents Price", near_intents, near_intents_conn, "PEARL_USDT_NEAR_INTENTS"),
}
SOURCES = {key: (title, fetch, conn) for key, (title, fetch, conn, env_name) in ALL_SOURCES.items() if env_on(env_name, True)}
if not SOURCES:
    raise SystemExit("pearl_usdt_price: enable at least one source")
COMBINE = price_combine("PEARL_USDT", "avg")
SLIPPAGE_PCT = env_float("PEARL_USDT_SLIPPAGE_PCT", 0)

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        if COMBINE:
            mode, title, _ = COMBINE
            client.publish(f"{PREFIX}/sensor/{OBJ}/config", json.dumps(sensor(title, OBJ, json_attributes_topic=ATTRS)))
        for src, (name, _, _) in SOURCES.items():
            obj = f"pearl_usdt_{src}_price"
            client.publish(f"{PREFIX}/sensor/{obj}/config", json.dumps(sensor(name, obj)))
        client.publish(AVAIL_T, "online")

def main():
    for _, _, conn in SOURCES.values():
        conn.connect()
    client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T, replay_states=True)
    client.on_connect = on_connect
    client.connect(settings["host"], settings["port"], keepalive=60)
    client.loop_start()
    try:
        while True:
            try:
                prices = []
                for src, (_, fetch, _) in SOURCES.items():
                    price = fetch()
                    prices.append(price)
                    client.publish(f"{PREFIX}/sensor/pearl_usdt_{src}_price/state", format(price, ".15g"))
                if COMBINE:
                    mode, _, combine_fn = COMBINE
                    client.publish(f"{PREFIX}/sensor/{OBJ}/state", format(combine_fn(prices), ".15g"))
                    client.publish(ATTRS, json.dumps({"mode": mode, "slippage_pct": SLIPPAGE_PCT}))
            except HTTP_ERRORS as err:
                print(f"pearl_usdt_price: HTTP failed: {err!r}", flush=True)
            time.sleep(60.0)
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(AVAIL_T, "offline")
        client.loop_stop()
        client.disconnect()
        for _, _, conn in SOURCES.values():
            conn.close()

if __name__ == "__main__":
    main()
