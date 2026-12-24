"""Helpers for the receiver's TV: adb access and the Android 7 proxy rules."""

import json
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))

# android.net.Proxy (Android 7): an exclusion list that fails this check makes the whole proxy
# setting invalid, and after a reboot the TV runs without any proxy
_HOST = r"[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*(\.[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*)*"
_EXCL = r"[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*(\.[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*)*"


def proxy_errors(host, port, exclusions):
    """Reasons the TV would reject this proxy setting; empty if it is accepted."""
    errors = []
    if not re.fullmatch(_HOST, host or ""):
        errors.append("proxy host %r is not a valid host name" % host)
    if not isinstance(port, int) or not 0 < port < 65536:
        errors.append("proxy port %r is out of range" % port)
    for item in exclusions:
        if not re.fullmatch(_EXCL, item):
            errors.append("exclusion %r is rejected by Android 7 (letters, digits, *, single - and . only)" % item)
    return errors


def bypasses_proxy(host, exclusions):
    """Whether a request to host goes direct, as java.net.ProxySelector decides on the TV."""
    host = host.lower()
    for item in exclusions:
        pattern = re.escape(item.lower()).replace(r"\*", ".*")
        if re.fullmatch(pattern, host):
            return True
    return False


def lan_ip(tv_ip):
    """This machine's address in the TV's /24. Routing may prefer a VPN tunnel, which the TV can't reach."""
    prefix = tv_ip.rsplit(".", 1)[0] + "."
    for iface in ("en0", "en1", "en2", "en3", "eth0", "wlan0"):
        out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True).stdout.strip()
        if out.startswith(prefix):
            return out
    out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
    for ip in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out):
        if ip.startswith(prefix):
            return ip
    raise SystemExit("this machine has no address in %s0/24" % prefix)


def load_settings():
    path = os.path.join(HERE, "settings.local.json")
    if not os.path.exists(path):
        raise SystemExit("no %s: copy settings.example.json and fill in your network" % path)
    with open(path) as f:
        return json.load(f)


class Tv:
    def __init__(self, address):
        self.address = address

    def connect(self):
        out = subprocess.run(["adb", "connect", self.address], capture_output=True, text=True, timeout=20).stdout
        return "connected" in out

    def shell(self, command, timeout=60):
        result = subprocess.run(["adb", "-s", self.address, "shell", command], capture_output=True, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL)
        return result.stdout.replace("\r", "").strip()

    def setting(self, name):
        value = self.shell("settings get global %s" % name)
        return None if value == "null" else value
