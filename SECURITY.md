# SECURITY.md

This repo runs as root. Supply-chain risk is the threat model. More notes belong here as they come up.

## Distro packages only

There is no `requirements.txt`, no `Pipfile`, no `pyproject.toml` dependencies, no `package-lock.json`, and there will not be. We do not pip-install. We do not vendor wheels. We do not fetch libraries from PyPI, GitHub releases, or any other third-party index.

Python and `paho-mqtt` come from the distribution's standard package list (`python3`, `python3-paho-mqtt` on Debian/Ubuntu). Third-party sources cannot be considered, even if they look convenient. If a distro does not ship it, we do not use it — we write the few lines ourselves or we drop the idea.

Stdlib, a sysfs fd, a local log, and binaries already on the machine (`nvidia-smi`, `journalctl`, the Chia farmer) beat a package. `paho-mqtt` is the existing exception and it still arrives via the distro.

If a sensor's logic depends on something that could be a supply-chain risk, and a small custom solution would be safer, consider that rework. Not necessarily immediately. That is the spirit.

## Root

Everything here is meant to run as root from `/root/mqtt-sensors`. If you would not want a sensor doing its job as root, it does not belong in this project. Do not add `User=` as a substitute for shrinking the dependency surface.

The desktop user is uid 1000 (`lib/user_common.py`). Chia files live under its home via `desktop_home()`, a path lookup; never `Path.home()`, which as root is `/root`. `pactl` runs as that user through `run_as_desktop_user()` (its uid, gid and no extra groups) to reach its sound server; the collector itself stays root.

## What this file is for

Add concrete risks, rejected approaches, and rework notes here as they appear. Keep AGENT.md and README.md short; put the security reasoning in this file.
