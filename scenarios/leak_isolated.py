#!/usr/bin/env python3
"""Plan isolated C-1 by default; --run starts only the selected authorized mode.

--pilot is a separate 20-minute memory-contention check, not slow-leak acceptance.
Neither mode confirms proposals, requests Keep/Revert, or imports labels.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import demo
from leak_plan import MIB, memory_snapshot, plan

ROOT = Path(__file__).resolve().parent.parent
CGROUP = Path("/sys/fs/cgroup")
PREFIX = re.compile(r"gungnirc1[0-9]{8}T[0-9]{12}Z[0-9]+")


def write(path, value):
    payload = json.dumps(value, indent=2, default=str) + "\n"
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        temporary.write_text(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def append(path, value):
    with path.open("a") as output:
        output.write(json.dumps(value, default=str) + "\n")


def names(prefix):
    if not PREFIX.fullmatch(prefix):
        raise ValueError("invalid owned-unit prefix")
    return {
        "slice": prefix + ".slice",
        "controller": prefix + "-controller.service",
        **{role: prefix + "-" + role + ".scope" for role in ("anchor", "victim", "leak")},
    }


def mains():
    supplies = Path("/sys/class/power_supply")
    batteries = list(supplies.glob("*/capacity"))
    return not batteries or any(p.read_text().strip() == "1" for p in supplies.glob("*/online"))


def properties(unit):
    found = subprocess.run(
        [
            "systemctl",
            "--user",
            "show",
            unit,
            "--property=ControlGroup,ActiveState,LoadState",
        ],
        check=False,
        text=True,
        capture_output=True,
        timeout=10,
    )
    info = dict(line.split("=", 1) for line in found.stdout.splitlines() if "=" in line)
    if found.returncode and info.get("LoadState") != "not-found":
        raise RuntimeError(f"cannot inspect owned unit {unit}: {found.stderr.strip()}")
    if info.get("LoadState") == "not-found":
        info["ActiveState"] = "inactive"
    return info


def swap_devices():
    devices = {}
    for line in Path("/proc/swaps").read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) < 2 or fields[1] != "partition":
            raise RuntimeError("isolated I/O limits require simple block-device swap")
        device = Path(fields[0])
        number = device.stat().st_rdev
        if not number:
            raise RuntimeError("swap is not a block device")
        node = (Path("/sys/dev/block") / f"{os.major(number)}:{os.minor(number)}").resolve(strict=True)
        if (node / "partition").exists():
            node = node.parent
        if node.name.startswith(("zram", "dm-", "md", "loop")):
            raise RuntimeError("complex/RAM swap needs an explicit I/O-isolation review")
        identity = (node / "dev").read_text().strip()
        devices[identity] = {"node": "/dev/" + node.name, "id": identity}
    if not devices:
        raise RuntimeError("no supported swap device for the isolated experiment")
    return list(devices.values())


def verify_io_limits(parent, devices):
    limits = {}
    for line in (parent / "io.max").read_text().splitlines():
        identity, *items = line.split()
        limits[identity] = dict(item.split("=", 1) for item in items)
    for device in devices:
        row = limits.get(device["id"], {})
        for field, cap in (("rbps", 100000000), ("wbps", 50000000)):
            value = row.get(field)
            if value is None or value == "max" or int(value) > cap:
                raise RuntimeError("parent I/O limits were not applied")


def ancestor_headroom(parent, memory_needed, swap_needed):
    current = parent.parent
    while current.is_relative_to(CGROUP):
        for limit in ("memory.max", "memory.high", "memory.swap.max"):
            path = current / limit
            if path.exists():
                value = path.read_text().strip()
                if value != "max":
                    used_name = "memory.swap.current" if "swap" in limit else "memory.current"
                    needed = swap_needed if "swap" in limit else memory_needed
                    if int(value) - int((current / used_name).read_text()) < needed:
                        raise RuntimeError("shared ancestor headroom is insufficient: " + str(path))
        if current == CGROUP:
            break
        current = current.parent


def scope_command(unit, parent, controller, seconds, payload):
    return [
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "--unit=" + unit,
        "--slice=" + parent,
        "--property=MemoryHigh=infinity",
        "--property=MemoryMax=infinity",
        "--property=MemorySwapMax=infinity",
        "--property=RuntimeMaxSec=" + str(seconds),
        "--property=BindsTo=" + controller,
        "--property=After=" + controller,
        "--",
        *payload,
    ]


def owned_path(unit):
    info = properties(unit)
    group = info.get("ControlGroup", "")
    if not group or info.get("ActiveState") != "active":
        raise RuntimeError(f"owned unit is not active: {unit}")
    path = CGROUP / group.lstrip("/")
    if path.name != unit:
        raise RuntimeError("unexpected owned cgroup path")
    return path


def counter(path, key):
    values = dict(line.split() for line in path.read_text().splitlines())
    return int(values[key])


def independent_windows(rows, action):
    applied = action.get("applied_at")
    if not applied:
        return None, None
    t = datetime.fromisoformat(applied).timestamp()
    if not action.get("verified_at"):
        return None, None
    end = datetime.fromisoformat(action["verified_at"]).timestamp()
    shares = []
    for since, until in ((t - 30, t), (end - 30, end)):
        selected = [r for r in rows if since <= r["time"] <= until]
        if len(selected) < 5 or selected[0]["time"] - since > 6 or until - selected[-1]["time"] > 6:
            shares.append(None)
            continue
        if any(b["time"] - a["time"] > 6 for a, b in pairwise(selected)):
            shares.append(None)
            continue
        if selected[-1]["time"] - selected[0]["time"] < 24:
            shares.append(None)
            continue
        shares.append(demo.stall_share(selected, since, until, "memory"))
    return tuple(shares)


def cleanup(prefix, output):
    units = names(prefix)
    errors = []
    for role in ("leak", "victim", "anchor", "slice"):
        unit = units[role]
        try:
            subprocess.run(
                ["systemctl", "--user", "stop", unit],
                check=False,
                capture_output=True,
                timeout=30,
            )
            if properties(unit).get("ActiveState") not in ("inactive", "failed"):
                errors.append(unit)
            subprocess.run(
                ["systemctl", "--user", "reset-failed", unit],
                check=False,
                capture_output=True,
                timeout=10,
            )
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            errors.append(f"{unit}: {error}")
    try:
        reverted = subprocess.run(
            ["systemctl", "--user", "revert", units["slice"]],
            check=False,
            capture_output=True,
            timeout=10,
        )
        if reverted.returncode:
            errors.append("could not remove owned slice runtime settings")
    except (OSError, subprocess.SubprocessError) as error:
        errors.append(str(error))
    write(
        output / "cleanup.json",
        {"at": time.time(), "remaining_units_or_errors": errors},
    )
    result_path = output / "result.json"
    try:
        saved = json.loads(result_path.read_text())
        valid_result = isinstance(saved, dict) and isinstance(saved.get("passed"), bool)
    except (OSError, ValueError):
        valid_result = False
    if not valid_result:
        if result_path.exists():
            result_path.replace(output / f"result-invalid-{time.time_ns()}.json")
        write(
            result_path,
            {"passed": False, "error": "controller ended before producing a result"},
        )
    if errors:
        raise RuntimeError("owned-unit cleanup failed: " + ", ".join(errors))


class Runner:
    def __init__(self, host, prefix, output, pilot):
        self.host, self.prefix, self.out, self.pilot = host, prefix, output, pilot
        self.units = names(prefix)
        self.start = datetime.now(UTC).isoformat()
        self.rows = []
        self.children = []
        self.parent = None
        self.victim = None
        self.leak = None
        self.state = None
        self.hypotheses = []
        self.action = None
        self.proposal_cause = None
        self.application_seen = False
        self.binding_seen = False
        self.cause_seen = False
        self.accepted_hypotheses = set()
        self.growth_seen = False
        self.peak = 0.0
        self.phase_start = None
        self.last_db = 0
        self.expected = "memory_hog" if pilot else "memory_leak"

    def launch(self, role, payload, seconds):
        args = scope_command(
            self.units[role],
            self.units["slice"],
            self.units["controller"],
            seconds,
            payload,
        )
        with (self.out / (role + ".log")).open("w") as log:
            child = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
        self.children.append(child)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if child.poll() is not None:
                raise RuntimeError(f"{role} failed to start")
            if properties(self.units[role]).get("ActiveState") == "active":
                group = owned_path(self.units[role])
                for field in ("memory.max", "memory.high", "memory.swap.max"):
                    if (group / field).read_text().strip() != "max":
                        raise RuntimeError("unexpected leaf limit before intervention: " + field)
                return group
            time.sleep(0.1)
        raise RuntimeError(f"{role} did not become active")

    def sample(self):
        host = memory_snapshot(Path("/proc/meminfo").read_text())
        if host["MemAvailable"] < 3072 or not mains():
            raise RuntimeError("host memory reserve exhausted or mains disconnected")
        for filename, expected in (
            ("memory.max", 2560 * MIB),
            ("memory.swap.max", 1024 * MIB),
        ):
            if int((self.parent / filename).read_text()) != expected:
                raise RuntimeError("parent memory isolation changed during the run")
        ancestor_headroom(self.parent, 3072 * MIB, 2048 * MIB)
        if counter(self.parent / "memory.events", "oom_kill") or counter(
            self.parent / "memory.events", "oom"
        ):
            raise RuntimeError("OOM inside the experiment")
        if int((self.parent / "memory.swap.current").read_text()) > 0.9 * 1024 * MIB:
            raise RuntimeError("isolated swap safety margin exhausted")
        if any(child.poll() is not None for child in self.children):
            raise RuntimeError("owned workload exited unexpectedly")
        row = {
            "time": time.time(),
            "memory": demo.pressure(self.victim / "memory.pressure"),
            "parent_memory": int((self.parent / "memory.current").read_text()),
            "parent_swap": int((self.parent / "memory.swap.current").read_text()),
            "host_available_mib": host["MemAvailable"],
        }
        row["cpu"] = demo.pressure(self.victim / "cpu.pressure")
        row["parent_max_events"] = counter(self.parent / "memory.events.local", "max")
        if self.leak:
            row["leak_memory"] = int((self.leak / "memory.current").read_text())
            row["leak_high"] = (self.leak / "memory.high").read_text().strip()
            row["leak_high_events"] = counter(self.leak / "memory.events.local", "high")
        self.rows.append(row)
        append(self.out / "victim.jsonl", row)
        recent = demo.stall_share(self.rows, row["time"] - 120, row["time"], "memory")
        if self.phase_start and len(self.rows) >= 24 and row["time"] - self.phase_start >= 120:
            if recent is None:
                raise RuntimeError("victim PSI is unavailable")
            cpu_wait = demo.stall_share(self.rows, row["time"] - 120, row["time"], "cpu")
            if cpu_wait is None or cpu_wait >= 0.10:
                raise RuntimeError("CPU waiting confounds the memory experiment")
            self.peak = max(self.peak, recent)
        return row

    def observe(self):
        recent = datetime.fromtimestamp(
            max(datetime.fromisoformat(self.start).timestamp(), time.time() - 900), UTC
        ).isoformat()
        self.state = demo.snapshot(self.host, recent, self.prefix)
        if (
            self.state is None
            or self.state["lag"] is None
            or self.state["lag"] > 60
            or self.state["seen_age"] is None
            or self.state["seen_age"] > 30
        ):
            raise RuntimeError("observation/detection is stale")
        own = demo.sql(f"""SELECT json_build_object(
          'actions', (SELECT coalesce(json_agg(a), '[]') FROM actions a
            WHERE a.host_id=s.id AND a.target LIKE '%{self.prefix}%'),
          'proposals', (SELECT coalesce(json_agg(p), '[]') FROM (
            SELECT p.*, h.cause FROM proposals p JOIN hypotheses h ON h.id=p.hypothesis_id
            JOIN incidents i ON i.id=p.incident_id WHERE i.host_id=s.id AND i.replay_id IS NULL
            AND p.target LIKE '%{self.prefix}%') p),
          'log', (SELECT coalesce(json_agg(l), '[]') FROM action_log l
            JOIN actions a ON a.id=l.action_id
            WHERE a.host_id=s.id AND a.target LIKE '%{self.prefix}%')
          ) FROM hosts s WHERE s.name='{self.host}'""")
        self.state.update(own)
        self.hypotheses = demo.sql(f"""SELECT coalesce(json_agg(h), '[]') FROM hypotheses h
          JOIN incidents i ON i.id=h.incident_id JOIN hosts s ON s.id=i.host_id
          WHERE s.name='{self.host}' AND i.replay_id IS NULL AND h.last_seen >= '{recent}'""")
        append(
            self.out / "observations.jsonl",
            {**self.state, "hypotheses": self.hypotheses},
        )
        target = self.units["leak"]
        self.growth_seen |= any(
            r["detector"] == "growth" and r["entity"].endswith("/" + target) for r in self.state["records"]
        )
        self.cause_seen |= any(
            h["cause"] == self.expected and h.get("culprit", "") and h["culprit"].endswith("/" + target)
            for h in self.hypotheses
        )
        self.accepted_hypotheses.update(
            h["id"]
            for h in self.hypotheses
            if h["cause"] == self.expected and h.get("culprit") and h["culprit"].endswith("/" + target)
        )
        proposals = {p["id"]: p for p in self.state["proposals"]}
        actions = [a for a in self.state["actions"] if a["target"].endswith("/" + target)]
        if len(actions) > 1:
            raise RuntimeError("only one intervention is allowed in one isolated run")
        for action in actions:
            proposal = proposals.get(action["proposal_id"])
            if proposal is None or not self.cause_seen or proposal.get("target") != action["target"]:
                raise RuntimeError("intervention lacks the expected diagnosis or matching target")
            if (
                action["action"] != "memory_high"
                or proposal.get("action") != "memory_high"
                or proposal["parameter"].get("share") != 1.0
                or proposal["parameter"].get("signal") != "cgroup.mem_bytes"
            ):
                raise RuntimeError("intervention does not use the agreed current-use memory policy")
            self.action = action
            self.proposal_cause = proposal.get("cause")
            if action["state"] == "applied":
                files = action.get("files") or []
                actual = str(self.leak.relative_to(CGROUP))
                observed = bool(files) and all(
                    item["group"] == actual
                    and item["file"] == "memory.high"
                    and item["before"].strip() != item["after"].strip()
                    and (self.leak / "memory.high").read_text().strip() == item["after"].strip()
                    for item in files
                )
                self.application_seen |= observed
                self.binding_seen |= observed and counter(self.leak / "memory.events.local", "high") > 0

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.sample()
            if time.monotonic() - self.last_db >= 15:
                self.observe()
                self.last_db = time.monotonic()
            time.sleep(5)

    def run(self):
        duration = 20 * 60 if self.pilot else 390 * 60
        # An anchor creates the empty test slice before its limits are set.
        self.launch("anchor", ["sleep", str(duration)], duration)
        self.parent = owned_path(self.units["slice"])
        ancestor_headroom(self.parent, (2560 + 4096) * MIB, (1024 + 2048) * MIB)
        devices = swap_devices()
        io = [
            item
            for device in devices
            for item in (
                "IOReadBandwidthMax=" + device["node"] + " 100000000",
                "IOWriteBandwidthMax=" + device["node"] + " 50000000",
            )
        ]
        demo.command(
            [
                "systemctl",
                "--user",
                "set-property",
                "--runtime",
                self.units["slice"],
                "MemoryMax=2560M",
                "MemorySwapMax=1024M",
                "TasksMax=32",
                "CPUQuota=200%",
                *io,
            ]
        )
        for filename, expected in (
            ("memory.max", 2560 * MIB),
            ("memory.swap.max", 1024 * MIB),
        ):
            if int((self.parent / filename).read_text()) != expected:
                raise RuntimeError("parent limit was not applied: " + filename)
        verify_io_limits(self.parent, devices)
        write(
            self.out / "limits.json",
            {
                f: (self.parent / f).read_text()
                for f in (
                    "memory.max",
                    "memory.swap.max",
                    "cpu.max",
                    "pids.max",
                    "io.max",
                )
            },
        )
        quota, period = (self.parent / "cpu.max").read_text().split()
        if (
            quota == "max"
            or int(quota) / int(period) > 2.0
            or int((self.parent / "pids.max").read_text()) != 32
        ):
            raise RuntimeError("CPU/task safety limits were not applied")
        worker = str(ROOT / "scenarios/leak_workload.py")
        self.victim = self.launch(
            "victim",
            [
                sys.executable,
                worker,
                "victim",
                "--initial-mib=768",
                "--cap-mib=768",
                "--duration=" + str(duration),
                "--log=" + str(self.out / "victim-work.jsonl"),
            ],
            duration,
        )
        self.wait(300)
        baseline = demo.stall_share(self.rows, time.time() - 120, time.time(), "memory")
        if baseline is None or baseline >= 0.10:
            raise RuntimeError("victim is already waiting before the leak")
        self.phase_start = time.time()
        print(
            f"Wait for {self.expected} on {self.units['leak']}; confirm only its "
            "memory_high at share=1.0 in Chrome. Equivalent proposals may name "
            "swap_io. After verification use Revert and wait for acknowledgement.",
            flush=True,
        )
        self.leak = self.launch(
            "leak",
            [
                sys.executable,
                worker,
                "leak",
                "--initial-mib=" + ("2048" if self.pilot else "128"),
                "--cap-mib=2048",
                "--rate=6",
                "--duration=" + str(duration),
                "--log=" + str(self.out / "leak-work.jsonl"),
            ],
            duration,
        )
        deadline = time.monotonic() + duration - 300
        while time.monotonic() < deadline:
            self.wait(5)
            if self.action and self.action["state"] in ("refused", "reverted"):
                before, after = independent_windows(self.rows, self.action)
                setting_restored = self.action["state"] == "reverted" and demo.restored(self.action)
                passed = (
                    self.application_seen
                    and self.binding_seen
                    and self.cause_seen
                    and (self.pilot or self.growth_seen)
                    and self.peak >= 0.10
                    and self.action["outcome"] == "worked"
                    and before is not None
                    and before >= 0.10
                    and after is not None
                    and after < 0.10
                    and setting_restored
                )
                return {
                    "passed": passed,
                    "action": self.action,
                    "before": before,
                    "after": after,
                    "restored_while_alive": setting_restored,
                    "baseline": baseline,
                }
        raise RuntimeError("hard deadline reached without a complete verified and restored action")


def selected_plan(pilot):
    sizing = plan(memory_snapshot(Path("/proc/meminfo").read_text()))
    sizing["implementation"] = "prepared_offline_not_runtime_validated"
    sizing["mode"] = "pilot" if pilot else "full"
    sizing["calculated_at"] = datetime.now(UTC).isoformat()
    if pilot:
        sizing["siblings"]["leak_initial_mib"] = sizing["siblings"]["leak_cap_mib"]
        sizing["siblings"]["leak_rate_mib_per_min"] = 0
        sizing["timing_minutes"] = {
            "victim_warmup": 5,
            "hard_deadline_including_warmup": 20,
        }
        sizing["acceptance"] = "memory_hog contention/effect pilot only; no slow-growth acceptance"
    return sizing


def preflight(host, pilot=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise ValueError("invalid host name")
    for tool in ("docker", "systemd-run", "systemctl", "systemd-inhibit"):
        if not shutil.which(tool):
            raise RuntimeError("missing " + tool)
    sizing = selected_plan(pilot)
    if not sizing["snapshot_fit"] or not mains():
        raise RuntimeError("headroom/mains preflight failed: " + str(sizing["refusal_reasons"]))
    for service in ("gungnir-agent", "gungnir-actuator"):
        if demo.command(["systemctl", "is-active", service]) != "active":
            raise RuntimeError(service + " is not active")
    state = demo.snapshot(host, datetime.now(UTC).isoformat(), "gungnirc1-preflight")
    if (
        state is None
        or state["incidents"]
        or state["actions"]
        or state["lag"] is None
        or state["lag"] > 60
        or state["seen_age"] is None
        or state["seen_age"] > 30
    ):
        raise RuntimeError("existing incidents/actions or stale telemetry block launch")
    return sizing


def supervise(args, prefix, output):
    if not PREFIX.fullmatch(prefix) or output != ROOT / "scenarios/runs" / prefix:
        raise ValueError("unexpected controller output path")
    actual = Path("/proc/self/cgroup").read_text()
    if names(prefix)["controller"] not in actual:
        raise RuntimeError("supervisor must run in its own systemd controller service")
    preflight(args.host, args.pilot)
    runner = Runner(args.host, prefix, output, args.pilot)
    result = {
        "passed": False,
        "mode": "pilot" if args.pilot else "full",
        "start": runner.start,
    }

    def interrupted(_signum, _frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise RuntimeError("supervisor interrupted")

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        result.update(runner.run())
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        result["error"] = str(error)
    finally:
        result.update(
            {
                "ended_at": datetime.now(UTC).isoformat(),
                "peak_victim_memory_psi_120s": runner.peak,
                "phase_start": runner.phase_start,
                "phase_end": runner.rows[-1]["time"] if runner.rows else None,
                "expected_cause": runner.expected,
                "target_scope": runner.units["leak"],
                "harm": (runner.peak >= 0.10)
                if runner.phase_start and runner.rows and runner.rows[-1]["time"] - runner.phase_start >= 120
                else None,
                "growth_seen": runner.growth_seen,
                "cause_seen": runner.cause_seen,
                "expected_hypothesis_ids": sorted(runner.accepted_hypotheses),
                "proposal_cause": runner.proposal_cause,
                "application_seen": runner.application_seen,
                "binding_seen": runner.binding_seen,
            }
        )
        write(output / "result.json", result)
        try:
            cleanup(prefix, output)
            for child in runner.children:
                child.wait(timeout=10)
        except (
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
            subprocess.SubprocessError,
        ) as error:
            result.update({"passed": False, "cleanup_error": str(error)})
            write(output / "result.json", result)
    return 0 if result["passed"] else 1


def quoted_exec(args):
    # systemd parses these arguments directly; there is no intervening shell.
    return " ".join(
        '"' + str(a).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
        for a in args
    )


@contextmanager
def experiment_lock():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    with (runtime / "gungnir-c1.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan",
        "--check",
        action="store_true",
        help="read-only sizing, also the default",
    )
    mode.add_argument(
        "--run",
        action="store_true",
        help="requires separate authorization for this mode",
    )
    p.add_argument("--pilot", action="store_true", help="short contention check, not full C-1")
    p.add_argument("--supervisor", help=argparse.SUPPRESS)
    p.add_argument("--cleanup", help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.plan and (args.cleanup or args.supervisor):
        p.error("read-only planning cannot be combined with internal operational modes")
    if args.cleanup:
        cleanup(args.cleanup, ROOT / "scenarios/runs" / args.cleanup)
        return 0
    if not args.run:
        sizing = selected_plan(args.pilot)
        print(json.dumps(sizing, indent=2))
        return 0
    if args.supervisor:
        with experiment_lock():
            return supervise(args, args.supervisor, ROOT / "scenarios/runs" / args.supervisor)
    sizing = preflight(args.host, args.pilot)
    prefix = "gungnirc1" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + str(os.getpid())
    output = ROOT / "scenarios/runs" / prefix
    output.mkdir()
    write(output / "plan.json", sizing)
    write(
        output / "manifest.json",
        {
            "host": args.host,
            "units": names(prefix),
            "uid": os.getuid(),
            "sources": {
                name: hashlib.sha256((ROOT / "scenarios" / name).read_bytes()).hexdigest()
                for name in ("leak_plan.py", "leak_isolated.py", "leak_workload.py")
            },
        },
    )
    cleanup_cmd = quoted_exec([sys.executable, str(Path(__file__).resolve()), args.host, "--cleanup", prefix])
    payload = [
        sys.executable,
        str(Path(__file__).resolve()),
        args.host,
        "--run",
        "--supervisor",
        prefix,
    ]
    if args.pilot:
        payload.append("--pilot")
    seconds = 20 * 60 if args.pilot else 390 * 60
    demo.command(
        [
            "systemd-run",
            "--user",
            "--collect",
            "--unit=" + names(prefix)["controller"],
            "--property=RuntimeMaxSec=" + str(seconds),
            "--property=TimeoutStopSec=30",
            "--property=ExecStopPost=" + cleanup_cmd,
            "--",
            "systemd-inhibit",
            "--what=idle:sleep:handle-lid-switch",
            "--who=gungnir",
            "--why=isolated C1",
            *payload,
        ]
    )
    print(
        json.dumps(
            {
                "started_controller": names(prefix)["controller"],
                "evidence": str(output),
                "note": "Started is not acceptance. Confirm only the matching proposal "
                "in the browser; wait for restoration before stopping.",
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
