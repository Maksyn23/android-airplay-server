#!/usr/bin/env python3
"""Run after every change to the receiver or the TV, before calling it done.

  smoke_test.py          settings, receiver, discovery, proxy, routing (no playback, nothing on screen)
  smoke_test.py --play   also playback: an HTTPS stream through the TV's proxy and a YouTube-app style
                         start with a local test clip; takes over the TV screen for about a minute

Playback runs only on an awake TV with no AirPlay sender and the launcher or the receiver in front,
unless --force. Exit status: 0 all passed, 1 something failed, 2 passed but playback was skipped.
"""

import argparse
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import uuid

from tvlib import REQUIRED_VIA_PROXY, AdbError, HERE, Tv, bypasses_proxy, lan_interface, lan_socket, load_settings
from tv_settings import desired, tv_problems, validate

HTTPS_STREAM = "https://devstreaming-cdn.apple.com/videos/streaming/examples/bipbop_4x3/bipbop_4x3_variant.m3u8"
CLIP = os.path.join(os.path.expanduser("~"), "Library", "Caches", "airplay-smoke-clip")
IDLE_ACTIVITIES = ("me.efesser.flauncher", "com.google.android.leanbacklauncher", "io.github.jqssun.airplay")

results = []


def report(name, ok, detail=""):
    results.append(ok)
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, " - " + detail if detail else ""))


def recv_reply(s):
    reply = b""
    while b"\r\n\r\n" not in reply:
        chunk = s.recv(65536)
        if not chunk:
            raise ConnectionError("the receiver closed the connection")
        reply += chunk
    head, rest = reply.split(b"\r\n\r\n", 1)
    length = int((re.search(rb"(?i)content-length: *(\d+)", head) or [0, b"0"])[1])
    while len(rest) < length:
        chunk = s.recv(65536)
        if not chunk:
            raise ConnectionError("the receiver closed the connection")
        rest += chunk
    return rest.decode(errors="replace")


def airplay_play(tv_ip, url, seconds, during=None):
    """Starts url like a sender, polls for seconds; returns the last reported position."""
    session = str(uuid.uuid4()).upper()
    s = lan_socket(tv_ip, 7000, timeout=25)

    def request(method, path, body=""):
        data = body.encode()
        s.sendall(("%s %s HTTP/1.1\r\nX-Apple-Session-ID: %s\r\nContent-Type: text/parameters\r\n"
                   "Content-Length: %d\r\n\r\n" % (method, path, session, len(data))).encode() + data)
        return recv_reply(s)

    position = 0.0
    try:
        request("POST", "/play", "Content-Location: %s\nStart-Position: 0\n" % url)
        end = time.time() + seconds
        while time.time() < end:
            m = re.search(r"<key>position</key>\s*<real>([^<]*)", request("GET", "/playback-info"))
            position = float(m.group(1)) if m else position
            if during:
                during()
            time.sleep(1)
        request("POST", "/stop")
    finally:
        s.close()
    return position


def mdns_answers(tv_ip, name):
    _, me = lan_interface(tv_ip)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((me, 0))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(me))
    s.settimeout(1)
    query = struct.pack(">6H", 1, 0, 1, 0, 0, 0) + b"".join(
        bytes([len(x)]) + x for x in (b"_airplay", b"_tcp", b"local")) + b"\0" + struct.pack(">2H", 12, 0x8001)
    # the service type after the instance label is usually a compression pointer
    wanted = bytes([len(name.encode())]) + name.encode()
    for _ in range(5):
        s.sendto(query, ("224.0.0.251", 5353))
        try:
            while True:
                data, (addr, _) = s.recvfrom(9000)
                if addr == tv_ip and wanted in data:
                    return True
        except socket.timeout:
            pass
    return False


def proxy_ports(tv, proxy):
    """Local ports of the TV's connections to the proxy, as netstat lists them."""
    out = tv.shell("netstat -tn")
    target = "%s:%d" % (socket.gethostbyname(proxy["host"]), proxy["port"])
    ports = set()
    for line in out.splitlines():
        f = line.split()
        if len(f) > 5 and f[4].replace("::ffff:", "") == target and f[5] == "ESTABLISHED":
            ports.add(f[3])
    return ports


def ensure_clip():
    if os.path.exists(os.path.join(CLIP, "v.m3u8")):
        return
    work = tempfile.mkdtemp(prefix="airplay-clip-")
    tool = os.path.join(work, "make_clip")
    subprocess.run(["swiftc", "-O", "-o", tool, os.path.join(HERE, "make_clip.swift")], check=True, capture_output=True)
    out = os.path.join(work, "clip")
    subprocess.run([tool, out], check=True, capture_output=True, timeout=600)
    segments = [f for f in os.listdir(out) if f.endswith(".m4s")]
    with open(os.path.join(out, "v.m3u8")) as f:
        listed = f.read().count(".m4s")
    if not segments or listed != len(segments) or not os.path.exists(os.path.join(out, "init.mp4")):
        raise RuntimeError("test clip incomplete")
    os.makedirs(os.path.dirname(CLIP), exist_ok=True)
    shutil.rmtree(CLIP, ignore_errors=True)
    os.rename(out, CLIP)


def playback_blocker(tv):
    """Why playing now could disturb someone; None if the TV is idle."""
    if "mWakefulness=Awake" not in tv.shell("dumpsys power | grep -m1 mWakefulness="):
        return "the TV screen is off"
    busy = tv.shell("netstat -tn | grep -c ':7000 .*ESTAB'").strip()
    if busy != "0":
        return "%s AirPlay sender connection(s) open" % (busy or "unknown")
    front = tv.shell("dumpsys activity activities | grep -m1 mResumedActivity")
    if not any(a in front for a in IDLE_ACTIVITIES):
        return "something else is on screen: " + (front.split(" u0 ")[-1].split()[0] if " u0 " in front else "unknown")
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--play", action="store_true", help="also run the playback checks")
    parser.add_argument("--force", action="store_true", help="play even if the TV seems in use")
    args = parser.parse_args()
    settings = load_settings()
    tv_ip = settings["tv"].split(":")[0]
    proxy = settings["proxy"]
    package = settings["receiver_package"]
    name = settings.get("receiver_name", "")
    iface, _ = lan_interface(tv_ip)

    problems = validate(settings)
    report("proxy settings valid for Android 7", not problems, "; ".join(problems))

    tv = Tv(settings["tv"])
    if not tv.connect():
        report("TV reachable over adb", False, settings["tv"])
        return 1
    report("TV reachable over adb", True)
    start = tv.shell("date +'%m-%d %H:%M:%S.000'").strip()

    try:
        diff, conflicts = tv_problems(tv, desired(settings))
        report("TV proxy setting matches settings.local.json", not diff and not conflicts,
               ", ".join(diff + conflicts))
    except AdbError as error:
        report("TV proxy setting matches settings.local.json", False, str(error))

    version = tv.shell("dumpsys package %s | grep -m1 versionName" % package).strip().replace("versionName=", "")
    pid = tv.shell("pidof %s" % package).strip()
    report("receiver running", bool(pid), "%s, pid %s" % (version, pid or "-"))
    report("receiver listens on 7000", tv.shell("netstat -tln | grep -c ':7000 '").strip() not in ("", "0"))
    report("receiver visible over mDNS as %r" % name, bool(name) and mdns_answers(tv_ip, name),
           "" if name else "set receiver_name")

    curl = subprocess.run(["curl", "-s", "--noproxy", "", "--interface", iface, "-o", "/dev/null", "-m", "15",
                           "-w", "%{http_code}", "-x", "http://%s:%d" % (proxy["host"], proxy["port"]),
                           "https://www.youtube.com/generate_204"], capture_output=True, text=True)
    report("proxy reaches YouTube (from this Mac)", curl.returncode == 0 and curl.stdout == "204",
           "HTTP %s, curl exit %d" % (curl.stdout, curl.returncode))

    wrong = [h for h in list(REQUIRED_VIA_PROXY) + settings.get("via_proxy", []) if bypasses_proxy(h, proxy["exclusions"])]
    wrong += [h for h in settings.get("direct", []) if not bypasses_proxy(h, proxy["exclusions"])]
    report("proxy/direct split as configured", not wrong, ", ".join(wrong))

    complete = True
    if not args.play:
        print("SKIP  playback checks - run with --play when the TV is free")
        complete = False
    else:
        ensure_clip()  # before the idle check: building it can take a while
        blocker = None if args.force else playback_blocker(tv)
        if blocker:
            print("SKIP  playback checks - " + blocker + " (--force to run anyway)")
            complete = False
        else:
            # the player may reuse open connections, so count all of them: with the proxy dropped
            # (24.12.2026) the TV has none at all
            seen = set()
            position = airplay_play(tv_ip, HTTPS_STREAM, 12, lambda: seen.update(proxy_ports(tv, proxy)))
            log = tv.shell("logcat -d -v brief -T '%s' AirPlayVideoPlayer:I '*:S'" % start)
            started = re.search(r"video \d+x\d+", log)
            report("HTTPS stream on the TV plays", bool(started) and position > 1, "position %.1f s" % position)
            report("the TV uses the proxy", bool(seen), "%d connection(s) to the proxy during playback" % len(seen))

            blocker = None if args.force else playback_blocker(tv)
            if blocker:
                print("SKIP  YouTube-app start - " + blocker)
                complete = False
                mark = None
            else:
                mark = tv.shell("date +'%m-%d %H:%M:%S.000'").strip()
            if mark:
                sender = subprocess.run([sys.executable, os.path.join(HERE, "youtube_app.py"), tv_ip, CLIP, "8", "real"],
                                        capture_output=True, text=True, timeout=120)
                log = tv.shell("logcat -d -v brief -T '%s' AirPlayNative:I '*:S'" % mark)
                m = re.search(r"picture after ([\d.]+) s", sender.stdout)
                report("YouTube-app start (local clip) plays", bool(m) and sender.returncode == 0,
                       "picture after %s s, sender exit %d" % (m.group(1) if m else "-", sender.returncode))
                kept = re.findall(r"hls audio: KEEP .*", log)
                report("YouTube-app start keeps the original audio",
                       bool(kept) and all("original" in k and "dubbed" not in k for k in kept), "; ".join(set(kept)))

    try:
        crashes = tv.shell("logcat -b crash -d -v brief -T '%s'" % start)
        report("no receiver crash during the test", package not in crashes)
    except AdbError as error:
        report("no receiver crash during the test", False, "could not read the crash log: %s" % error)

    if not all(results):
        return 1
    return 0 if complete else 2


if __name__ == "__main__":
    sys.exit(main())
