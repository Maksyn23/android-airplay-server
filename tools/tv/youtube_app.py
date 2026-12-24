"""Emulates the iPhone YouTube app: playlists go through the reverse connection.
youtube_app.py <tv ip> <clip dir> <seconds> [fail] [real]   real: 18 playlists, 0.43 s each, like the iPhone;
fail: the reverse connection is missing at first, then /play is retried"""
import functools, http.server, plistlib, re, socket, sys, threading, time, uuid
TV = (sys.argv[1], 7000); clip, secs = sys.argv[2], int(sys.argv[3]); fail = 'fail' in sys.argv
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__))); from tvlib import lan_ip, lan_socket; ip = lan_ip(TV[0]); DEADLINE = time.time() + secs + 90
class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer((ip, 8899), functools.partial(H, directory=clip)); threading.Thread(target=srv.serve_forever, daemon=True).start()
sid = str(uuid.uuid4()).upper(); vid = str(uuid.uuid4()).upper()
EN = 'YT-EXT-XTAGS="ChQKBWFjb250EgtkdWJiZWQtYXV0bwoNCgRsYW5nEgVlbi1VUw",YT-EXT-AUDIO-CONTENT-ID="en-US.10"'
RU = 'YT-EXT-XTAGS="ChEKBWFjb250EghvcmlnaW5hbAoKCgRsYW5nEgJydQ",YT-EXT-AUDIO-CONTENT-ID="ru.4"'
V = '#EXT-X-STREAM-INF:BANDWIDTH=%d,CODECS="avc1.64002A,mp4a.40.2",RESOLUTION=1920x1080,FRAME-RATE=60,%s\nmlhls://localhost/%s/index.m3u8\n'
MASTER = '#EXTM3U\n' + V % (8000054, EN, 'dub') + V % (8000000, RU, 'orig')
if 'real' in sys.argv:
    A = '#EXT-X-MEDIA:URI="mlhls://localhost/%s/%s/index.m3u8",TYPE=AUDIO,GROUP-ID="%s",DEFAULT=%s,AUTOSELECT=YES,NAME="%s",LANGUAGE="%s",%s\n'
    R = '#EXT-X-STREAM-INF:BANDWIDTH=%d000,CODECS="%s,mp4a.40.2",RESOLUTION=%s,FRAME-RATE=60,AUDIO="%s"\nmlhls://localhost/v/%d/index.m3u8\n'
    MASTER = '#EXTM3U\n' + ''.join(A % ('en', g, g, 'YES', 'American English - dubbed-auto', 'en-US', EN) + A % ('ru', g, g, 'NO', 'Russian - original', 'ru', RU) for g in ('233', '234'))
    MASTER += ''.join(R % (b, c, q, g, i) for i, (b, c, q, g) in enumerate([
        (1511, 'vp09.00.31.08', '1280x720', '234'), (284, 'avc1.4D4015', '426x240', '233'), (368, 'avc1.4D4015', '426x240', '234'), (553, 'avc1.4D401E', '640x360', '234'),
        (791, 'avc1.4D401E', '854x480', '234'), (1212, 'avc1.4D401F', '1280x720', '234'), (163, 'avc1.4D400C', '256x144', '233'), (6593, 'avc1.640028', '1920x1080', '234'),
        (85, 'vp09.00.10.08', '256x144', '233'), (136, 'vp09.00.11.08', '256x144', '233'), (230, 'vp09.00.20.08', '426x240', '233'), (314, 'vp09.00.20.08', '426x240', '234'),
        (518, 'vp09.00.21.08', '640x360', '234'), (767, 'vp09.00.30.08', '854x480', '234'), (2490, 'vp09.00.40.08', '1920x1080', '234'), (8420, 'vp09.00.50.08', '2560x1440', '234')]))
MEDIA = re.sub(r'(?m)^(s\d+\.m4s)', rf'http://{ip}:8899/\1', open(clip + '/v.m3u8').read()).replace('URI="init', f'URI="http://{ip}:8899/init')
def reverse():
    s = lan_socket(TV[0], TV[1]); s.settimeout(4)
    s.sendall(f'POST /reverse HTTP/1.1\r\nUpgrade: PTTH/1.0\r\nConnection: Upgrade\r\nX-Apple-Purpose: event\r\nX-Apple-Session-ID: {sid}\r\nContent-Length: 0\r\n\r\n'.encode()); s.recv(300); return s
c = lan_socket(TV[0], TV[1]); c.settimeout(20)
def req(m, p, o=None):
    b = plistlib.dumps(o, fmt=plistlib.FMT_BINARY) if o else b''
    c.sendall(f'{m} {p} HTTP/1.1\r\nX-Apple-Session-ID: {sid}\r\nContent-Type: application/x-apple-binary-plist\r\nContent-Length: {len(b)}\r\n\r\n'.encode() + b)
    d = b''
    while b'\r\n\r\n' not in d:
        k = c.recv(65536)
        if not k or time.time() > DEADLINE: raise ConnectionError('receiver closed or deadline')
        d += k
    h, r = d.split(b'\r\n\r\n', 1); n = int((re.search(rb'(?i)content-length: *(\d+)', h) or [0, 0])[1])
    while len(r) < n:
        k = c.recv(65536)
        if not k: raise ConnectionError('receiver closed')
        r += k
    return h.split(b'\r\n')[0].decode(), r.decode(errors='replace')
play = lambda: req('POST', '/play', {'uuid': vid, 'Content-Location': 'mlhls://localhost/master.m3u8', 'Start-Position-Seconds': 0.0, 'clientProcName': 'YouTube'})[0]
if fail: print('play without reverse connection:', play())
ev = reverse(); t0 = time.time(); print('play:', play()); buf = b''; asked = 0
try:
    while True:
        while b'</plist>' not in buf:
            k = ev.recv(65536)
            if not k or time.time() > DEADLINE: raise ConnectionError('reverse connection closed or deadline')
            buf += k
        x, buf = buf.split(b'</plist>', 1); r = plistlib.loads(x[x.index(b'<?xml'):] + b'</plist>')['request']; u = r['FCUP_Response_URL']
        ev.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n'); asked += 1; 'real' in sys.argv or print('TV asks', u); 'real' in sys.argv and time.sleep(0.43)
        req('POST', '/action', {'type': 'unhandledURLResponse', 'params': {'FCUP_Response_StatusCode': 200, 'FCUP_Response_RequestID': r['FCUP_Response_RequestID'], 'FCUP_Response_URL': u, 'FCUP_Response_Data': (MASTER if 'master' in u else MEDIA).encode()}})
except socket.timeout: pass
ev.settimeout(None)
t = time.time()
started = None
while time.time() - t < secs:
    p = req('GET', '/playback-info')[1]; m = re.search(r'<key>position</key>\s*<real>([^<]*)', p); pos = float(m[1]) if m else 0
    if started is None and pos > 0.05: started = time.time() - t0 - pos
    time.sleep(0.25)
print('playlists asked:', asked, '| picture after %.1f s' % started if started else '| no picture')
print('position', (re.search(r'<key>position</key>\s*<real>([^<]*)', p) or [0, '-'])[1])
# /stop stops whatever video is current: not if another sender took over meanwhile
adb = [x[4:] for x in sys.argv if x.startswith('adb=')]
others = 0
if adb:
    from tvlib import Tv, tcp_table
    try:
        others = len([row for row in tcp_table(Tv(adb[0])) if row.local.endswith(':7000') and row.state == 'ESTABLISHED'
                      and row.remote.rsplit(':', 1)[0] not in (ip, '127.0.0.1')])
    except Exception:
        others = 1  # cannot tell: do not risk stopping someone else's video
if not others: req('POST', '/stop')
