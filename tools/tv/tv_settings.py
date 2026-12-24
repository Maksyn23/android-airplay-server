#!/usr/bin/env python3
"""Proxy settings of the receiver's TV, kept here instead of being typed into adb by hand.

  tv_settings.py check            validate settings.local.json and compare it with the TV
  tv_settings.py apply [--reboot] write it to the TV; the TV only reads it at boot
"""

import argparse
import sys

from tvlib import Tv, bypasses_proxy, load_settings, proxy_errors

KEYS = ("global_http_proxy_host", "global_http_proxy_port", "global_http_proxy_exclusion_list")


def desired(settings):
    proxy = settings["proxy"]
    return {
        "global_http_proxy_host": proxy["host"],
        "global_http_proxy_port": str(proxy["port"]),
        "global_http_proxy_exclusion_list": ",".join(proxy["exclusions"]),
    }


def validate(settings):
    proxy = settings["proxy"]
    problems = proxy_errors(proxy["host"], proxy["port"], proxy["exclusions"])
    for host in settings.get("via_proxy", []):
        if bypasses_proxy(host, proxy["exclusions"]):
            problems.append("%s must go through the proxy but an exclusion matches it" % host)
    for host in settings.get("direct", []):
        if not bypasses_proxy(host, proxy["exclusions"]):
            problems.append("%s must go direct but no exclusion matches it" % host)
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("check", "apply"))
    parser.add_argument("--reboot", action="store_true", help="reboot the TV after apply, so that it takes effect")
    args = parser.parse_args()

    settings = load_settings()
    problems = validate(settings)
    for problem in problems:
        print("INVALID: " + problem)
    if problems:
        return 1
    print("settings.local.json is valid for Android 7")

    tv = Tv(settings["tv"])
    if not tv.connect():
        print("TV %s is not reachable over adb" % settings["tv"])
        return 1
    want = desired(settings)
    diff = {k: v for k, v in want.items() if tv.setting(k) != v}
    for key in KEYS:
        print("%-34s %s" % (key, "differs" if key in diff else "ok"))
    if args.action == "check":
        return 1 if diff else 0

    for key, value in diff.items():
        tv.shell("settings put global %s '%s'" % (key, value))
    still = [k for k, v in want.items() if tv.setting(k) != v]
    if still:
        print("could not write: " + ", ".join(still))
        return 1
    if diff and args.reboot:
        print("rebooting the TV")
        # an open Miracast screen survives the reboot and takes the TV off the home wifi
        tv.shell("am force-stop screnmirroring.com; reboot", timeout=20)
    elif diff:
        print("written; the TV applies the proxy setting only after a reboot (--reboot)")
    else:
        print("nothing to change")
    return 0


if __name__ == "__main__":
    sys.exit(main())
