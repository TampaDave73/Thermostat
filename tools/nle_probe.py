#!/usr/bin/env python3
"""Probe the NoLongerEvil hosted API and report what a logging dashboard could use.

Answers the questions that decide cloud-vs-self-hosted:
  - Is humidity reported?
  - Is there per-stage HVAC detail, or only on/off booleans?
  - Is there a change timestamp, or only poll time?

Usage:
    export NLE_API_KEY='nle_...'
    python3 nle_probe.py                 # summary
    python3 nle_probe.py --json          # raw response, for pasting into the viewer
    python3 nle_probe.py --watch 60      # poll and log CSV to stdout

Standard library only. The key is read from the environment and never printed.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = "https://nolongerevil.com/api/v1"

# Fields worth calling out, by what a dashboard would do with them.
INTEREST = {
    "humidity": "humidity — latent load; critical in a humid climate",
    "current_temperature": "ambient temperature — the main series",
    "target_temperature": "setpoint — draw as a step line",
    "target_temperature_low": "setpoint low (range mode)",
    "target_temperature_high": "setpoint high (range mode)",
    "hvac_ac_state": "compressor on/off — the runtime series",
    "hvac_heater_state": "heater on/off",
    "hvac_fan_state": "fan on/off",
    "fan_mode": "fan mode",
    "can_cool": "cooling wired",
    "can_heat": "heating wired",
    "away": "away/eco context band",
    "leaf": "efficiency indicator",
    "temperature_scale": "display preference only — values stay in C",
    "time_to_target": "device recovery estimate",
    "compressor_lockout_enabled": "short-cycle protection",
    "eco_mode_enabled": "eco state",
}

# Stage-level fields the self-hosted API exposes; checked for presence here.
SELF_HOSTED_STAGES = [
    "cool_x2", "cool_x3", "heat_x2", "heat_x3", "aux_heat",
    "emer_heat", "fan_cooling", "dehumidifier", "auto_dehum",
]


def request(path, key):
    req = urllib.request.Request(
        BASE + path,
        headers={
            "Authorization": "Bearer " + key,
            "Accept": "application/json",
            "User-Agent": "nle-probe/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        die(f"HTTP {e.code} on {path}\n{body}\n"
            + ("\nA 401/403 means the key is wrong, expired, or lacks scope."
               if e.code in (401, 403) else "")
            + ("\nA 429 means you are polling too fast — back off."
               if e.code == 429 else ""))
    except urllib.error.URLError as e:
        die(f"Could not reach {BASE} ({e.reason}). Check DNS/firewall.")


def die(msg):
    print("error: " + msg, file=sys.stderr)
    sys.exit(1)


def flatten(state):
    """Collapse the Nest object model into {field: (value, source_object)}."""
    out = {}
    for obj_name, obj in (state or {}).items():
        if not isinstance(obj, dict):
            continue
        for field, value in (obj.get("value") or {}).items():
            # Later objects do not clobber earlier ones; record the first source.
            out.setdefault(field, (value, obj_name))
    return out


def find_devices(key):
    data = request("/devices", key)
    if isinstance(data, list):
        return data
    for k in ("devices", "data", "results"):
        if isinstance(data.get(k), list):
            return data[k]
    die("Unexpected /devices shape:\n" + json.dumps(data, indent=2)[:800])


def device_id(dev):
    for k in ("id", "device_id", "deviceId", "serial"):
        if dev.get(k):
            return dev[k]
    return None


def report(dev, status):
    ident = device_id(dev)
    info = status.get("device", {})
    fields = flatten(status.get("state"))

    access = dev.get("accessType") or "?"
    print("=" * 68)
    print(f"Device : {info.get('name') or dev.get('name') or '(unnamed)'}")
    print(f"ID     : {ident}")
    print(f"Serial : {info.get('serial') or dev.get('serial') or '?'}")
    print(f"Access : {access}"
          + ("   (shared access — writes may be rejected; reads are fine)"
             if access == "shared" else ""))
    print(f"Fields : {len(fields)} across {len(status.get('state') or {})} state objects")
    print("=" * 68)

    print("\n-- Fields a dashboard would use " + "-" * 36)
    for name, why in INTEREST.items():
        if name in fields:
            value, src = fields[name]
            print(f"  [x] {name:<30} = {json.dumps(value):<12}  {why}")
    missing = [n for n in INTEREST if n not in fields]
    for name in missing:
        print(f"  [ ] {name:<30}   ABSENT      {INTEREST[name]}")

    print("\n-- Verdict " + "-" * 56)

    humid = [k for k in fields if "humid" in k.lower()]
    if humid:
        print(f"  humidity      : PRESENT ({', '.join(humid)})")
    else:
        print("  humidity      : ABSENT — cloud API cannot chart latent load.")
        print("                  This is the strongest argument for self-hosting")
        print("                  in a humid climate.")

    stages = [s for s in SELF_HOSTED_STAGES if s in fields]
    hvac_bools = [k for k in fields if k.startswith("hvac_")]
    if stages:
        print(f"  stage detail  : PRESENT ({', '.join(stages)})")
    else:
        print(f"  stage detail  : ABSENT — only {len(hvac_bools)} on/off flag(s): "
              f"{', '.join(hvac_bools) or 'none'}")
        print("                  Cannot separate stage 1 from stage 2 draw.")

    stamps = [o.get("object_timestamp")
              for o in (status.get("state") or {}).values()
              if isinstance(o, dict) and o.get("object_timestamp")]
    if stamps:
        newest = max(stamps) / 1000.0
        age = time.time() - newest
        when = datetime.fromtimestamp(newest, timezone.utc).isoformat()
        print(f"  change time   : PRESENT — newest {when} ({age/60:.1f} min old)")
        print("                  Use this, not poll time, as the sample timestamp.")
    else:
        print("  change time   : ABSENT — you can only record poll time, so")
        print("                  runtime edges blur to the poll interval.")

    print("\n-- All fields " + "-" * 54)
    for name in sorted(fields):
        value, src = fields[name]
        print(f"  {name:<34} {json.dumps(value)[:30]:<32} <- {src.split('.')[0]}")


def watch(key, devices, interval):
    """Poll and emit CSV. Demonstrates the resolution limit of a polled cloud API."""
    cols = ["ts", "device", "current_temperature", "target_temperature",
            "hvac_ac_state", "hvac_heater_state", "humidity", "away"]
    print(",".join(cols), flush=True)
    while True:
        for dev in devices:
            did = device_id(dev)
            try:
                fields = flatten(
                    request(f"/thermostat/{did}/status", key).get("state"))
            except SystemExit:
                raise
            except Exception as e:  # keep the logger alive across blips
                print(f"# fetch failed: {e}", file=sys.stderr, flush=True)
                continue
            row = [datetime.now(timezone.utc).isoformat(), str(did)]
            row += ["" if c not in fields else json.dumps(fields[c][0]).strip('"')
                    for c in cols[2:]]
            print(",".join(row), flush=True)
        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true",
                    help="print raw JSON only (paste into the viewer artifact)")
    ap.add_argument("--watch", type=int, metavar="SECONDS",
                    help="poll every N seconds and emit CSV (try 60)")
    args = ap.parse_args()

    key = os.environ.get("NLE_API_KEY", "").strip()
    if not key:
        die("set NLE_API_KEY first:\n    export NLE_API_KEY='nle_...'")
    if not key.startswith("nle_"):
        print("warning: key does not start with 'nle_'", file=sys.stderr)

    devices = find_devices(key)
    if not devices:
        die("no devices returned — is the key attached to the right account?")

    if args.watch:
        watch(key, devices, max(30, args.watch))
        return

    payloads = []
    for dev in devices:
        did = device_id(dev)
        if not did:
            print(f"skipping device with no id: {dev}", file=sys.stderr)
            continue
        payloads.append(request(f"/thermostat/{did}/status", key))

    if args.json:
        print(json.dumps(payloads if len(payloads) > 1 else payloads[0], indent=2))
        return

    for dev, status in zip(devices, payloads):
        report(dev, status)

    print("\nNext: python3 nle_probe.py --json > status.json")
    print("      then paste that file into the field viewer to see it rendered.")


if __name__ == "__main__":
    main()
