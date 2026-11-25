import os, pwd, subprocess
from pathlib import Path

DESKTOP_UID = 1000

def desktop_home():
    return Path(pwd.getpwuid(DESKTOP_UID).pw_dir)

def run_as_desktop_user(args, timeout=5):
    user = pwd.getpwuid(DESKTOP_UID)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": user.pw_dir,
        "LANG": "C",
        "XDG_RUNTIME_DIR": f"/run/user/{DESKTOP_UID}",
    }
    return subprocess.run(args, user=DESKTOP_UID, group=user.pw_gid, extra_groups=[], env=env,
                          capture_output=True, text=True, timeout=timeout)
