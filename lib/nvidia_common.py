import json, os, re, subprocess
from lib.mqtt_common import (
    id_slug, slot_id, make_child_device, make_power_discovery, make_energy_discovery, make_sensor_discovery
)

VRAM_NEAR_FULL = 90.0


SLOWDOWN_FIELDS = (
    "clocks_event_reasons.hw_slowdown",
    "clocks_event_reasons.hw_thermal_slowdown",
    "clocks_event_reasons.hw_power_brake_slowdown",
    "clocks_event_reasons.sw_thermal_slowdown",
)
STALL_FIELDS = ["pcie.link.gen.gpucurrent", "pcie.link.width.current", *SLOWDOWN_FIELDS]


BOARD_PARTNERS = {
    0x1462: "MSI",
    0x1043: "ASUS",
    0x1458: "Gigabyte",
    0x19DA: "ZOTAC",
    0x3842: "EVGA",
    0x1569: "Palit",
    0x10B0: "Gainward",
    0x196E: "PNY",
}

def partner_prefix(sub_device_id):
    raw = str(sub_device_id or "").strip()
    if not raw or raw.startswith("["):
        return ""
    try:
        value = int(raw, 16)
    except ValueError:
        return ""
    vendor = value & 0xFFFF
    if vendor == 0x10DE:
        return ""
    return BOARD_PARTNERS.get(vendor, "")

def gpu_child_name(name, sub_device_id=""):
    prefix = partner_prefix(sub_device_id)
    return f"{prefix} {name}" if prefix else name

def clean_gpu_name(name):
    name = re.sub(r"^NVIDIA\s+", "", name, flags=re.I)
    name = re.sub(r"\s+", " ", name).strip()
    return name or "GPU"

def short_model(name):
    return re.sub(r"[^A-Za-z0-9]+", "", re.sub(r"^(NVIDIA\s+)?(GeForce\s+)?", "", name.strip(), flags=re.I)) or "GPU"

def gpu_device_id(uuid):
    return id_slug(uuid)

def gpu_stat_id(uuid, name, metric):
    return f"{gpu_device_id(uuid)}_{short_model(name)}_{metric}"

def gpu_device(uuid, name, machine_device, sub_device_id=""):
    return make_child_device(machine_device, gpu_device_id(uuid), gpu_child_name(name, sub_device_id))

def _hidden_run(args):
    kw = dict(capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 0
        kw["startupinfo"] = info
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(args, **kw)

def gpu_inventory():
    out = _hidden_run(["nvidia-smi", "--query-gpu=index,uuid,name,pci.bus_id,pci.sub_device_id", "--format=csv,noheader"]).stdout
    rows = [[p.strip() for p in line.split(",")] for line in out.splitlines() if line.count(",") == 4]
    return [{"idx": int(r[0]), "uuid": r[1], "name": clean_gpu_name(r[2]), "bus": int(r[3].split(":")[1], 16), "sub_device_id": r[4]} for r in rows]

def parse_line(line):
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return None
    try:
        idx = int(parts[0])
    except ValueError:
        return None
    try:
        power = float(parts[3])
    except ValueError:
        power = 0.0
    return {"idx": idx, "name": clean_gpu_name(parts[1]), "sub_device_id": parts[2], "power": power, "uuid": parts[-1], "extra": parts[4:-1]}

def read_n(proc, n):
    rows = []
    while len(rows) < n:
        line = proc.stdout.readline()
        if not line:
            return None
        row = parse_line(line.strip())
        if row:
            rows.append(row)
    return rows

def no_data(rc, output):
    return f"nvidia-smi produced no data (rc={rc}): {' '.join(output.split())[:500] or 'no output'}"

def stall_fields(stats):
    return list(STALL_FIELDS) if stats else []

def mem_total_index(stats):
    return len(stats) + (len(STALL_FIELDS) if stats else 0)

def stat_value(stats, extra, i):
    if stats[i][0] == "memory.used":
        return str(float(extra[i]) / float(extra[mem_total_index(stats)]) * 100)
    return extra[i]

def _ok(val):
    return bool(val) and not val.startswith("[")

def stall_field(extra, stats, name):
    if not stats:
        return None
    try:
        i = len(stats) + STALL_FIELDS.index(name)
    except ValueError:
        return None
    if i >= len(extra):
        return None
    val = extra[i]
    return val if _ok(val) else None

def _reason_active(val):
    return val is not None and val.strip().lower() == "active"

def _stall_entity(prefix, availability_topic, g, device, metric, title, unit, device_class, state_class):
    obj = gpu_stat_id(g["uuid"], g["name"], metric)
    state = f"{prefix}/sensor/{obj}/state"
    attrs = f"{prefix}/sensor/{obj}/attributes"
    disc = make_sensor_discovery(
        title, state, availability_topic, obj, device, unit, device_class, state_class,
        json_attributes_topic=attrs, entity_category="diagnostic")
    return {"state": state, "config": f"{prefix}/sensor/{obj}/config", "disc": disc, "attrs": attrs}

def gpu_entities(prefix, availability_topic, g, stats, machine_device, multi):
    device = gpu_device(g["uuid"], g["name"], machine_device, g.get("sub_device_id"))

    def topics(metric):
        obj = gpu_stat_id(g["uuid"], g["name"], metric)
        return obj, f"{prefix}/sensor/{obj}/state", f"{prefix}/sensor/{obj}/config"

    def slot_topics(metric):
        obj = slot_id(f"gpu{g['idx']}_{metric}")
        return obj, f"{prefix}/sensor/{obj}/state", f"{prefix}/sensor/{obj}/config"

    base = f"{g['name']} (GPU {g['idx']})" if multi else g["name"]
    obj_p, state_p, config_p = slot_topics("power")
    obj_e, state_e, config_e = slot_topics("energy")
    entry = {
        "idx": g["idx"], "state_p": state_p, "state_e": state_e, "config_p": config_p, "config_e": config_e,
        "disc_p": make_power_discovery(f"{base} Power", state_p, availability_topic, obj_p, machine_device),
        "disc_e": make_energy_discovery(f"{base} Energy", state_e, availability_topic, obj_e, machine_device),
        "energy_wh": 0.0, "stats": [], "mem_attrs": None,
        "stall": {"link": None, "slowdown": None, "slowdown_changes": 0, "last_slowdown": None},
    }
    extra = g.get("extra") or []
    for i, s in enumerate(stats):
        if i >= len(extra) or extra[i].startswith("["):
            continue
        obj, state, config = topics(s[1])
        disc = make_sensor_discovery(
            s[2], state, availability_topic, obj, device, s[3], s[4], "measurement" if s[3] else None)
        if s[0] == "memory.used":
            attrs = f"{prefix}/sensor/{obj}/attributes"
            disc["json_attributes_topic"] = attrs
            entry["mem_attrs"] = attrs
        entry["stats"].append((i, state, config, disc))
    stall = entry["stall"]
    if stall_field(extra, stats, "pcie.link.gen.gpucurrent") is not None and stall_field(extra, stats, "pcie.link.width.current") is not None:
        stall["link"] = _stall_entity(prefix, availability_topic, g, device, "pcie_link", "PCIe Link", None, None, None)
    if any(stall_field(extra, stats, name) is not None for name in SLOWDOWN_FIELDS):
        stall["slowdown"] = _stall_entity(prefix, availability_topic, g, device, "throttle_slowdown", "Throttle Slowdown", None, None, "measurement")
    return entry

def gpu_discovery(g):
    yield g["config_p"], g["disc_p"]
    yield g["config_e"], g["disc_e"]
    for _, _, config, disc in g["stats"]:
        yield config, disc
    for key in ("link", "slowdown"):
        ent = g["stall"][key]
        if ent:
            yield ent["config"], ent["disc"]

def publish_gpu_extras(client, g, extra, stats):
    if g["mem_attrs"]:
        i = next((j for j, s in enumerate(stats) if s[0] == "memory.used"), None)
        if i is not None and i < len(extra) and not extra[i].startswith("["):
            pct = float(extra[i]) / float(extra[mem_total_index(stats)]) * 100
            client.publish(g["mem_attrs"], json.dumps({"near_full": int(pct >= VRAM_NEAR_FULL)}))
    stall = g["stall"]
    gen = stall_field(extra, stats, "pcie.link.gen.gpucurrent")
    width = stall_field(extra, stats, "pcie.link.width.current")
    if stall["link"] and gen is not None and width is not None:
        client.publish(stall["link"]["state"], f"{gen}x{width}")
        client.publish(stall["link"]["attrs"], json.dumps({"gen": gen, "width": width}))
    if stall["slowdown"]:
        flags = {name.split(".")[-1]: int(_reason_active(stall_field(extra, stats, name)))
                 for name in SLOWDOWN_FIELDS if stall_field(extra, stats, name) is not None}
        slow = int(any(flags.values()))
        if stall["last_slowdown"] is not None and slow != stall["last_slowdown"]:
            stall["slowdown_changes"] += 1
        stall["last_slowdown"] = slow
        client.publish(stall["slowdown"]["state"], str(slow))
        client.publish(stall["slowdown"]["attrs"], json.dumps({"changes": stall["slowdown_changes"], **flags}))
