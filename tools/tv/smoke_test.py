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
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from tvlib import (REQUIRED_DIRECT, REQUIRED_VIA_PROXY, AdbError, HERE, Tv, bypasses_proxy, host_of, is_outside,
                   lan_interface, lan_socket, load_settings, tcp_table)
from tv_settings import desired, tv_problems, validate

# on a host that must use the proxy (REQUIRED_VIA_PROXY), and not named master.m3u8 (that is the youtube-app path)
HTTPS_STREAM = "https://storage.googleapis.com/shaka-demo-assets/angel-one-hls/hls.m3u8"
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


def airplay_play(tv_ip, url, seconds, may_stop=lambda: True):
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
            time.sleep(1)
        # /stop stops whatever video is current, also another sender's
        if may_stop():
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


def proxy_use(before, samples, target, uid):
    """(proxied, direct) from tcp_table samples taken during playback.

    proxied: the receiver's connections to the proxy that were open or opened meanwhile; its pooled
    connections from an earlier playback count, as the player may reuse them.
    direct: new connections of the receiver straight to an internet address, which must not exist
    when the proxy works (24.12.2026: all of them went direct and timed out).
    Other apps' connections do not count either way.

    The kernel lists closed (TIME_WAIT) sockets with uid 0, so a short fetch may only ever be seen
    closed. Such a socket gets the owner it had while open; one never seen open counts as a direct
    connection of the receiver, since an idle TV opens none (24.12.2026: 0 in 40 s), but never as
    proof of proxy use.
    """
    owner = {}
    for rows in samples:
        for row in rows:
            if row.state != "TIME_WAIT":
                owner.setdefault((row.local, row.remote), row.uid)
    proxied, direct = set(), set()
    for rows in samples:
        for row in rows:
            if row.state == "LISTEN":
                continue
            who = owner.get((row.local, row.remote)) if row.state == "TIME_WAIT" else row.uid
            if row.remote == target:
                if who == uid and (row.state == "ESTABLISHED" or row.local not in before):
                    proxied.add(row.local)
            elif who in (uid, None) and row.local not in before and is_outside(row.remote):
                direct.add(row.remote)
    return proxied, direct


class ProxyWatch:
    """Samples the TV's connections from before /play until the end of playback."""

    def __init__(self, tv, proxy, uid):
        self.tv, self.uid, self.target = tv, uid, "%s:%d" % (proxy["host"], proxy["port"])
        self.before = {row.local for row in tcp_table(tv)}
        self.samples, self.stop, self.errors = [], threading.Event(), 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop.is_set():
            try:
                self.samples.append(tcp_table(self.tv))
            except Exception:
                self.errors += 1
            time.sleep(0.2)

    def finish(self):
        self.stop.set()
        self.thread.join(10)
        return proxy_use(self.before, self.samples, self.target, self.uid)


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


def foreign_senders(tv, me):
    """AirPlay connections to the receiver from anyone but this machine and the TV itself."""
    return [row.remote for row in tcp_table(tv) if row.local.endswith(":7000") and row.state == "ESTABLISHED"
            and host_of(row.remote) not in (me, "127.0.0.1")]


def surface_history(tv):
    """{receiver SurfaceView layer: present times in ns} from SurfaceFlinger's recent-frame history."""
    layers = tv.shell("dumpsys SurfaceFlinger --list")
    history = {}
    for name in (l.strip() for l in layers.splitlines() if l.startswith("SurfaceView") and "airplay" in l):
        out = tv.shell("dumpsys SurfaceFlinger --latency %s" % shlex.quote(name))
        rows = (l.split() for l in out.splitlines()[1:])
        history[name] = [int(f[1]) for f in rows if len(f) == 3 and f[1].isdigit() and 0 < int(f[1]) < 1 << 62]
    return history


def new_frames(before, now, window=2_000_000_000):
    """Frames shown in the last `window` ns of the busiest layer, counting only frames newer than
    `before` (an earlier surface_history): a surface keeps the history of an earlier playback."""
    best = 0
    for name, times in now.items():
        old = max(before.get(name, []), default=0)
        new = [t for t in times if t > old]
        if new:
            best = max(best, len([t for t in new if t > max(new) - window]))
    return best


def receiver_uid(tv, package):
    m = re.search(r"userId=(\d+)", tv.shell("dumpsys package %s | grep -m1 userId=" % package))
    if not m:
        raise AdbError("no uid for %s" % package)
    return int(m.group(1))


def describe(error):
    return "%s: %s" % (type(error).__name__, error)


def playback_blocker(tv, me):
    """Why playing now could disturb someone; None if the TV is idle."""
    if "mWakefulness=Awake" not in tv.shell("dumpsys power | grep -m1 mWakefulness="):
        return "the TV screen is off"
    try:
        busy = len([1 for row in tcp_table(tv) if row.local.endswith(":7000") and row.state == "ESTABLISHED"
                    and host_of(row.remote) != "127.0.0.1"])
    except AdbError as error:
        return "could not tell whether a sender is connected (%s)" % error
    if busy:
        return "%d AirPlay sender connection(s) open" % busy
    front = tv.shell("dumpsys activity activities | grep -m1 mResumedActivity")
    if not any(a in front for a in IDLE_ACTIVITIES):
        return "something else is on screen: " + (front.split(" u0 ")[-1].split()[0] if " u0 " in front else "unknown")
    return None


def https_checks(tv, settings, me, uid, start):
    tv_ip = settings["tv"].split(":")[0]
    watch = ProxyWatch(tv, settings["proxy"], uid)
    try:
        position = airplay_play(tv_ip, HTTPS_STREAM, 12, lambda: not foreign_senders(tv, me))
    finally:
        proxied, direct = watch.finish()
    log = tv.shell("logcat -d -v brief -T '%s' AirPlayVideoPlayer:I '*:S'" % start)
    started = re.search(r"video \d+x\d+", log)
    report("HTTPS stream on the TV plays", bool(started) and position > 1, "position %.1f s" % position)
    report("the TV uses the proxy", bool(proxied) and not direct,
           "%d receiver connection(s) to the proxy, %d straight to the internet%s, %d unread sample(s)"
           % (len(proxied), len(direct), (" (" + ", ".join(sorted(direct)[:3]) + ")") if direct else "", watch.errors))


def youtube_app_checks(tv, settings):
    tv_ip = settings["tv"].split(":")[0]
    mark = tv.shell("date +'%m-%d %H:%M:%S.000'").strip()
    before = surface_history(tv)
    frames = []

    def sample():
        time.sleep(9)
        try:
            frames.append(new_frames(before, surface_history(tv)))
        except Exception:
            frames.append(0)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    sender = subprocess.run([sys.executable, os.path.join(HERE, "youtube_app.py"), tv_ip, CLIP, "8", "real",
                             "adb=" + settings["tv"]], capture_output=True, text=True, timeout=120)
    sampler.join(30)
    log = tv.shell("logcat -d -v brief -T '%s' AirPlayNative:I '*:S'" % mark)
    m = re.search(r"picture after ([\d.]+) s", sender.stdout)
    shown = frames[0] if frames else 0
    report("YouTube-app start (local clip) shows a picture", bool(m) and sender.returncode == 0 and shown > 30,
           "started after %s s, %d new frames on screen in 2 s, sender exit %d"
           % (m.group(1) if m else "-", shown, sender.returncode))
    kept = re.findall(r"hls audio: KEEP .*", log)
    report("YouTube-app start keeps the original audio",
           bool(kept) and all("original" in k and "dubbed" not in k for k in kept), "; ".join(set(kept)))


def playback_checks(tv, settings, me, start, force):
    """The --play checks; False if skipped. A step that raises is reported as a FAIL, and the run goes on."""
    try:
        ensure_clip()  # before the idle check: building it can take a while
        uid = receiver_uid(tv, settings["receiver_package"])
        blocker = None if force else playback_blocker(tv, me)
    except Exception as error:
        report("playback checks can start", False, describe(error))
        return True
    if blocker:
        print("SKIP  playback checks - %s (--force to run anyway)" % blocker)
        return False
    try:
        https_checks(tv, settings, me, uid, start)
    except Exception as error:
        report("HTTPS stream checks ran to the end", False, describe(error))
    try:
        blocker = None if force else playback_blocker(tv, me)
        if blocker:
            print("SKIP  YouTube-app start - " + blocker)
            return False
        youtube_app_checks(tv, settings)
    except Exception as error:
        report("YouTube-app checks ran to the end", False, describe(error))
    return True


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
    iface, me = lan_interface(tv_ip)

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
    wrong += [h for h in list(REQUIRED_DIRECT) + settings.get("direct", []) if not bypasses_proxy(h, proxy["exclusions"])]
    report("proxy/direct split as configured", not wrong, ", ".join(wrong))

    complete = playback_checks(tv, settings, me, start, args.force) if args.play else False
    if not args.play:
        print("SKIP  playback checks - run with --play when the TV is free")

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
