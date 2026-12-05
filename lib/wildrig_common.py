import os
from lib.env_common import env_str
from lib.mining_common import WILDRIG_MODES, load_mode

SERVICE = "wildrig-multi"
MODE_KEY = "WILDRIG_MINING_MODE"

def env_file():
    path = env_str("WILDRIG_ENV_FILE")
    if path:
        return path
    if os.name == "nt":
        root = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return os.path.join(root, "wildrig-multi", "wildrig-multi.env")
    return "/etc/default/wildrig-multi"

def read_env(path, n_cards):
    env = {}
    try:
        with open(path) as f:
            for line in f:
                key, _, value = line.strip().lstrip("#").strip().partition("=")
                env[key.strip()] = value.strip()
    except FileNotFoundError:
        raise SystemExit(f"{path}: missing (WILDRIG_GPU_LIST / WILDRIG_INTENSITY)")
    try:
        gpu_list = [int(v) for v in env["WILDRIG_GPU_LIST"].split(",") if v]
        listed = [int(v) for v in env["WILDRIG_INTENSITY"].split(",") if v]
    except KeyError as err:
        raise SystemExit(f"{path}: missing {err.args[0]}")
    saved = [int(v) for v in env.get("WILDRIG_INTENSITY_ALL", "").split(",") if v.isdigit()]
    intensity = saved if len(saved) == n_cards and all(v in range(32) for v in saved) else [0] * n_cards
    if len(listed) == n_cards != len(gpu_list):
        intensity = listed
    elif len(listed) == len(gpu_list) and all(i in range(n_cards) for i in gpu_list):
        for i, v in zip(gpu_list, listed):
            intensity[i] = v
    if len(listed) not in (len(gpu_list), n_cards) or not gpu_list or any(i not in range(n_cards) for i in gpu_list) or any(v not in range(32) for v in intensity):
        raise SystemExit(f"{path}: WILDRIG_GPU_LIST needs at least one index below {n_cards}, WILDRIG_INTENSITY one value 0..31 per listed GPU, in list order")
    return gpu_list, intensity

def write_env(path, new_list, new_intensity, n_cards):
    mode = load_mode(path, MODE_KEY, WILDRIG_MODES)
    selected = [new_intensity[i] for i in new_list]
    args = f"--gpu-list {','.join(map(str, new_list))}"
    if any(selected):
        args += f" --gpu-intensity {','.join(str(v) if v else '*' for v in selected)}"
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        f.write(f"WILDRIG_GPU_LIST={','.join(map(str, new_list))}\nWILDRIG_INTENSITY={','.join(map(str, selected))}\n")
        if len(new_list) < n_cards:
            f.write(f"# WILDRIG_INTENSITY_ALL={','.join(map(str, new_intensity))}\n")
        f.write(f"WILDRIG_ARGS={args}\n")
        if mode:
            f.write(f"{MODE_KEY}={mode}\n")
    os.replace(tmp, path)
    return new_list, new_intensity

def hashrate(avgs):
    return float(avgs[1] or avgs[0] or 0)

def revenue_eur_per_hour(hr, rate, prices, slippage):
    pearl_eur = prices["pearl_usdt"] * (1 - slippage["pearl_usdt"] / 100.0) * prices["usdt_eur"] * (1 - slippage["usdt_eur"] / 100.0)
    return hr * rate / 24.0 * pearl_eur

def live_gpu_stats(data, by_bus, mining, gpu_list, note):
    live = {}
    if data is None:
        return live
    hw, res, threads = data.get("hwmon") or {}, data["results"], data["hashrate"]["threads"]
    buses, watts = hw.get("busID") or [], hw.get("power") or []
    accepted, rejected = res.get("shares_accepted") or [], res.get("shares_rejected") or []
    if not len(buses) == len(threads) == len(watts) == len(accepted) == len(rejected):
        note(f"API per-GPU arrays differ in length (busID {len(buses)}, threads {len(threads)}, power {len(watts)}, shares {len(accepted)}/{len(rejected)}), per-GPU values skipped")
        return live
    for k, bus in enumerate(buses):
        card = by_bus.get(bus)
        if card is None:
            note(f"API GPU {k} on bus {bus} matches no nvidia-smi GPU (starting up?), skipped")
        elif card["g"]["idx"] not in mining:
            note(f"API reports bus {bus} (GPU {card['g']['idx']}), not in WILDRIG_GPU_LIST {gpu_list}: shown as disabled (the API lists every GPU, or WildRig numbers GPUs differently from nvidia-smi)")
        else:
            acc, rej = int(accepted[k]), int(rejected[k])
            hr10 = float(threads[k][0] or 0) if threads[k] else 0.0
            live[bus] = (hashrate(threads[k]), float(watts[k]), 0.0 if acc + rej == 0 else rej * 100.0 / (acc + rej), hr10)
    return live
