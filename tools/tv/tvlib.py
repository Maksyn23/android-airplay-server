"""Helpers for the receiver's TV: adb access, the Mac's LAN route, and Android 7 proxy rules."""

import collections
import ipaddress
import json
import os
import re
import shlex
import socket
import subprocess
import struct

HERE = os.path.dirname(os.path.abspath(__file__))

# android.net.Proxy, API 24: one exclusion that fails this makes ProxyInfo invalid, and after a
# reboot the TV runs without any proxy (24.12.2026: YouTube stopped)
_HOST = r"[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*(\.[a-zA-Z0-9]+(\-[a-zA-Z0-9]+)*)*"
_EXCL = r"[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*(\.[a-zA-Z0-9*]+(\-[a-zA-Z0-9*]+)*)*"
_PACKAGE = r"[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+"
# java.net.ProxySelector on API 24 appends these to a non-empty http.nonProxyHosts
DEFAULT_EXCLUSIONS = ("localhost", "127.*", "[::1]", "0.0.0.0", "[::0]")
# YouTube must use the proxy whatever settings.local.json lists
REQUIRED_VIA_PROXY = (
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtubei.googleapis.com", "i.ytimg.com", "yt3.ggpht.com",
    "redirector.googlevideo.com", "storage.googleapis.com",
) + tuple("r%s---sn-4g5e6nzz.googlevideo.com" % n for n in ("1", "3", "7", "r1", "r3", "r9", "r12"))
# the receiver serves its own playlists on localhost
REQUIRED_DIRECT = ("localhost", "127.0.0.1")


def _rule(item):
    """RegexpPool key of an exclusion: exact and trailing-star rules share the prefix node."""
    item = item.lower()
    if item.startswith("*"):
        return ("suffix", item[1:])
    return ("prefix", item[:-1] if item.endswith("*") else item)


def effective_exclusions(exclusions):
    """The rules the TV really loads: defaults appended, loading stops at the first duplicate."""
    loaded, keys = [], set()
    for item in (list(exclusions) + list(DEFAULT_EXCLUSIONS)) if exclusions else []:
        if _rule(item) in keys:
            break
        keys.add(_rule(item))
        loaded.append(item.lower())
    return loaded


def proxy_errors(host, port, exclusions):
    """Reasons the TV would reject this proxy setting, or route other than expected; empty if fine."""
    errors = []
    if not isinstance(host, str) or not re.fullmatch(_HOST, host):
        errors.append("proxy host %r is not a valid host name" % (host,))
    elif not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        # a name could resolve differently on the TV and here; the checks compare addresses
        errors.append("proxy host %r: use the proxy's IPv4 address" % host)
    if type(port) is not int or not 0 < port < 65536:
        errors.append("proxy port %r must be a number from 1 to 65535" % (port,))
    if not isinstance(exclusions, list) or not all(isinstance(x, str) for x in exclusions):
        return errors + ["exclusions must be a list of strings"]
    seen = {}
    for item in exclusions:
        if not re.fullmatch(_EXCL, item):
            errors.append("exclusion %r is rejected by Android 7 (letters, digits, *, single - and . only)" % item)
        elif "*" in item.strip("*") or item.count("*") > 1 or item == "*":
            # RegexpPool only knows a leading or a trailing star
            errors.append("exclusion %r: Android 7 supports one * at the start or the end only" % item)
        key = _rule(item)
        clash = [d for d in DEFAULT_EXCLUSIONS if _rule(d) == key and d != item.lower()]
        if clash:
            # Android rewrites that node when it appends its own rule, then stops
            errors.append("exclusion %r collides with Android's own %r" % (item, clash[0]))
        if key in seen:
            # RegexpPool stops loading the list there
            errors.append("exclusion %r collides with %r: Android 7 ignores the rest of the list" % (item, seen[key]))
        seen.setdefault(key, item)
    return errors


def bypasses_proxy(host, exclusions):
    """Whether a request to host goes direct, as the TV's ProxySelector decides (API 24 RegexpPool)."""
    host = host.lower()
    for item in effective_exclusions(exclusions):
        kind, text = _rule(item)
        if kind == "suffix":
            if host.endswith(text) and len(host) > len(text):
                return True
        elif item.endswith("*"):
            if host.startswith(text):
                return True
        elif host == text:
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
        ip = self.address.split(":")[0]
        route = subprocess.run(["route", "-n", "get", ip], capture_output=True, text=True).stdout
        if "interface: utun" in route:
            print("note: a VPN routes %s through a tunnel; adb may fail although the TV is fine" % ip)
        out = subprocess.run(["adb", "connect", self.address], capture_output=True, text=True, timeout=20).stdout
        return "connected" in out

    def reboot(self):
        """Reboots the TV. adb may hang or fail while the TV drops off the network: that is expected."""
        try:
            subprocess.run(["adb", "-s", self.address, "reboot"], capture_output=True, timeout=15,
                           stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            pass

    def shell(self, command, timeout=60, strict=False):
        """Output of a command on the TV; AdbError if adb fails, or with strict if anything went to stderr."""
        result = subprocess.run(["adb", "-s", self.address, "shell", command], capture_output=True, text=True,
                                timeout=timeout, stdin=subprocess.DEVNULL)
        if (result.returncode != 0 and not result.stdout) or (strict and result.stderr.strip()):
            raise AdbError(result.stderr.strip() or "adb exited with %d" % result.returncode)
        return result.stdout.replace("\r\n", "\n")

    def setting(self, name):
        """Exact stored value: only adb's line end is removed, so stray spaces stay visible."""
        out = self.shell("settings get global %s && echo __ok" % shlex.quote(name), strict=True)
        if not out.endswith("__ok\n"):
            raise AdbError("could not read %s" % name)
        value = out[:-len("__ok\n")]
        value = value[:-1] if value.endswith("\n") else value
        return None if value == "null" else value

    def put_setting(self, name, value):
        out = self.shell("settings put global %s %s && echo __ok" % (shlex.quote(name), shlex.quote(value)), strict=True)
        if "__ok" not in out:
            raise AdbError("could not write %s" % name)

    def delete_setting(self, name):
        out = self.shell("settings delete global %s && echo __ok" % shlex.quote(name), strict=True)
        if "__ok" not in out:
            raise AdbError("could not delete %s" % name)


_TCP_STATES = {"01": "ESTABLISHED", "02": "SYN_SENT", "03": "SYN_RECV", "04": "FIN_WAIT1", "05": "FIN_WAIT2",
               "06": "TIME_WAIT", "07": "CLOSE", "08": "CLOSE_WAIT", "09": "LAST_ACK", "0A": "LISTEN", "0B": "CLOSING"}


def _proc_addr(text):
    host, port = text.split(":")
    if len(host) == 8:
        ip = socket.inet_ntoa(struct.pack("<I", int(host, 16)))
    else:
        raw = bytes.fromhex(host)
        ip = socket.inet_ntop(socket.AF_INET6, b"".join(raw[i:i + 4][::-1] for i in range(0, 16, 4)))
        ip = ip.replace("::ffff:", "")
    return "%s:%d" % (ip, int(port, 16))


TcpRow = collections.namedtuple("TcpRow", "local remote state uid")


def host_of(address):
    """The address part of "address:port", IPv6 included."""
    return address.rsplit(":", 1)[0]


def is_outside(address):
    """Whether "address:port" is on the internet: not the LAN, loopback or a wildcard."""
    try:
        ip = ipaddress.ip_address(host_of(address))
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)


def tcp_table(tv):
    """TcpRow(local, remote, state, uid) for each of the TV's tcp connections, read from /proc
    (toybox netstat on the TV leaves some out); AdbError if the table could not be read."""
    out = tv.shell("cat /proc/net/tcp /proc/net/tcp6")
    if "local_address" not in out:
        raise AdbError("no tcp table from the TV")
    rows = []
    for line in out.splitlines():
        f = line.split()
        if len(f) > 7 and f[0].endswith(":") and ":" in f[1]:
            try:
                rows.append(TcpRow(_proc_addr(f[1]), _proc_addr(f[2]), _TCP_STATES.get(f[3], f[3]), int(f[7])))
            except (ValueError, OSError):
                continue
    return rows
