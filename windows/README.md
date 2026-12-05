# Windows

The Linux collectors at the repo root define what is published; these scripts use Windows sources under the same identity rules (see the [root README](../README.md#identity)). Shared code is in `lib/`. Object ids, topics, availability and entity ids match Linux, so a Windows miner feeds the same MQTT names. The Home Assistant device is `windows_host_<slot>`. Stale entities are removed by deleting them in Home Assistant.

A program already on the machine may be a source. No vendored driver, no pip. Fail-fast still applies.

## Run

Double-click `windows/tray.pyw` (no console). Configuration is the repo-root `.env` (see [.env.example](../.env.example) and the [root README](../README.md#configuration)). The menu opens that `.env` and exits if the file is missing. The scripts `chdir` to the repo root.

- The menu lists every collector here; a tick enables it and keeps it running, untick stops it, quit stops what the tray started.
- ✓ on a label: running now. Icon `tray_warn.ico`: an enabled collector is down.
- Output appends to `windows/logs/<name>.log`; ticks are kept in `windows/tray_enabled.txt`.

Upgrade with `git pull`, update `.env` from `.env.example`, then quit and restart the tray.

## CPU

`cpu_package_power.py` polls LibreHardwareMonitor (`GET /data.json` on `LHM_URL`, required) once a second. Power is the `CPU Package` sensor, or `Package` on AMD; energy is integrated in RAM as kWh. LibreHardwareMonitor must be running with the remote web server enabled.

## GPU

`nvidia_gpu_power.py` runs the same `nvidia-smi --loop=1` query as Linux, including health stats when `NVIDIA_GPU_STATS` is non-empty. Needs the NVIDIA driver and `nvidia-smi` on `PATH`. There is no Windows Xid collector.

## Hardware sensors

`lhm_sensors.py` reads the same `GET /data.json` (`LHM_URL`) every 5 s and publishes every Temperature, Fan, Voltage, Clock, Load and Control sensor as `mb_<board>_lhm_<SensorId>`. Missing or non-numeric readings are skipped per sensor.

## XMRig

`xmrig_status.py` matches the Linux collector on one held HTTP connection. The mining mode and intensity need `http.restricted=false`. The mode is saved in `XMRIG_MODE_FILE` (default `%PROGRAMDATA%\xmrig-mqtt\xmrig-mqtt.env`). Baseline, plateau, hints and contention handling are shared (`lib/xmrig_common.py`); see the [root README](../README.md#xmrig).

## WildRig Multi

`wildrig_status.py` matches the Linux collector on one held HTTP connection (`WILDRIG_HOST`/`WILDRIG_PORT`). GPU list and intensity come from `WILDRIG_ENV_FILE` (default `%PROGRAMDATA%\wildrig-multi\wildrig-multi.env`), same format as `/etc/default/wildrig-multi`. WildRig counts as running when the `wildrig-multi` service is running or the API responds. `WILDRIG_MODE=control` lets the mining mode select start and stop that service and rewrites the env file, which also holds the saved mode; the service should apply `WILDRIG_ARGS` on start. Profitability is the same as Linux (MQTT or fixed electricity, no Home Assistant poll).
