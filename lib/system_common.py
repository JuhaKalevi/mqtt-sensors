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

class WindowsServiceManager:
    def is_active(self, name):
        out, _ = self._sc("query", name)
        return any("STATE" in line and "RUNNING" in line for line in out.splitlines())

    def start(self, name):
        self._sc_action("start", name)

    def stop(self, name):
        self._sc_action("stop", name)

    def _hidden(self):
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 0
        return info

    def _sc(self, action, name):
        proc = subprocess.run(
            ["sc.exe", action, name],
            capture_output=True, text=True, stdin=subprocess.DEVNULL,
            startupinfo=self._hidden(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return (proc.stdout or "") + (proc.stderr or ""), proc.returncode

    def _sc_action(self, action, name):
        _, rc = self._sc(action, name)
        print(f"{'ON' if action == 'start' else 'OFF'} -> sc {action} {name} rc={rc}", flush=True)

def service_manager():
    if os.name == "nt":
        return WindowsServiceManager()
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
