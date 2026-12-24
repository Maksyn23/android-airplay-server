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


if __name__ == "__main__":
    unittest.main()
