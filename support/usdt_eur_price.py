#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.mqtt_common import get_hostname, get_mqtt_settings, create_client, make_sensor_discovery
from lib.env_common import env_float, env_on, price_combine
from lib.http_common import HTTP_ERRORS, HeldHttp

HOSTNAME = get_hostname()
DEVICE_ID = "usdt_eur_price"
DEVICE = {"identifiers": [DEVICE_ID], "name": "USDT/EUR", "manufacturer": "Kraken", "model": "Price"}
CLIENT_ID = f"usdt-eur-{HOSTNAME}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]

OBJ = "usdt_eur_price"
AVAIL_T = f"{PREFIX}/sensor/usdt_eur/availability"
ATTRS = f"{PREFIX}/sensor/{OBJ}/attributes"

def sensor(name, obj, **extra):
    return make_sensor_discovery(name, f"{PREFIX}/sensor/{obj}/state", AVAIL_T, obj, DEVICE, unit="EUR", device_class="monetary", state_class="measurement",
                                 suggested_display_precision=4, **extra)

kraken_conn = HeldHttp("api.kraken.com", timeout=15, tls=True)

def kraken():
    status, data = kraken_conn.request_json("GET", "/0/public/Ticker?pair=USDTEUR")
    if status != 200:
        raise RuntimeError(f"api.kraken.com HTTP {status}")
    pair = next(iter(data["result"].values()))
    return float(pair["c"][0])

ALL_SOURCES = {"kraken": ("Kraken Price", kraken, kraken_conn, "USDT_EUR_KRAKEN")}
SOURCES = {key: (title, fetch, conn) for key, (title, fetch, conn, env_name) in ALL_SOURCES.items() if env_on(env_name, True)}
if not SOURCES:
    raise SystemExit("usdt_eur_price: enable at least one source")
COMBINE = price_combine("USDT_EUR", "avg")
SLIPPAGE_PCT = env_float("USDT_EUR_SLIPPAGE_PCT", 0)

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        if COMBINE:
            mode, title, _ = COMBINE
            client.publish(f"{PREFIX}/sensor/{OBJ}/config", json.dumps(sensor(title, OBJ, json_attributes_topic=ATTRS)))
        for src, (name, _, _) in SOURCES.items():
            obj = f"usdt_eur_{src}_price"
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
                    client.publish(f"{PREFIX}/sensor/usdt_eur_{src}_price/state", format(price, ".15g"))
                if COMBINE:
                    mode, _, combine_fn = COMBINE
                    client.publish(f"{PREFIX}/sensor/{OBJ}/state", format(combine_fn(prices), ".15g"))
                    client.publish(ATTRS, json.dumps({"mode": mode, "slippage_pct": SLIPPAGE_PCT}))
            except HTTP_ERRORS as err:
                print(f"usdt_eur_price: HTTP failed: {err!r}", flush=True)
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
