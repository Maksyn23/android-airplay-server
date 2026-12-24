#!/usr/bin/env python3
"""Run after every change to the receiver or the TV, before calling it done. About a minute.

Checks the proxy setting on the TV, the receiver, discovery, HTTPS through the proxy, the
direct/proxy split, and a YouTube-app style start with a local test clip (original audio).
Playback checks are skipped while a sender is connected, unless --force.
"""

import argparse
import os
import re
import socket
import struct
import subprocess
import sys
import time
import uuid

from tvlib import HERE, Tv, bypasses_proxy, lan_ip, load_settings
from tv_settings import desired, validate

HTTPS_STREAM = "https://devstreaming-cdn.apple.com/videos/streaming/examples/bipbop_4x3/bipbop_4x3_variant.m3u8"
CLIP = os.path.join(os.environ.get("TMPDIR", "/tmp"), "airplay-smoke-clip")

results = []


def report(name, ok, detail=""):
    results.append(ok)
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, " — " + detail if detail else ""))


def skip(name, why):
    print("SKIP  %s — %s" % (name, why))


def airplay_play(tv_ip, url, seconds):
    """Starts url like a sender and polls; returns the last reported position."""
    session = str(uuid.uuid4()).upper()
    s = socket.create_connection((tv_ip, 7000), 5)
    s.settimeout(25)

    def request(method, path, body=""):
        data = body.encode()
        s.sendall(("%s %s HTTP/1.1\r\nX-Apple-Session-ID: %s\r\nContent-Type: text/parameters\r\n"
                   "Content-Length: %d\r\n\r\n" % (method, path, session, len(data))).encode() + data)
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = s.recv(65536)
            if not chunk:
                return ""
            reply += chunk
        head, rest = reply.split(b"\r\n\r\n", 1)
        length = int((re.search(rb"(?i)content-length: *(\d+)", head) or [0, b"0"])[1])
        while len(rest) < length:
            rest += s.recv(65536)
        return rest.decode(errors="replace")

    position = 0.0
    try:
        request("POST", "/play", "Content-Location: %s\nStart-Position: 0\n" % url)
        end = time.time() + seconds
        while time.time() < end:
            m = re.search(r"<key>position</key>\s*<real>([^<]*)", request("GET", "/playback-info"))
            position = float(m.group(1)) if m else position
            time.sleep(1)
        request("POST", "/stop")
    finally:
        s.close()
    return position


def mdns_answers(tv_ip, name):
    me = lan_ip(tv_ip)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((me, 0))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(me))
    s.settimeout(1)
    query = struct.pack(">6H", 1, 0, 1, 0, 0, 0) + b"".join(
        bytes([len(x)]) + x for x in (b"_airplay", b"_tcp", b"local")) + b"\0" + struct.pack(">2H", 12, 0x8001)
    for _ in range(5):
        s.sendto(query, ("224.0.0.251", 5353))
        try:
            while True:
                data, (addr, _) = s.recvfrom(9000)
                if addr == tv_ip and name.encode() in data:
                    return True
        except socket.timeout:
            pass
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="run playback checks even while a sender is connected")
    args = parser.parse_args()
    settings = load_settings()
    tv_ip = settings["tv"].split(":")[0]
    proxy = settings["proxy"]
    package = settings.get("receiver_package", "io.github.jqssun.airplay")

    problems = validate(settings)
    report("proxy settings valid for Android 7", not problems, "; ".join(problems))

    tv = Tv(settings["tv"])
    if not tv.connect():
        report("TV reachable over adb", False, settings["tv"])
        return 1
    report("TV reachable over adb", True, tv.shell("dumpsys power | grep -m1 mWakefulness=").strip())

    want = desired(settings)
    diff = [k for k, v in want.items() if tv.setting(k) != v]
    report("TV proxy setting matches settings.local.json", not diff, ", ".join(diff) + (" (tv_settings.py apply --reboot)" if diff else ""))

    version = tv.shell("dumpsys package %s | grep -m1 versionName" % package).replace("versionName=", "")
    pid = tv.shell("pidof %s" % package)
    report("receiver running", bool(pid), "%s, pid %s" % (version, pid or "-"))
    report("receiver listens on 7000", tv.shell("netstat -tln | grep -c ':7000 '") not in ("", "0"))
    report("receiver visible over mDNS", mdns_answers(tv_ip, settings.get("receiver_name", "")))

    curl = ["curl", "-s", "--interface", lan_ip(tv_ip), "-o", "/dev/null", "-m", "15", "-w", "%{http_code}", "-x",
            "http://%s:%d" % (proxy["host"], proxy["port"]), "https://www.youtube.com/generate_204"]
    code = subprocess.run(curl, capture_output=True, text=True).stdout
    report("proxy reaches YouTube", code == "204", "HTTP " + code)

    wrong = [h for h in settings.get("via_proxy", []) if bypasses_proxy(h, proxy["exclusions"])]
    wrong += [h for h in settings.get("direct", []) if not bypasses_proxy(h, proxy["exclusions"])]
    report("proxy/direct split as configured", not wrong, ", ".join(wrong))

    busy = tv.shell("netstat -tn | grep -c ':7000 .*ESTAB'")
    if busy not in ("", "0") and not args.force:
        skip("playback checks", "%s sender connection(s) open; --force to run anyway" % busy)
        return 0 if all(results) else 1

    tv.shell("logcat -c")
    position = airplay_play(tv_ip, HTTPS_STREAM, 12)
    log = tv.shell("logcat -d -v brief AirPlayVideoPlayer:I AirPlayService:I '*:S'")
    started = re.search(r"AirPlayVideoPlayer.*video \d+x\d+", log)
    report("HTTPS stream through the proxy plays", bool(started) and position > 1, "position %.1f s" % position)

    if not os.path.exists(os.path.join(CLIP, "v.m3u8")):
        tool = os.path.join(CLIP + "-tool")
        subprocess.run(["swiftc", "-O", "-o", tool, os.path.join(HERE, "make_clip.swift")], check=True)
        subprocess.run([tool, CLIP], check=True, capture_output=True)
    tv.shell("logcat -c")
    out = subprocess.run([sys.executable, os.path.join(HERE, "youtube_app.py"), tv_ip, CLIP, "8", "real"],
                         capture_output=True, text=True, timeout=120).stdout
    log = tv.shell("logcat -d -v brief AirPlayNative:I '*:S'")
    m = re.search(r"picture after ([\d.]+) s", out)
    report("YouTube-app start (local clip) plays", bool(m), "picture after %s s" % (m.group(1) if m else "-"))
    report("YouTube-app start keeps the original audio",
           'KEEP ru "Russian - original"' in log and "dubbed-auto\" (default)" not in log.replace("drop", ""))

    crashes = tv.shell("logcat -b crash -d | grep -c %s" % package)
    report("no receiver crashes in the log", crashes in ("", "0"), crashes + " lines")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
