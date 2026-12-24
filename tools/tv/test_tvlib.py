import contextlib
import io
import unittest

from tvlib import bypasses_proxy, proxy_errors

EXCLUSIONS = ["localhost", "127.0.0.1", "10.*", "*.local", "*.plex.direct", "plex.direct", "kinopoisk.ru", "*.ru", "*.su"]


class ProxyRules(unittest.TestCase):
    def test_list_is_accepted(self):
        self.assertEqual(proxy_errors("192.168.1.10", 1081, EXCLUSIONS), [])

    def test_punycode_breaks_the_whole_setting(self):
        # 24.12.2026: the TV dropped its proxy and YouTube stopped
        self.assertTrue(proxy_errors("192.168.1.10", 1081, EXCLUSIONS + ["*.xn--p1ai"]))

    def test_other_rejected_items(self):
        for item in ["", "a..b", "-a", "a b", "*.рф", "a_b", "*", "cdn*.example.com", "*a*", "a*b"]:
            self.assertTrue(proxy_errors("10.0.0.1", 1, [item]), item)

    def test_duplicates_stop_the_list(self):
        self.assertTrue(proxy_errors("10.0.0.1", 1, ["a", "A", "*.ru"]))

    def test_bad_host_port_and_shape(self):
        self.assertTrue(proxy_errors("bad host", 1081, []))
        for port in (0, 70000, True, "1081", 1081.0):
            self.assertTrue(proxy_errors("10.0.0.1", port, []), port)
        self.assertTrue(proxy_errors("10.0.0.1", 1, "localhost"))

    def test_split(self):
        for host in ["www.youtube.com", "rr3---sn-4g5e6nzz.googlevideo.com", "devstreaming-cdn.apple.com"]:
            self.assertFalse(bypasses_proxy(host, EXCLUSIONS), host)
        for host in ["rutube.ru", "media4.krasview.ru", "localhost", "10.0.0.7", "1-2.abc.plex.direct", "x.su"]:
            self.assertTrue(bypasses_proxy(host, EXCLUSIONS), host)

    def test_android_defaults(self):
        self.assertFalse(bypasses_proxy("localhost", []))  # an empty list adds no defaults
        self.assertTrue(bypasses_proxy("127.0.0.5", ["*.ru"]))
        self.assertFalse(bypasses_proxy("127.0.0.5", ["localhost"]))  # duplicate default stops the rest

    def test_youtube_cdn_patterns_are_caught(self):
        from tvlib import REQUIRED_VIA_PROXY
        self.assertTrue(any(bypasses_proxy(h, ["rr3*"]) for h in REQUIRED_VIA_PROXY))
        self.assertTrue(any(bypasses_proxy(h, ["*.googlevideo.com"]) for h in REQUIRED_VIA_PROXY))

    def test_collision_with_android_defaults(self):
        self.assertTrue(proxy_errors("10.0.0.1", 1, ["localhost*"]))
        self.assertEqual(proxy_errors("10.0.0.1", 1, ["localhost"]), [])

    def test_proxy_host_must_be_an_address(self):
        self.assertTrue(proxy_errors("proxy.lan", 1081, []))

    def test_shared_prefix_node(self):
        self.assertTrue(proxy_errors("10.0.0.1", 1, ["foo", "foo*", "*.local"]))

    def test_suffix_needs_a_character_before(self):
        self.assertFalse(bypasses_proxy("youtube.com", ["*youtube.com"]))
        self.assertTrue(bypasses_proxy("m.youtube.com", ["*youtube.com"]))

    def test_star_is_prefix_or_suffix_only(self):
        self.assertFalse(bypasses_proxy("example.com", ["example.co"]))
        self.assertFalse(bypasses_proxy("aru", ["*.ru"]))
        self.assertTrue(bypasses_proxy("10.20.30.40", ["10.*"]))



from tvlib import TcpRow
import smoke_test

PROXY = "10.0.0.2:1081"
RECEIVER = 10170


class ProxyEvidence(unittest.TestCase):
    def test_new_proxy_connection(self):
        rows = [TcpRow("10.0.0.7:40000", PROXY, "ESTABLISHED", RECEIVER)]
        self.assertEqual(smoke_test.proxy_use(set(), [rows], PROXY, RECEIVER), ({"10.0.0.7:40000"}, set()))

    def test_other_apps_do_not_count(self):
        rows = [TcpRow("10.0.0.7:40000", PROXY, "ESTABLISHED", 10063)]
        self.assertEqual(smoke_test.proxy_use(set(), [rows], PROXY, RECEIVER), (set(), set()))

    def test_direct_connections_fail_even_with_a_pooled_proxy_connection(self):
        before = {"10.0.0.7:40000"}
        rows = [TcpRow("10.0.0.7:40000", PROXY, "ESTABLISHED", RECEIVER),
                TcpRow("10.0.0.7:40001", "142.251.150.14:443", "SYN_SENT", RECEIVER)]
        proxied, direct = smoke_test.proxy_use(before, [rows], PROXY, RECEIVER)
        self.assertTrue(proxied)
        self.assertEqual(direct, {"142.251.150.14:443"})

    def test_lan_and_old_connections_are_not_direct(self):
        before = {"10.0.0.7:39000"}
        rows = [TcpRow("10.0.0.7:7000", "10.0.0.5:5555", "ESTABLISHED", RECEIVER),
                TcpRow("127.0.0.1:44000", "127.0.0.1:80", "TIME_WAIT", RECEIVER),
                TcpRow("10.0.0.7:39000", "142.251.150.14:443", "CLOSE_WAIT", RECEIVER)]
        self.assertEqual(smoke_test.proxy_use(before, [rows], PROXY, RECEIVER), (set(), set()))

    def test_short_direct_fetch_seen_only_closed(self):
        # TIME_WAIT rows carry uid 0 whoever owned the socket
        rows = [TcpRow("10.0.0.7:40000", PROXY, "ESTABLISHED", RECEIVER),
                TcpRow("10.0.0.7:40002", "142.251.150.14:443", "TIME_WAIT", 0)]
        proxied, direct = smoke_test.proxy_use({"10.0.0.7:40000"}, [rows], PROXY, RECEIVER)
        self.assertEqual(direct, {"142.251.150.14:443"})

    def test_closed_socket_keeps_the_owner_seen_while_open(self):
        open_ = [TcpRow("10.0.0.7:40003", "142.251.150.14:443", "ESTABLISHED", 10063)]
        closed = [TcpRow("10.0.0.7:40003", "142.251.150.14:443", "TIME_WAIT", 0)]
        self.assertEqual(smoke_test.proxy_use(set(), [open_, closed], PROXY, RECEIVER), (set(), set()))

    def test_unattributed_closed_proxy_socket_is_no_proof(self):
        rows = [TcpRow("10.0.0.7:40004", PROXY, "TIME_WAIT", 0)]
        self.assertEqual(smoke_test.proxy_use(set(), [rows], PROXY, RECEIVER), (set(), set()))

    def test_receiver_proxy_socket_closed_later_counts(self):
        open_ = [TcpRow("10.0.0.7:40005", PROXY, "ESTABLISHED", RECEIVER)]
        closed = [TcpRow("10.0.0.7:40005", PROXY, "TIME_WAIT", 0)]
        self.assertEqual(smoke_test.proxy_use(set(), [open_, closed], PROXY, RECEIVER), ({"10.0.0.7:40005"}, set()))


class FrameEvidence(unittest.TestCase):
    def test_old_history_is_not_a_picture(self):
        old = {"SurfaceView - airplay": list(range(1_000, 2_000_000_000, 16_000_000))}
        self.assertEqual(smoke_test.new_frames(old, old), 0)

    def test_new_frames_count(self):
        old = {"SurfaceView - airplay": [5, 6]}
        now = {"SurfaceView - airplay": [5, 6] + list(range(10_000_000_000, 11_000_000_000, 16_000_000))}
        self.assertEqual(smoke_test.new_frames(old, now), 63)

    def test_new_layer(self):
        self.assertEqual(smoke_test.new_frames({}, {"SurfaceView - airplay": [1, 2, 3]}), 3)


class RunGoesOn(unittest.TestCase):
    def test_a_failing_step_is_a_fail_not_the_end(self):
        saved = {k: getattr(smoke_test, k) for k in ("ensure_clip", "receiver_uid", "playback_blocker",
                                                     "https_checks", "youtube_app_checks")}
        calls = []
        try:
            smoke_test.ensure_clip = lambda: None
            smoke_test.receiver_uid = lambda tv, package: RECEIVER
            smoke_test.playback_blocker = lambda tv, me: None
            smoke_test.https_checks = lambda *a: (_ for _ in ()).throw(TimeoutError("timed out"))
            smoke_test.youtube_app_checks = lambda *a: calls.append("youtube")
            del smoke_test.results[:]
            with contextlib.redirect_stdout(io.StringIO()):
                smoke_test.playback_checks(None, {"receiver_package": "a.b"}, "10.0.0.5", "", False)
        finally:
            for k, v in saved.items():
                setattr(smoke_test, k, v)
        self.assertEqual(smoke_test.results, [False])
        self.assertEqual(calls, ["youtube"])


class Reboot(unittest.TestCase):
    def test_adb_hanging_while_the_tv_goes_down_is_fine(self):
        import subprocess
        import tvlib
        saved = tvlib.subprocess.run
        try:
            def hang(*a, **k):
                raise subprocess.TimeoutExpired("adb", 15)
            tvlib.subprocess.run = hang
            tvlib.Tv("10.0.0.7:5555").reboot()
        finally:
            tvlib.subprocess.run = saved


if __name__ == "__main__":
    unittest.main()
