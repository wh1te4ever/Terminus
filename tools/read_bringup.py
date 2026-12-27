#!/usr/bin/env python3
"""Report a krw-bringup.plist pulled back off the device.

    python3 tools/read_bringup.py ~/Downloads/krw-bringup.plist
"""
import plistlib, sys

PHASES = ((4, "root-context"), (17, "state-vector"), (35, "procedure-graph"),
          (40, "destination"), (44, "metadata"), (47, "helper-records"))


def phase(complete):
    for bound, name in PHASES:
        if complete <= bound:
            return name
    return "bind-and-log"


def main(path):
    with open(path, "rb") as handle:
        plan = plistlib.load(handle)
    if not plan.get("enabled"):
        print("bring-up is not enabled in this plan")
        return 1
    total = plan.get("total", 0)
    low = plan.get("low", 0)
    high = plan.get("high", 0)
    cursor = plan.get("cursor")
    outcome = plan.get("outcome", "none")
    print(f"profile  {plan.get('profile', '?')}  build {plan.get('build', '?')}")
    print(f"runs     {plan.get('runs', 0)}   updated {plan.get('updated', '?')}")
    print(f"fields   {total}   last trial {plan.get('trial', 0)} ({outcome})")
    if outcome == "none" and not total:
        print("\nNo run has been recorded yet; launch the app once.")
        return 0
    if outcome == "attempting" and cursor is not None:
        print(f"\nThe device stopped while issuing field {cursor} "
              f"({phase(cursor + 1)}).")
        print(f"Fields 0..{cursor - 1} were issued and returned."
              if cursor else "No field returned before it.")
        print("Relaunch once: the app prints BRINGUP VERDICT with that field's "
              "pointer and value and issues nothing.")
    elif outcome == "attempting":
        print(f"\nThe device stopped during a run capped at "
              f"{plan.get('trial', 0)} fields, before any field cursor landed.")
        print("Relaunch to halve the range.")
    elif total and not high:
        print(f"\nAll {total} fields were issued without a panic, so the fault "
              "is downstream of the forged scratch.")
    else:
        print(f"\nSafe below {low}; first failing count {high or 'unknown'}.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
