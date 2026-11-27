import os, subprocess
from contextlib import contextmanager

class SystemdServiceManager:
    def is_active(self, name):
        return os.path.isdir(f"/sys/fs/cgroup/system.slice/{name}.service")

    def start(self, name):
        self._systemctl("start", name)

    def stop(self, name):
        self._systemctl("stop", name)

    def restart(self, name):
        self._systemctl("restart", name)

    def _systemctl(self, action, name):
        rc = subprocess.run(["systemctl", action, f"{name}.service"]).returncode
        label = {"start": "ON", "stop": "OFF"}.get(action, action.upper())
        print(f"{label} -> systemctl {action} {name}.service rc={rc}", flush=True)

    def recent_log(self, name, since_sec):
        return self._journal(["-u", f"{name}.service"], since_sec)

    def recent_kernel_log(self, since_sec):
        return self._journal(["-k"], since_sec)

    def _journal(self, match, since_sec):
        try:
            out = subprocess.run(
                ["journalctl", *match, "-b", "--since", f"-{since_sec}s", "-p", "warning",
                 "-o", "short-unix", "-q", "--no-pager"],
                capture_output=True, text=True, timeout=10,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        entries = []
        for line in out.splitlines():
            stamp, _, rest = line.partition(" ")
            try:
                entries.append((float(stamp), rest.partition(" ")[2]))
            except ValueError:
                continue
        return entries

    @contextmanager
    def follow_log(self, name):
        proc = subprocess.Popen(
            ["journalctl", "-u", name, "-f", "-n", "0", "-o", "cat", "--no-pager"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        try:
            yield proc.stdout
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()

def service_manager():
    return SystemdServiceManager()

class LogindSessionSource:
    USERS = "/run/systemd/users"

    def active_users(self):
        names = []
        for fn in os.listdir(self.USERS):
            if not fn.isdigit():
                continue
            user = state = None
            try:
                with open(os.path.join(self.USERS, fn)) as f:
                    for line in f:
                        if line.startswith("NAME="):
                            user = line[5:].strip()
                        elif line.startswith("STATE="):
                            state = line[6:].strip()
            except FileNotFoundError:
                continue
            if user and state in ("active", "online"):
                names.append(user)
        return names

def session_source():
    return LogindSessionSource()
