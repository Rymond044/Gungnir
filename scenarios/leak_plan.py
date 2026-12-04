#!/usr/bin/env python3
"""Read-only sizing for the proposed isolated C-1 (ADR 0074).

Reads /proc/meminfo and prints a plan. Never creates units, allocates a test
working set, writes cgroup limits, contacts the server or launches a workload.
The pressure time is a capacity estimate, not a prediction of victim PSI.
"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

MIB = 1024 * 1024


def memory_snapshot(text):
    fields = {}
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0].rstrip(":") in {"MemTotal", "MemAvailable", "SwapFree"}:
            if len(parts) != 3 or parts[2] != "kB":
                raise ValueError("unexpected /proc/meminfo units")
            fields[parts[0].rstrip(":")] = int(parts[1]) / 1024
    if set(fields) != {"MemTotal", "MemAvailable", "SwapFree"}:
        raise ValueError("memory availability or swap data is missing")
    return fields


def plan(memory, *, rate=6, ram=2560, swap=1024, victim=768, initial=128, cap=2048):
    if min(rate, ram, swap, victim, initial, cap) <= 0 or initial >= cap:
        raise ValueError(
            "positive budgets and an initial size below the cap are required"
        )
    overhead = 128
    remaining_ram = memory["MemAvailable"] - ram
    remaining_swap = memory["SwapFree"] - swap
    reasons = []
    if remaining_ram < 4096:
        reasons.append(
            "less than 4096 MiB of current MemAvailable remains outside the test budget"
        )
    if remaining_swap < 2048:
        reasons.append(
            "less than 2048 MiB of free swap remains outside the test budget"
        )
    if memory["MemTotal"] < ram + 4096:
        reasons.append("physical RAM cannot fit the test budget and the host reserve")
    earliest = (ram - victim - initial - overhead) / rate
    latest = (ram - victim - initial) / rate
    # Four completed hourly minima, an awkward first partial hour, sparse
    # observations and processing lag: keep a conservative 250-minute budget.
    growth_ready = 250
    if earliest < growth_ready + 5:
        reasons.append(
            "capacity pressure can precede the conservative growth-detection budget"
        )
    allocated = cap + victim + overhead
    capacity_left = ram + swap - allocated
    if allocated <= ram:
        reasons.append("the capped working sets do not exceed the isolated RAM budget")
    if capacity_left < 512:
        reasons.append("less than 512 MiB remains below the combined RAM/swap boundary")
    cap_at = (cap - initial) / rate
    if cap_at > 330:
        reasons.append(
            "the allocation cap is reached too late for a 390-minute hard deadline"
        )
    return {
        "kind": "proposal_only",
        "runner_ready": False,
        "snapshot_fit": not reasons,
        "refusal_reasons": reasons,
        "host_snapshot_mib": memory,
        "parent_slice": {
            "MemoryMax_mib": ram,
            "MemorySwapMax_mib": swap,
            "CPUQuota_percent_of_one_core": 200,
            "TasksMax": 32,
            "swap_device_read_bytes_per_s": 100000000,
            "swap_device_write_bytes_per_s": 50000000,
        },
        "siblings": {
            "victim_mib": victim,
            "leak_initial_mib": initial,
            "leak_rate_mib_per_min": rate,
            "leak_cap_mib": cap,
            "runtime_overhead_allowance_mib": overhead,
        },
        "timing_minutes": {
            "victim_warmup": 5,
            "conservative_growth_ready_by": growth_ready,
            "capacity_pressure_earliest": round(earliest, 2),
            "capacity_pressure_latest": round(latest, 2),
            "allocation_cap_at": round(cap_at, 2),
            "hard_deadline_including_warmup": 390,
        },
        "estimated_host_reserve_mib": round(remaining_ram, 1),
        "estimated_free_swap_outside_test_mib": round(remaining_swap, 1),
        "combined_capacity_margin_mib": capacity_left,
        "proposed_runtime_guards": {
            "stop_below_host_available_mib": 3072,
            "stop_on_oom": True,
            "stop_on_missing_psi": True,
            "stop_on_missing_workload_or_stale_telemetry": True,
        },
        "unproven": [
            "victim PSI >= 0.10 over 120 seconds",
            "low victim PSI before the leak",
            "memory.high improves victim PSI after manual confirmation",
            "the parent's memory.max is not misreported as global host exhaustion",
            "dynamic slice lifecycle, guard enforcement and cleanup",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--meminfo", type=Path, default=Path("/proc/meminfo"))
    args = parser.parse_args()
    result = plan(memory_snapshot(args.meminfo.read_text()))
    result["calculated_at"] = datetime.now(UTC).isoformat()
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
