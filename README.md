# mqtt-sensors

Long-lived root processes that publish host stats to MQTT with Home Assistant discovery. One process per collector. No framework, no `requirements.txt`, no pip.

- [SECURITY.md](SECURITY.md): supply-chain / root policy.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md): fail-fast and minimalism.
- [AGENT.md](AGENT.md): contract for coding agents adding a sensor.
- [windows/](windows/README.md): Windows collectors and tray launcher.
- [.env.example](.env.example): all settings, with defaults.

Collectors on a host share one Home Assistant device `linux_host_<slot>`, named `<slot>` with underscores as spaces. `<slot>` is `MACHINE_ID` from `.env` (Finnish area + machine, e.g. `Olohuone_PC1`), else the hostname. GPUs, drives and peripheral batteries are child devices of the machine: they inherit its area, and deleting the machine removes them. Assign an area to each machine device. To change the order of devices in views, stop the collectors, delete the devices in Home Assistant, then start the collectors in the order you want. Stale entities are removed by deleting them in Home Assistant; see [Removing entities](#removing-entities).

![Home Assistant — M710q](screen.png)

![Home Assistant — B850Pro](screen2.png)

## Collectors

| collector | what HA shows | source (held open) |
|---|---|---|
| `cpu_package_power.py` | package power (W), energy (kWh) | RAPL `energy_uj` fd |
| `nvidia_gpu_power.py` | per GPU: power (W), energy (kWh); GPU count on the machine | one `nvidia-smi --loop=1` |
| `chia_farm_size.py` | plots, on-disk TiB, effective TiB, netspace EiB, ETA to win (s) | farmer `:8559` + full node `:8555` TLS |
| `chia_recompute_server_processing_time.py` | recompute processing time (s) | `journalctl -u chia_recompute_server -f` |
| `chia_harvester_processing_time.py` | harvester processing time (s), plot count | uid 1000 `debug.log` fd, reopened on daily rotate |
| `loginctl_active_users.py` | comma-separated users with `active`/`online` sessions | `/run/systemd/users` |
| `lightdm_active.py` | switch: LightDM running | `lightdm.service` |
| `ollama_active.py` | switch: Ollama running | `ollama.service` |
| `bluetooth_audio.py` | switches: Bluetooth service, Bluetooth radio; connected Bluetooth devices, audio outputs and inputs (names as attributes), default output; Bluetooth errors (diagnostic) | `bluetoothctl`, uid 1000 `pactl`, journal, sysfs, `BLUETOOTH_AUDIO_INTERVAL_SEC` |
| `hwmon_drive_temperature.py` | per-drive temperature (°C), diagnostic | `/sys/class/hwmon` + SAT `SG_IO`, every 60 s |
| `power_supply_battery.py` | per-battery capacity (%) | `/sys/class/power_supply`, each second |
| `hwmon_sensors.py` | every hwmon temperature (°C), fan (RPM) and voltage (V) | held `/sys/class/hwmon` fds, 5 s |
| `input_apm.py` | mouse, keyboard and total actions per minute | `/dev/input/event*`, 5 s |
| `kmsg_reset_reason.py` | previous system reset reason (text, hex `code` attribute), once per boot | `/dev/kmsg` |
| `interrupts_rate.py` | total and max-per-CPU interrupt rate (irq/s), LOC/RES/CAL/TLB/IWI; top device sources as attributes | `/proc/interrupts`, 1 s |
| `psi_stall.py` | CPU/memory/I/O some and memory/I/O full stall (% of last second); avg10 as attributes | `/proc/pressure`, 1 s |
| `collector_cost.py` | all collectors' CPU (%) and voluntary/nonvoluntary context-switch rates; per-collector breakdown as attributes | `/proc/<pid>/stat` + `status`, 1 s |
| `nvidia_xid.py` | NVIDIA Xid error count (current boot), `last_xid` and `last_source` as attributes | `/dev/kmsg` |
| `etc_debian_version.py` | contents of `/etc/debian_version` (text), on change | inotify on `/etc` |
| `xmrig_status.py` | hashrate (H/s, 60 s), reject ratio (%), mining mode select, intensity slider (0–100%), profitability factor | XMRig HTTP + MQTT inputs |
| `wildrig_status.py` | mining mode select; per GPU: enable switch, intensity slider (0 = miner's automatic, 1–31), hashrate, reject ratio (%), Pearl profitability factor | WildRig Multi HTTP + MQTT inputs, `nvidia-smi` once at start |
| `support/xmr_eur_price.py` | XMR/EUR (EUR) | Kraken public ticker, 60 s |
| `support/xmr_btc_price.py` | XMR/BTC optional combined `Price` + `Kraken Price` + `KuCoin Price` + `Bitfinex Price` (BTC) | public tickers, 60 s |
| `support/xmr_network.py` | Monero difficulty, nominal / difficulty-period / current block time (s), block reward (XMR), XMR/H/s/day | xmrchain.net, 60 s |
| `support/pearl_usdt_price.py` | PEARL/USDT `Price` (avg/max/min of sources) + `Gate Price` + `NEAR Intents Price` (USDT) | Gate public spot ticker, NEAR Intents 1Click token prices, 60 s |
| `support/usdt_eur_price.py` | USDT/EUR `Price` (avg/max/min of sources) + `Kraken Price` (EUR) | Kraken public ticker, 60 s |
| `support/pearl_network.py` | Pearl difficulty, nominal / difficulty-period / current block time (s), block reward (PEARL), PEARL/H/s/day | pearlchain.live, 60 s |
| `grok_usage.py` | Grok subscription credit usage (%), reset time and per-product shares as attributes | Grok CLI billing endpoint, `GROK_USAGE_INTERVAL_SEC` |

Run only the collectors that apply. Energy is `total_increasing` kWh integrated in RAM and resets on start. Processing times publish full precision with 1 decimal displayed; do not average.

- **Chia:** paths are uid 1000's `.chia/mainnet`.
- **Batteries:** sysfs `type=Battery` with `capacity`. `scope=System` stays on the host device; others are child devices named by model. Nodes with the same `model_name` are one battery. A peripheral that leaves is cleared; a machine that has it now republishes it as its child.
- **Market pairs** (`XMR/EUR`, `XMR/BTC`, `PEARL/USDT`, `USDT/EUR`) are real exchange-traded pairs, one device each. Combine and per-source settings are under Configuration. Expected coin/day ≈ local hashrate × coin/H/s/day.

Topics: `$MQTT_PREFIX/{sensor,binary_sensor,switch,number,select}/<object>/…` (`config`, `state`, and `set` for switches, numbers and selects). The Home Assistant entity id is `<platform>.<object>`.

## XMRig

Needs the HTTP API (`XMRIG_HOST`/`XMRIG_PORT`, `XMRIG_TOKEN` when set). The mining mode and intensity slider need `http.restricted=false`.

- **Mining mode:** the `XMRig Mining Mode` select is the only machine-level control: `Auto`, `Auto (Manual Intensity)`, `Force On`, `Force On (Manual Intensity)` or `Force Off`. `Force On` resumes and `Force Off` pauses, re-applied every second. `Auto` variants resume at profitability factor ≥ 1.0 and pause below it, at least 5 min between automatic changes and none in the first minute after start. Missing, stale or invalid market inputs, and a hashrate of 0 while the pool is down, are treated as no factor and Auto holds the current state; the factor uses the last good hashrate and watts, so a paused miner can still resume when that value is ≥ 1.0. With no last-good metrics yet, Auto resumes after warm-up to measure. `Auto` and `Force On` also run automatic thread reduction; the Manual Intensity variants leave the intensity slider in charge. The choice is saved as `XMRIG_MINING_MODE` (`auto`, `auto_manual`, `on`, `on_manual`, `off`) in `XMRIG_MODE_FILE` (default `/etc/default/xmrig-mqtt`, `%PROGRAMDATA%\xmrig-mqtt\xmrig-mqtt.env` on Windows) and survives restarts; before the first choice the miner is left alone and the select has no state. `XMRIG_MODE=control` (default `read_only`) lets the select act; `read_only` shows the saved mode and ignores commands. `XMRIG_IDLE_THREADS` (empty or 0, default) keeps Auto pauses as a full pause; set to `1` and Auto instead leaves that many threads running (Force Off still pauses). Hashrate is still published live; the profitability factor keeps the hashrate and watts from just before the idle drop.
- **Intensity:** threads = `floor(percent * os.cpu_count() / 100)` via `GET`/`PUT /2/config`; a non-zero slider is at least 1 thread. The published value is 0% when the miner is fully paused, and the actual idle intensity when `XMRIG_IDLE_THREADS` is in use. In `control` mode, dragging the slider to 0% selects `Force Off`; resuming restores the previous intensity. With XMRig `autosave`, a thread change persists to `config.json`. Automatic thread reduction (`MiningIntensity` and `Contention` in `lib/xmrig_common.py`, shared with Windows) runs in `Auto` and `Force On`. Hints `XMRIG_POWER_BASELINE_W` and `XMRIG_HASHRATE_PLATEAU_HS` apply from the start; a measurement replaces a hint only within ±5%. A slider command in those modes cancels the current automatic state.
- **Reject ratio:** `(shares_total - shares_good) / shares_total`.
- **Profitability factor:** `revenue / cost` (1.0 ≈ break-even). Needs a spot price (see Configuration), MQTT package power, and retained `xmr_per_hs_day` plus XMR/EUR. Missing inputs are printed once a minute.
- **Mining power:** raw package watts until a 100%-intensity baseline exists (first ~5 min at 100%, or `XMRIG_POWER_BASELINE_W` immediately). Then `min(package_W, f * baseline)` when `f = threads/max_threads < 1`.

## WildRig Multi

Pearl (`pearlhash`) on NVIDIA GPUs. The miner is the system unit `wildrig-multi.service` with a read-only JSON API on `WILDRIG_HOST`:`WILDRIG_PORT` (default `127.0.0.1:60061`) and GPU selection from `/etc/default/wildrig-multi`, which must exist:

```
WILDRIG_GPU_LIST=0,1
WILDRIG_INTENSITY=0,0
WILDRIG_ARGS=--gpu-list 0,1
```

WildRig has no control API. `WILDRIG_MODE=control` (default `read_only`) lets the `WildRig Mining Mode` select start and stop the unit, and lets per-GPU enable switches and intensity sliders rewrite `/etc/default/wildrig-multi` and restart the unit while it runs; `read_only` shows the saved mode and ignores commands. The select is the only machine-level control: `Force On` starts and `Force Off` stops the unit (re-applied every second); `Auto` starts it at a profitability factor ≥ 1.0 and stops it below, at least 5 min between automatic changes and none in the first minute after start. WildRig has no automatic intensity. The Auto factor is all enabled GPUs together (summed revenue over summed power, each GPU's last good mining values). Missing, stale or invalid market inputs, and a hashrate of 0 while the pool is down, are treated as no factor and Auto holds the current state; a stopped unit can still start when the factor from those last-good values is ≥ 1.0. With no last-good metrics yet, Auto starts after warm-up to measure. The choice is saved as `WILDRIG_MINING_MODE=auto|on|off` in the same file and survives restarts and per-GPU rewrites; before the first choice the unit is left alone and the select has no state. The select is on the machine device; everything else is on the GPU child device, matched by PCI bus (`hwmon.busID` against nvidia-smi `pci.bus_id`). Profitability uses Pearl/USDT × USDT/EUR with slippage, and either `ELECTRICITY_EUR_PER_KWH_TOPIC` or `ELECTRICITY_EUR_PER_KWH` (no Home Assistant poll). Windows: `windows/wildrig_status.py` publishes the same entities; see [windows/README.md](windows/README.md).

## Other collectors

`lightdm_active.py` and `ollama_active.py` are switches. `LIGHTDM_SWITCH_MODE` and `OLLAMA_SWITCH_MODE` are `read_only` (default: commands are ignored and the real state is republished) or `control` (start/stop the unit).

`bluetooth_audio.py`: `BLUETOOTH_SWITCH_MODE=control` lets `Bluetooth Service` restart (`ON`) or stop (`OFF`) `bluetooth.service`, and `Bluetooth Radio` power the adapter on (clearing an rfkill soft block) or off. A service that will not come back on, or a radio that stays off with `adapter: missing`, usually needs a reboot. `Bluetooth Errors` counts warnings and errors from `bluetooth.service` and Bluetooth kernel messages this boot within `BLUETOOTH_ERRORS_WINDOW_SEC`. Audio is read with `pactl` as uid 1000 (PulseAudio or PipeWire); it is unknown when that user has no sound server.

`NVIDIA_GPU_STATS` set to any non-empty value adds GPU health stats; empty or unset keeps power and energy only. Fields reported as `[N/A]` / `[Not Supported]` get no entity.

`hwmon_sensors.py` publishes every input except chips in `HWMON_SENSORS_EXCLUDE`. Only CPU and GPU temperatures sit on the main device view; other readings are diagnostic.

`kmsg_reset_reason.py` runs once per boot and has no availability topic.

`hwmon_drive_temperature.py`: temperature is diagnostic. A drive that disappears while the collector runs is cleared; a drive gone before this collector started stays under the old machine until you delete it in Home Assistant. USB drives get ` (USB)` in the name. Some USB enclosures need a `usb-storage` quirk if UAS blocks SAT; the collector logs a suggestion when that happens.

## Grok usage

`grok_usage.py` polls `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits` every `GROK_USAGE_INTERVAL_SEC` seconds (default 240; stay under the endpoint's idle drop, around 250–290 s) on one held connection, with the bearer token from the Grok CLI's `auth.json`. Non-200 replies (such as 401) are logged and retried with backoff; the collector stays online. It has its own HA device `Grok` (identifier `grok`). Run it on one host only.

1. Install the Grok CLI as the user whose subscription it is.
2. `grok login --device-auth` as that user. It writes `~/.grok/auth.json`.
3. Set `GROK_USAGE_AUTH_PATH` to that file's absolute path in `.env` (required).
4. `systemctl enable --now /root/mqtt-sensors/systemd/grok_usage.service`

The collector re-reads the file each poll and never writes it. The CLI's refresh tokens are single-use, so a second refresher would invalidate the login. The access token lasts only hours. Copy `systemd/user/grok-auth-refresh.service` and `systemd/user/grok-auth-refresh.timer` to `~/.config/systemd/user/`, then `systemctl --user enable --now grok-auth-refresh.timer` and `loginctl enable-linger $USER`. The refresh service uses `TimeoutStartSec=60`. If a refresh is rejected, the CLI deletes `auth.json` and `grok login --device-auth` is needed again.

## Removing entities

Delete the entity or its device in Home Assistant. Home Assistant publishes an empty payload on each discovery config topic. The collector watches those topics and republishes discovery, availability and states about 2 s later (journal: `rediscovery: discovery cleared in Home Assistant, republishing`). No restart is needed.

- What a collector still publishes comes back at once, with the same entity ids and history.
- What no collector publishes any more stays deleted.
- To hide something a collector still publishes, disable it in Home Assistant, or stop the collector.

## Retained messages

Most discovery, availability and state messages are not retained. Collectors republish discovery when they connect and when Home Assistant comes online, and they repeat `online` about 2 s later so Home Assistant does not miss it.

Retained exceptions: `kmsg_reset_reason.py` (run-once config, attributes and state); `xmr_eur_price` and `xmr_per_hs_day` so `xmrig_status` can read them at startup (same interval for other retained `xmr_network` states: difficulty and block reward); `grok_usage` and `hwmon_drive_temperature` states (and grok attributes, and the drive count) because they publish at 60 s or slower. Package power is not retained. `ELECTRICITY_EUR_PER_KWH_TOPIC`, when used, is an external topic this repo does not publish.

When a drive or peripheral battery leaves while its collector runs, the collector publishes an empty retained payload on its config, which removes the entity.

## Identity

The slot is `MACHINE_ID` as written, else the hostname. The device is `linux_host_<slot>` / `windows_host_<slot>`, named `<slot>` with underscores as spaces, with manufacturer and model from the board. The Home Assistant entity id is lowercase `<platform>.<unique_id>`.

- Named host entities include the slot (`<slot>_…`). Hardware-keyed entities (GPU health, drives, peripheral batteries) have no slot and move with the hardware.
- GPUs, drives and peripheral batteries are child devices of the machine. After moving hardware, delete the old device in Home Assistant if it remains (a drive or peripheral that leaves a running collector is cleared and moves by itself).

Moving a machine: change `MACHINE_ID` and restart its collectors. The new slot's entities appear, with the history of whatever machine was there before. Delete the old slot's entities in Home Assistant.

## Configuration

`.env` in the working directory (or the environment). Empty means unset. Settings are optional whenever a default exists; a missing required setting exits with a one-line error. The example file is [.env.example](.env.example).

| variable | meaning |
|---|---|
| **Machine** | |
| `MACHINE_ID` | slot, area in Finnish + machine, `[A-Za-z0-9_]` (e.g. `Olohuone_PC1`); empty uses the hostname |
| **MQTT** | |
| `MQTT_HOST`, `MQTT_PORT` | broker (default `localhost:1883`) |
| `MQTT_USER`, `MQTT_PASSWORD` | broker credentials, optional |
| `MQTT_PREFIX` | discovery prefix (default `homeassistant`) |
| **XMRig** | |
| `XMRIG_HOST`, `XMRIG_PORT` | XMRig HTTP API (default `127.0.0.1:44444`) |
| `XMRIG_TOKEN` | XMRig HTTP bearer token, optional |
| `XMRIG_POWER_BASELINE_W` | 100%-intensity package power hint (W), used until measured; empty has no hint |
| `XMRIG_HASHRATE_PLATEAU_HS` | 100%-intensity 10 s hashrate hint (H/s), used until measured; empty has no hint |
| `XMRIG_MODE` | `read_only` (default) or `control` for the mining mode select |
| `XMRIG_MODE_FILE` | saved mining mode; empty uses `/etc/default/xmrig-mqtt` on Linux, `%PROGRAMDATA%\xmrig-mqtt\xmrig-mqtt.env` on Windows |
| `XMRIG_IDLE_THREADS` | `0` or empty (default): Auto pauses fully; `1` leaves that many threads running instead |
| **WildRig Multi** | |
| `WILDRIG_HOST`, `WILDRIG_PORT` | WildRig Multi API (default `127.0.0.1:60061`) |
| `WILDRIG_MODE` | `read_only` (default) or `control` |
| `WILDRIG_ENV_FILE` | GPU list / intensity file; empty uses `/etc/default/wildrig-multi` on Linux, `%PROGRAMDATA%\wildrig-multi\wildrig-multi.env` on Windows |
| **Electricity price** (topic or fixed; Home Assistant only when neither is set; `wildrig_status.py` uses topic or fixed only) | |
| `ELECTRICITY_EUR_PER_KWH_TOPIC` | MQTT topic with €/kWh |
| `ELECTRICITY_EUR_PER_KWH` | fixed €/kWh |
| `ELECTRICITY_HA_TOKEN` | Home Assistant long-lived token; enables polling `ELECTRICITY_HA_ENTITY` every 60 s |
| `ELECTRICITY_HA_URL` | Home Assistant base URL (default `http://127.0.0.1:8123`) |
| `ELECTRICITY_HA_ENTITY` | Home Assistant spot price entity (default `sensor.porssisahko_electricity_price`) |
| **Unit switches** | |
| `LIGHTDM_SWITCH_MODE`, `OLLAMA_SWITCH_MODE` | `read_only` (default) or `control` |
| **Bluetooth and audio** | |
| `BLUETOOTH_SWITCH_MODE` | `read_only` (default) or `control` |
| `BLUETOOTH_AUDIO_INTERVAL_SEC` | seconds between polls (default 10) |
| `BLUETOOTH_ERRORS_WINDOW_SEC` | error counting window (default 3600) |
| `BLUETOOTH_ERRORS_IGNORE` | regex of log lines not counted (default `plugin_init\|sap_server\|sap-server`) |
| **Hardware sensors** | |
| `NVIDIA_GPU_STATS` | non-empty adds GPU health stats; empty or unset is power + energy only |
| `HWMON_SENSORS_EXCLUDE` | `chip/label` list hidden by `hwmon_sensors.py`; empty or unset hides none |
| **Drive temperature** | |
| `DRIVE_TEMPERATURE_INTERVAL_SEC` | seconds between reads (default 60) |
| `DRIVE_TEMPERATURE_DEBUG` | `1` prints SG_IO diagnostics |
| **Grok usage** | |
| `GROK_USAGE_AUTH_PATH` | absolute path to the Grok CLI's `auth.json`; required by `grok_usage.py` |
| `GROK_USAGE_INTERVAL_SEC` | seconds between polls (default 240) |
| **Market pairs** | |
| `PEARL_USDT_SLIPPAGE_PCT`, `USDT_EUR_SLIPPAGE_PCT` | expected slippage (%) for that conversion step (default 0) |
| `PEARL_USDT_PRICE_COMBINE`, `USDT_EUR_PRICE_COMBINE`, `XMR_BTC_PRICE_COMBINE` | combined `Price`: `avg` (default, except `XMR_BTC_PRICE_COMBINE` defaults to `off`), `max`, `min`, or `off` |
| `PEARL_USDT_GATE`, `PEARL_USDT_NEAR_INTENTS`, `USDT_EUR_KRAKEN`, `XMR_BTC_KRAKEN`, `XMR_BTC_KUCOIN`, `XMR_BTC_BITFINEX` | per-source enable, default on (`on`/`off` or `1`/`0`) |
| **Windows** | |
| `LHM_URL` | LibreHardwareMonitor web server origin (`http://host:port`); required by `windows/cpu_package_power.py` and `windows/lhm_sensors.py` |

## Run

As root, from `/root/mqtt-sensors`. Distro packages only: `python3` and `python3-paho-mqtt`. Each collector has a matching `systemd/<script>.service` (`WorkingDirectory=/root/mqtt-sensors`, `Restart=on-failure`, `RestartSec=10`, `WantedBy=default.target`); enable the ones you want as system units:

```
systemctl enable --now /root/mqtt-sensors/systemd/xmrig_status.service
```

Upgrade a host with `cd /root/mqtt-sensors && git pull`, update `.env` from [.env.example](.env.example), then restart the enabled units, e.g. `systemctl restart xmrig_status lightdm_active`.
