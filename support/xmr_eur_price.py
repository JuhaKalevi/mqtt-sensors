#!/usr/bin/env python3

import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.mqtt_common import get_hostname, get_mqtt_settings, create_client, make_sensor_discovery
from lib.http_common import HTTP_ERRORS, HeldHttp

HOSTNAME = get_hostname()
DEVICE_ID = "xmr_eur_price"
DEVICE = {"identifiers": [DEVICE_ID], "name": "XMR/EUR", "manufacturer": "Kraken", "model": "Price"}
CLIENT_ID = f"xmr-eur-{HOSTNAME}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]

OBJ = "xmr_eur_price"
AVAIL_T = f"{PREFIX}/sensor/xmr_eur/availability"
STATE = f"{PREFIX}/sensor/{OBJ}/state"
CONFIG = f"{PREFIX}/sensor/{OBJ}/config"

DISCOVERY = make_sensor_discovery("XMR/EUR Price", STATE, AVAIL_T, OBJ, DEVICE, unit="EUR", device_class="monetary", state_class="measurement",
                                  suggested_display_precision=2)

conn = HeldHttp("api.kraken.com", timeout=15, tls=True)

def spot():
    status, data = conn.request_json("GET", "/0/public/Ticker?pair=XMREUR")
    if status != 200:
        raise RuntimeError(f"api.kraken.com HTTP {status}")
    pair = next(iter(data["result"].values()))
    return float(pair["c"][0])

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG, json.dumps(DISCOVERY))
        client.publish(AVAIL_T, "online")

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T)
conn.connect()
client.on_connect = on_connect
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

try:
    while True:
        try:
            price = spot()
        except HTTP_ERRORS as err:
            print(f"xmr_eur_price: HTTP failed: {err!r}", flush=True)
        else:
            client.publish(STATE, format(price, ".15g"), retain=True)
        time.sleep(60.0)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
    conn.close()
