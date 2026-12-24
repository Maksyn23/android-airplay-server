"""Helpers for the receiver's TV: adb access, the Mac's LAN route, and Android 7 proxy rules."""

import json
import os
import re
import shlex
import socket
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))

# android.net.Proxy, API 24: one exclusion that fails this makes ProxyInfo invalid, and after a
# reboot the TV runs without any proxy (24.12.2026: YouTube stopped)
_HOST = r"[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*(\.[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*)*"
_EXCL = r"[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*(\.[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*)*"
_PACKAGE = r"[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+"
# java.net.ProxySelector on API 24 always adds these to http.nonProxyHosts
DEFAULT_EXCLUSIONS = ("localhost", "127.*")


def proxy_errors(host, port, exclusions):
    """Reasons the TV would reject this proxy setting, or route other than expected; empty if fine."""
    errors = []
    if not isinstance(host, str) or not re.fullmatch(_HOST, host):
        errors.append("proxy host %r is not a valid host name" % (host,))
    if type(port) is not int or not 0 < port < 65536:
        errors.append("proxy port %r must be a number from 1 to 65535" % (port,))
    if not isinstance(exclusions, list) or not all(isinstance(x, str) for x in exclusions):
        return errors + ["exclusions must be a list of strings"]
    seen = set()
    for item in exclusions:
        if not re.fullmatch(_EXCL, item):
            errors.append("exclusion %r is rejected by Android 7 (letters, digits, *, single - and . only)" % item)
        elif "*" in item.strip("*") or item.count("*") > 1 or item == "*":
            # RegexpPool only knows a leading or a trailing star
            errors.append("exclusion %r: Android 7 supports one * at the start or the end only" % item)
        if item.lower() in seen:
            # RegexpPool stops loading the list at a duplicate
            errors.append("exclusion %r appears twice: Android 7 ignores the rest of the list" % item)
        seen.add(item.lower())
    return errors


def bypasses_proxy(host, exclusions):
    """Whether a request to host goes direct, as the TV's ProxySelector decides (API 24 RegexpPool)."""
    host = host.lower()
    for item in list(DEFAULT_EXCLUSIONS) + [x.lower() for x in exclusions]:
        if item.startswith("*"):
            if host.endswith(item[1:]):
                return True
        elif item.endswith("*"):
            if host.startswith(item[:-1]):
                return True
        elif host == item:
            return True
    return False


def load_settings():
    # TV_SETTINGS: another file, e.g. to see the checks fail against a wrong proxy
    path = os.environ.get("TV_SETTINGS") or os.path.join(HERE, "settings.local.json")
    if not os.path.exists(path):
        raise SystemExit("no %s: copy settings.example.json and fill in your network" % path)
    with open(path) as f:
        settings = json.load(f)
    for key in ("via_proxy", "direct"):
        value = settings.get(key, [])
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise SystemExit("%s must be a list of host names" % key)
    package = settings.get("receiver_package", "io.github.jqssun.airplay")
    if not re.fullmatch(_PACKAGE, package):
        raise SystemExit("receiver_package %r is not a package name" % package)
    settings["receiver_package"] = package
    return settings


def lan_interface(tv_ip):
    """(name, address) of this machine's interface in the TV's /24.

    A VPN may route the LAN through a tunnel that the TV can't answer, so connections to the TV
    are bound to this interface.
    """
    prefix = tv_ip.rsplit(".", 1)[0] + "."
    out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
    name = None
    for line in out.splitlines():
        m = re.match(r"^(\S+): flags", line)
        if m:
            name = m.group(1)
        m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", line)
        if m and name and m.group(1).startswith(prefix) and not name.startswith(("utun", "lo")):
            return name, m.group(1)
    raise SystemExit("this machine has no interface in %s0/24" % prefix)


def lan_ip(tv_ip):
    return lan_interface(tv_ip)[1]


def lan_socket(tv_ip, port, timeout=5):
    """TCP connection to the TV that leaves through the LAN interface, not a VPN tunnel."""
    name, _ = lan_interface(tv_ip)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "if_nametoindex"):
        try:
            s.setsockopt(socket.IPPROTO_IP, 25, socket.if_nametoindex(name))  # IP_BOUND_IF, macOS
        except OSError:
            pass
    s.settimeout(timeout)
    s.connect((tv_ip, port))
    return s


class AdbError(RuntimeError):
    pass


class Tv:
    def __init__(self, address):
        self.address = address

    def connect(self):
        out = subprocess.run(["adb", "connect", self.address], capture_output=True, text=True, timeout=20).stdout
        return "connected" in out

    def shell(self, command, timeout=60):
        """Output of a command on the TV; AdbError if adb itself fails."""
        result = subprocess.run(["adb", "-s", self.address, "shell", command], capture_output=True, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL)
        if result.returncode != 0 and not result.stdout:
            raise AdbError(result.stderr.strip() or "adb exited with %d" % result.returncode)
        return result.stdout.replace("\r\n", "\n")

    def setting(self, name):
        """Exact stored value: only adb's line end is removed, so stray spaces stay visible."""
        out = self.shell("settings get global %s && echo __ok" % shlex.quote(name))
        if not out.endswith("__ok\n"):
            raise AdbError("could not read %s" % name)
        value = out[:-len("__ok\n")]
        value = value[:-1] if value.endswith("\n") else value
        return None if value == "null" else value

    def put_setting(self, name, value):
        out = self.shell("settings put global %s %s && echo __ok" % (shlex.quote(name), shlex.quote(value)))
        if "__ok" not in out:
            raise AdbError("could not write %s" % name)

    def delete_setting(self, name):
        out = self.shell("settings delete global %s && echo __ok" % shlex.quote(name))
        if "__ok" not in out:
            raise AdbError("could not delete %s" % name)
