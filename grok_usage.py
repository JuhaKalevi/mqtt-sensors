#!/usr/bin/env python3

import json, time
from lib.mqtt_common import get_hostname, get_mqtt_settings, create_client, make_sensor_discovery
from lib.env_common import env_required, env_float
from lib.http_common import HTTP_ERRORS, HeldHttp

HOSTNAME = get_hostname()
DEVICE = {"identifiers": ["grok"], "name": "Grok", "manufacturer": "xAI", "model": "Usage"}
CLIENT_ID = f"grok-{HOSTNAME}"
settings = get_mqtt_settings()
PREFIX = settings["prefix"]
AUTH_PATH = env_required("GROK_USAGE_AUTH_PATH")
INTERVAL = env_float("GROK_USAGE_INTERVAL_SEC", 240)

OBJ = "grok_usage"
AVAIL_T = f"{PREFIX}/sensor/grok/availability"
STATE = f"{PREFIX}/sensor/{OBJ}/state"
ATTRS = f"{PREFIX}/sensor/{OBJ}/attributes"
CONFIG = f"{PREFIX}/sensor/{OBJ}/config"
DISCOVERY = make_sensor_discovery("Grok Usage", STATE, AVAIL_T, OBJ, DEVICE,
                                  unit="%", state_class="measurement", json_attributes_topic=ATTRS)

conn = HeldHttp("cli-chat-proxy.grok.com", timeout=15, tls=True)
conn.connect()

def token():
    with open(AUTH_PATH) as f:
        auth = json.load(f)
    return next(v["key"] for k, v in auth.items() if k.startswith("https://auth.x.ai::"))

def usage():
    status, body = conn.request("GET", "/v1/billing?format=credits", headers={
        "Authorization": f"Bearer {token()}",
        "x-xai-token-auth": "xai-grok-cli",
        "Accept": "application/json",
    })
    if status != 200:
        raise SystemExit(f"grok_usage: HTTP {status} {body.decode(errors='replace')}")
    try:
        return json.loads(body)["config"]
    except json.JSONDecodeError:
        conn.close()
        raise

def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        client.subscribe(f"{PREFIX}/status")
        client.publish(CONFIG, json.dumps(DISCOVERY))
        client.publish(AVAIL_T, "online")

client = create_client(CLIENT_ID, settings, will_topic=AVAIL_T)
client.on_connect = on_connect
client.connect(settings["host"], settings["port"], keepalive=60)
client.loop_start()

try:
    while True:
        try:
            cfg = usage()
            attrs = {"reset": cfg["currentPeriod"]["end"], "period": cfg["currentPeriod"]["type"]}
            attrs.update({p["product"]: p.get("usagePercent", 0.0) for p in cfg.get("productUsage", [])})
            client.publish(ATTRS, json.dumps(attrs), retain=True)
            client.publish(STATE, str(cfg.get("creditUsagePercent", 0.0)), retain=True)
        except HTTP_ERRORS as err:
            print(f"grok_usage: HTTP failed: {err!r}", flush=True)
        time.sleep(INTERVAL)
except KeyboardInterrupt:
    pass
finally:
    client.publish(AVAIL_T, "offline")
    client.loop_stop()
    client.disconnect()
    conn.close()
