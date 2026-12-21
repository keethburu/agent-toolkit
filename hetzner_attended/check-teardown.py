#!/usr/bin/env python3
"""Check saved one-shot teardown evidence; never contact the provider."""

import argparse
import json
from pathlib import Path


EMPTY_BASELINE = {
    kind: []
    for kind in (
        "servers",
        "firewalls",
        "primary_ips",
        "floating_ips",
        "volumes",
        "load_balancers",
        "snapshots",
        "ssh_keys",
    )
}


def resource_id(value):
    return type(value) is int and value > 0


def resource_ids(values):
    return isinstance(values, list) and all(map(resource_id, values))


def check(state):
    records = []
    for name in ("vm-manifest.json", "teardown-receipt.json"):
        try:
            record = json.loads((state / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict):
            return f"missing or unreadable {name}"
        records.append(record)
    manifest, receipt = records
    run = manifest.get("run_id")
    if not isinstance(run, str) or not run or run != receipt.get("run_id"):
        return "receipt does not identify this run"
    if receipt.get("zero_residual_billable_resources") is not True:
        return "receipt does not affirm zero residual billable resources"
    baselines = manifest.get("pre_baseline"), receipt.get("pre_baseline"), receipt.get("post_snapshot")
    if any(baseline != EMPTY_BASELINE for baseline in baselines):
        return "the eight-inventory empty project baseline is missing or not restored"
    if manifest.get("server_id") != receipt.get("server_id"):
        return "receipt does not identify the manifest server"
    for id_field, deleted_field in (
        ("server_id", "deleted_servers"),
        ("firewall_id", "deleted_firewalls"),
        ("ssh_key_id", "deleted_ssh_keys"),
    ):
        rid = manifest.get(id_field)
        verified = receipt.get(deleted_field)
        if not resource_id(rid) or not resource_ids(verified) or verified != [rid]:
            return f"missing or unexpected deletion evidence: {deleted_field}"
    ips = manifest.get("primary_ip_ids")
    verified = receipt.get("verified_primary_ips_404")
    if (
        not resource_ids(ips)
        or not 1 <= len(ips) <= 2
        or len(set(ips)) != len(ips)
        or not resource_ids(verified)
        or verified != sorted(ips)
    ):
        return "missing or unexpected 404 evidence for Primary IPs"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir", type=Path)
    args = parser.parse_args()
    error = check(args.state_dir)
    if error:
        parser.exit(1, f"Teardown not verified: {error}\n")
    print("Recorded teardown evidence matches this run (offline check).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
