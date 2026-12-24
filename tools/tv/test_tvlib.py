import unittest

from tvlib import bypasses_proxy, proxy_errors

EXCLUSIONS = ["localhost", "127.0.0.1", "10.*", "*.local", "*.plex.direct", "plex.direct", "kinopoisk.ru", "*.ru", "*.su"]


class ProxyRules(unittest.TestCase):
    def test_current_list_is_accepted(self):
        self.assertEqual(proxy_errors("192.168.1.10", 1081, EXCLUSIONS), [])

    def test_punycode_breaks_the_whole_setting(self):
        # the 24.12.2026 incident: the TV dropped its proxy and YouTube stopped
        self.assertTrue(proxy_errors("192.168.1.10", 1081, EXCLUSIONS + ["*.xn--p1ai"]))

    def test_other_rejected_items(self):
        for item in ["", "a..b", "-a", "a b", "*.рф", "a_b"]:
            self.assertTrue(proxy_errors("h", 1, [item]), item)

    def test_bad_host_and_port(self):
        self.assertTrue(proxy_errors("bad host", 1081, []))
        self.assertTrue(proxy_errors("h", 0, []))
        self.assertTrue(proxy_errors("h", 70000, []))

    def test_split(self):
        for host in ["www.youtube.com", "rr3---sn-4g5e6nzz.googlevideo.com", "devstreaming-cdn.apple.com"]:
            self.assertFalse(bypasses_proxy(host, EXCLUSIONS), host)
        for host in ["rutube.ru", "media4.krasview.ru", "localhost", "10.0.0.7", "1-2.abc.plex.direct", "x.su"]:
            self.assertTrue(bypasses_proxy(host, EXCLUSIONS), host)

    def test_star_is_not_a_regex(self):
        self.assertFalse(bypasses_proxy("example.com", ["example.co"]))
        self.assertFalse(bypasses_proxy("aru", ["*.ru"]))


if __name__ == "__main__":
    unittest.main()
