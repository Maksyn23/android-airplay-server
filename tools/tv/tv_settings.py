#!/usr/bin/env python3
"""Proxy settings of the receiver's TV, kept here instead of being typed into adb by hand.

  tv_settings.py check            validate settings.local.json and compare it with the TV
  tv_settings.py apply [--reboot] write it to the TV; the TV only reads it at boot

After a reboot, smoke_test.py --play confirms that the TV really uses the proxy.
"""

import argparse
import subprocess
import sys

from tvlib import REQUIRED_DIRECT, REQUIRED_VIA_PROXY, AdbError, Tv, bypasses_proxy, load_settings, proxy_errors

KEYS = ("global_http_proxy_host", "global_http_proxy_port", "global_http_proxy_exclusion_list")
# a pac url wins over the static proxy, and the legacy setting can replace it at boot
CONFLICTS = ("global_proxy_pac_url", "http_proxy")


def desired(settings):
    proxy = settings["proxy"]
    return {
        "global_http_proxy_host": proxy["host"],
        "global_http_proxy_port": str(proxy["port"]),
        "global_http_proxy_exclusion_list": ",".join(proxy["exclusions"]),
    }


def validate(settings):
    proxy = settings["proxy"]
    problems = proxy_errors(proxy.get("host"), proxy.get("port"), proxy.get("exclusions"))
    if problems:
        return problems
    for host in list(REQUIRED_VIA_PROXY) + settings.get("via_proxy", []):
        if bypasses_proxy(host, proxy["exclusions"]):
            problems.append("%s must go through the proxy but an exclusion matches it" % host)
    for host in list(REQUIRED_DIRECT) + settings.get("direct", []):
        if not bypasses_proxy(host, proxy["exclusions"]):
            problems.append("%s must go direct but no exclusion matches it" % host)
    return problems


def tv_problems(tv, want):
    """Differences from the wanted setting, and settings that would override it."""
    diff = [k for k, v in want.items() if tv.setting(k) != v]
    conflicts = ["%s=%s" % (k, v) for k, v in ((k, tv.setting(k)) for k in CONFLICTS) if v]
    return diff, conflicts


def apply(tv, want):
    """Writes all keys or none: on any failure the original values are put back."""
    original = {k: tv.setting(k) for k in want}  # raises before anything is written
    try:
        for key, value in want.items():
            if original[key] != value:
                tv.put_setting(key, value)
        wrong = [k for k, v in want.items() if tv.setting(k) != v]
        if wrong:
            raise AdbError("readback differs: " + ", ".join(wrong))
        return True
    except BaseException as error:  # Ctrl-C too
        print("write failed (%r), restoring the previous values" % error)
    failed = []
    for key, value in original.items():
        try:
            if value is None:
                tv.delete_setting(key)
            else:
                tv.put_setting(key, value)
        except BaseException as again:
            failed.append("%s (%r)" % (key, again))
    try:
        restored = not failed and all(tv.setting(k) == v for k, v in original.items())
    except BaseException:
        restored = False
    print("previous values restored" if restored else
          "THE TV MAY HAVE A MIX OF OLD AND NEW VALUES (%s): run check, do not reboot it" % ", ".join(failed))
    return False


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
    try:
        diff, conflicts = tv_problems(tv, want)
    except AdbError as error:
        print("could not read the TV: %s" % error)
        return 1
    for key in KEYS:
        print("%-34s %s" % (key, "differs" if key in diff else "ok"))
    for conflict in conflicts:
        print("CONFLICT: %s overrides the static proxy; remove it first" % conflict)
    if args.action == "check":
        return 1 if diff or conflicts else 0
    if conflicts:
        return 1
    if diff and not apply(tv, want):
        return 1
    print("written" if diff else "nothing to change")
    if args.reboot:
        # an open Miracast screen survives the reboot and takes the TV off the home wifi
        try:
            tv.shell("am force-stop screnmirroring.com", timeout=20)
        except (AdbError, subprocess.TimeoutExpired) as error:
            print("could not close Miracast (%s), so not rebooting; reboot the TV by hand" % error)
            return 1
        tv.reboot()
        print("reboot sent; once the TV is up, run smoke_test.py --play")
    elif diff:
        print("the TV applies the proxy setting only after a reboot (--reboot)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
