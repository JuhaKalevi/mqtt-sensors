#!/usr/bin/env python3
import json, sys, time, http.client
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.mqtt_common import get_hostname, get_mqtt_settings, create_client, make_sensor_discovery
from lib.env_common import env_on, price_combine

HOSTNAME = get_hostname()
DEVICE_ID = "xmr_btc_price"
DEVICE = {"identifiers": [DEVICE_ID], "name": "XMR/BTC", "manufacturer": "Kraken / KuCoin / Bitfinex", "model": "Price"}
CLIENT_ID = f"xmr-btc-{HOSTNAME}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]
AVAIL_T = f"{PREFIX}/sensor/xmr_btc/availability"
OBJ = "xmr_btc_price"

def sensor(name, obj):
    return make_sensor_discovery(
        name, f"{PREFIX}/sensor/{obj}/state", AVAIL_T, obj, DEVICE,
        unit="BTC", state_class="measurement", suggested_display_precision=8,
    )

def open_conn(host):
    return http.client.HTTPSConnection(host, timeout=15)

def ticker(conn, path, read):
    conn.request("GET", path)
    resp = conn.getresponse()
    body = resp.read()
    if resp.status != 200:
        raise RuntimeError(f"{conn.host} HTTP {resp.status} {body.decode(errors='replace')}")
    return read(json.loads(body))

def reset_conn(src):
    try:
        src["conn"].close()
    except Exception:
        pass
    src["conn"] = open_conn(src["host"])

def fetch_price(src):
    try:
        price = ticker(src["conn"], src["path"], src["read"])
        print(f"xmr_btc_price: {src['manufacturer']} {format(price, '.15g')} BTC", flush=True)
        return price
    except Exception as err:
        print(f"xmr_btc_price: {src['manufacturer']} failed: {err}", flush=True)
        reset_conn(src)
        return None

def kraken_last(data):
    pair = next(iter(data["result"].values()))
    return float(pair["c"][0])

def kucoin_last(data):
    return float(data["data"]["price"])

def bitfinex_last(data):
    return float(data[6])

SOURCE_SPECS = (
    ("kraken", "Kraken", "XMR_BTC_KRAKEN", "api.kraken.com", "/0/public/Ticker?pair=XMRXBT", kraken_last),
    ("kucoin", "KuCoin", "XMR_BTC_KUCOIN", "api.kucoin.com", "/api/v1/market/orderbook/level1?symbol=XMR-BTC", kucoin_last),
    ("bitfinex", "Bitfinex", "XMR_BTC_BITFINEX", "api-pub.bitfinex.com", "/v2/ticker/tXMRBTC", bitfinex_last),
)

SOURCES = []
for key, manufacturer, env_name, host, path, read in SOURCE_SPECS:
    if env_on(env_name, True):
        SOURCES.append({
            "key": key,
            "obj": f"xmr_btc_{key}_price",
            "name": f"{manufacturer} Price",
            "manufacturer": manufacturer,
            "host": host,
            "conn": open_conn(host),
            "path": path,
            "read": read,
        })

if not SOURCES:
    raise SystemExit("xmr_btc_price: enable at least one source")

COMBINE = price_combine("XMR_BTC", "off")
if COMBINE:
    COMBINE_MODE, COMBINE_TITLE, COMBINE_FN = COMBINE

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code != 0:
        print(f"xmr_btc_price: MQTT connect failed: {reason_code}", flush=True)
        return
    client.subscribe(f"{PREFIX}/status")
    if COMBINE:
        client.publish(f"{PREFIX}/sensor/{OBJ}/config", json.dumps(sensor(COMBINE_TITLE, OBJ)))
    for src in SOURCES:
        client.publish(f"{PREFIX}/sensor/{src['obj']}/config", json.dumps(sensor(src["name"], src["obj"])))
    client.publish(AVAIL_T, "online")
    print("xmr_btc_price: discovery published", flush=True)

def main():
    combine = COMBINE[0] if COMBINE else "off"
    sources = ", ".join(src["manufacturer"] for src in SOURCES)
    print(
        f"xmr_btc_price: sources={sources} combine={combine} "
        f"mqtt={settings['host']}:{settings['port']}",
        flush=True,
    )
    client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T, replay_states=True)
    client.on_connect = on_connect
    client.connect(settings["host"], settings["port"], keepalive=60)
    client.loop_start()
    try:
        while True:
            prices = []
            for src in SOURCES:
                price = fetch_price(src)
                if price is None:
                    continue
                prices.append(price)
                client.publish(f"{PREFIX}/sensor/{src['obj']}/state", format(price, ".15g"))
            if COMBINE and prices:
                client.publish(f"{PREFIX}/sensor/{OBJ}/state", format(COMBINE_FN(prices), ".15g"))
            time.sleep(60.0)
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(AVAIL_T, "offline")
        client.loop_stop()
        client.disconnect()
        for src in SOURCES:
            src["conn"].close()

if __name__ == "__main__":
    main()
