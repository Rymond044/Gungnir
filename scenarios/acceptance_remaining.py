#!/usr/bin/env python3
"""Bounded real-workload acceptance evidence for C-3, C-4 and C-7.

No proposal is confirmed by this runner. Confirmation remains in the browser.
The compiler fixture is generated source, not a renamed stress process.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from demo import CGROUP, Runner, command, stall_share


def compile_workload(output, seconds, workers):
    def stop(_signal, _frame):
        raise SystemExit("compiler fixture stopped")

    signal.signal(signal.SIGTERM, stop)
    source = output / "build.c"
    source.write_text(
        "#include <stdint.h>\n"
        + "\n".join(
            f"uint64_t f{i}(uint64_t x) {{ for(unsigned j=0;j<1000;j++) "
            f"x=(x*{2 * i + 3}ULL)^(x>>{i % 19 + 1}); return x; }}"
            for i in range(1200)
        )
        + "\nint main(void) { return f0(1)==0; }\n"
    )
    shutil.copy2(source, output.parent / "compiler-source.c")
    deadline = time.monotonic() + seconds
    children = []
    completed = 0
    try:
        while time.monotonic() < deadline:
            for slot, child in list(children):
                if child.poll() is not None:
                    if child.returncode:
                        raise RuntimeError("compiler failed")
                    completed += 1
                    children.remove((slot, child))
            occupied = {slot for slot, _ in children}
            for slot in range(workers):
                if slot not in occupied:
                    children.append(
                        (
                            slot,
                            subprocess.Popen(
                                [
                                    "cc",
                                    "-O2",
                                    str(source),
                                    "-o",
                                    str(output / f"program-{slot}"),
                                ],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            ),
                        )
                    )
            time.sleep(0.1)
    finally:
        for _, child in children:
            child.terminate()
        for _, child in children:
            child.wait()
        (output.parent / "compiled.json").write_text(
            json.dumps(
                {
                    "successful_builds": completed,
                    "workers": workers,
                    "source": "generated arithmetic benchmark, compiled and linked by cc -O2",
                },
                indent=2,
            )
            + "\n"
        )


class Acceptance(Runner):
    def launch(self, suffix, args, *, properties=()):
        return super().launch(
            suffix,
            args,
            properties=properties,
            slice_name=getattr(self, "slice_name", None),
        )

    def io_parent(self):
        self.slice_name = "gungnirio" + self.stamp + ".slice"
        unit = self.unit + "-anchor.scope"
        self.units.append(unit)
        with (self.out / "anchor.log").open("w") as log:
            self.processes.append(
                subprocess.Popen(
                    [
                        "systemd-run",
                        "--user",
                        "--scope",
                        "--quiet",
                        "--unit=" + unit,
                        "--slice=" + self.slice_name,
                        "--",
                        "sleep",
                        "800",
                    ],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        for _ in range(50):
            value = command(
                [
                    "systemctl",
                    "--user",
                    "show",
                    self.slice_name,
                    "-p",
                    "ControlGroup",
                    "--value",
                ]
            )
            if value and (CGROUP / value.lstrip("/") / "io.max").exists():
                self.apps = CGROUP / value.lstrip("/")
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("isolated I/O parent did not appear")
        command(
            [
                "systemctl",
                "--user",
                "set-property",
                "--runtime",
                self.slice_name,
                "MemoryMax=3G",
                "MemorySwapMax=0",
                "TasksMax=64",
                "IOWriteBandwidthMax=/dev/nvme0n1 400000000",
            ]
        )
        actual = (self.apps / "io.max").read_text()
        identity = Path("/sys/class/block/nvme0n1/dev").read_text().strip()
        if not any(
            line.startswith(identity + " ") and "wbps=400000000" in line.split()
            for line in actual.splitlines()
        ):
            raise RuntimeError("isolated parent write bandwidth cap not applied")
        (self.out / "parent-limits.json").write_text(
            json.dumps(
                {
                    "slice": self.slice_name,
                    "group": str(self.apps),
                    "io.max": actual,
                    "memory.max": (self.apps / "memory.max").read_text(),
                    "purpose": "Shared capacity for test writer and victim only; physical device and database stay outside.",
                },
                indent=2,
            )
            + "\n"
        )

    def cleanup(self):
        try:
            super().cleanup()
        finally:
            if getattr(self, "slice_name", None):
                command(["systemctl", "--user", "stop", self.slice_name])
                command(["systemctl", "--user", "revert", self.slice_name])
                state = command(
                    [
                        "systemctl",
                        "--user",
                        "show",
                        self.slice_name,
                        "-p",
                        "ActiveState",
                        "--value",
                    ]
                )
                path = self.out / "cleanup.json"
                data = json.loads(path.read_text()) if path.exists() else {}
                data["parent_slice_state"] = state
                path.write_text(json.dumps(data, indent=2) + "\n")
                if state not in ("inactive", "failed"):
                    raise RuntimeError("isolated I/O parent is still active")

    def tick(self, victim):
        super().tick(victim)
        groups = {}
        for unit in self.units:
            path = self.apps / unit
            if not path.exists():
                continue
            values = {}
            for name in (
                "cpu.pressure",
                "io.pressure",
                "memory.pressure",
                "cpu.stat",
                "io.stat",
                "io.max",
                "memory.current",
            ):
                try:
                    values[name] = (path / name).read_text()
                except OSError:
                    pass
            groups[unit] = values
        with (self.out / "kernel-observations.jsonl").open("a") as file:
            file.write(json.dumps({"time": time.time(), "groups": groups}) + "\n")

    def save_stage(self, name, **details):
        row = {"stage": name, "time": time.time(), **details}
        with (self.out / "stages.jsonl").open("a") as file:
            file.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)

    def story(self, scratch):
        if self.args.io_only:
            return self.io_story(scratch)
        shutil.copy2(Path(__file__), self.out / "acceptance_remaining.py")
        cpus = sorted(os.sched_getaffinity(0))[:12]
        affinity = ",".join(map(str, cpus))
        _, cpu_victim = self.launch(
            "victim",
            [
                "taskset",
                "-c",
                affinity,
                "stress-ng",
                "--cpu",
                "4",
                "--timeout",
                "850s",
            ],
        )
        self.wait(90, cpu_victim)
        self.save_stage(
            "cpu-victim-alone",
            wait=stall_share(self.samples, self.samples[0]["time"], time.time(), "cpu"),
        )
        build_at = time.time()
        _, compiler = self.launch(
            "build",
            [
                "taskset",
                "-c",
                affinity,
                sys.executable,
                str(Path(__file__).resolve()),
                "--compile",
                str(scratch),
                "--seconds",
                "700",
                "--workers",
                "12",
            ],
            properties=("MemoryMax=3G", "MemorySwapMax=0"),
        )
        self.wait(100, cpu_victim)
        self.save_stage(
            "expected-build-harm",
            wait=stall_share(self.samples, build_at + 20, time.time(), "cpu"),
        )
        if self.args.expected_only:
            return {
                "passed": False,
                "note": "Raw evidence requires expected/harm review.",
            }
        _, io_victim = self.launch(
            "io-victim",
            [
                "fio",
                "--name=victim",
                "--filename=" + str(scratch / "victim.dat"),
                "--size=64m",
                "--rw=randread" if self.args.read_victim else "--rw=randwrite",
                "--bs=4k",
                "--direct=1" if self.args.read_victim else "--fsync=1",
                "--rate_iops=400" if self.args.read_victim else "--rate_iops=200",
                "--time_based",
                "--runtime=650",
                "--output=" + str(self.out / "fio-victim.json"),
                "--output-format=json",
            ],
        )
        # Preserve a second independent PSI stream alongside the CPU victim.
        self.wait(25, io_victim)
        io_at = time.time()
        _, writer = self.launch(
            "writer",
            [
                "fio",
                "--name=writer",
                "--filename=" + str(scratch / "writer.dat"),
                "--size=8g",
                "--rw=write",
                "--bs=1m",
                "--time_based",
                "--runtime=600",
                "--output=" + str(self.out / "fio-writer.json"),
                "--output-format=json",
            ],
        )
        self.save_stage(
            "simultaneous-causes-start", cpu_group=str(compiler), io_group=str(writer)
        )
        self.wait(100, io_victim)
        self.save_stage(
            "simultaneous-causes-end",
            io_wait=stall_share(self.samples, io_at + 10, time.time(), "io"),
        )
        for suffix in ("build", "victim"):
            subprocess.run(
                ["systemctl", "--user", "stop", self.unit + "-" + suffix + ".scope"],
                capture_output=True,
                timeout=20,
                check=False,
            )
        self.save_stage("io-only-start", before_io_max=(writer / "io.max").read_text())
        self.wait(60, io_victim)
        self.save_stage(
            "io-action-ready",
            io_wait=stall_share(self.samples, time.time() - 30, time.time(), "io"),
        )
        # Keep the actual target alive for confirmation, verification and restoration.
        end = time.monotonic() + 330
        while time.monotonic() < end:
            self.tick(io_victim)
            with (self.out / "io-max.jsonl").open("a") as file:
                file.write(
                    json.dumps(
                        {"time": time.time(), "io_max": (writer / "io.max").read_text()}
                    )
                    + "\n"
                )
            if (self.out / "finish").exists():
                break
        self.save_stage("finished", io_max=(writer / "io.max").read_text())
        return {
            "passed": False,
            "note": "Raw evidence requires case-specific review; no automatic pass.",
        }

    def io_story(self, scratch):
        if self.args.isolated_io:
            self.io_parent()
        if self.args.read_victim:
            subprocess.run(
                [
                    "fio",
                    "--name=seed",
                    "--filename=" + str(scratch / "victim.dat"),
                    "--size=64m",
                    "--rw=write",
                    "--bs=1m",
                    "--direct=1",
                    "--end_fsync=1",
                    "--output=" + str(self.out / "victim-seed.json"),
                    "--output-format=json",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=30,
            )
        _, victim = self.launch(
            "io-victim",
            [
                "fio",
                "--name=victim",
                "--filename=" + str(scratch / "victim.dat"),
                "--size=64m",
                "--rw=randread" if self.args.read_victim else "--rw=randwrite",
                "--bs=4k",
                "--direct=1" if self.args.read_victim else "--fsync=1",
                "--rate_iops=" + str(self.args.victim_iops)
                if self.args.read_victim
                else "--rate_iops=" + str(self.args.fsync_iops),
                "--time_based",
                "--runtime=700",
                "--output=" + str(self.out / "fio-victim.json"),
                "--output-format=json",
            ],
        )
        self.wait(25, victim)
        self.save_stage(
            "io-victim-alone",
            wait=stall_share(self.samples, self.samples[0]["time"], time.time(), "io"),
        )
        if stall_share(self.samples, self.samples[0]["time"], time.time(), "io") >= 0.1:
            raise RuntimeError(
                "victim already has noticeable I/O impact without the writer"
            )
        _, writer = self.launch(
            "writer",
            [
                "fio",
                "--name=writer",
                "--filename=" + str(scratch / "writer.dat"),
                "--size=4g",
                "--rw=write",
                "--bs=1m",
                "--direct=1",
                "--ioengine=libaio",
                "--iodepth=" + str(self.args.writer_depth),
                "--numjobs=" + str(self.args.writer_jobs),
                "--rate=800m",
                "--time_based",
                "--runtime=650",
                "--output=" + str(self.out / "fio-writer.json"),
                "--output-format=json",
            ],
            properties=("MemoryMax=2G", "MemorySwapMax=0"),
        )
        self.save_stage(
            "io-writer-start", before_io_max=(writer / "io.max").read_text()
        )
        deadline = time.monotonic() + 580
        while time.monotonic() < deadline:
            self.tick(victim)
            if (self.out / "finish").exists():
                break
        self.save_stage("finished", io_max=(writer / "io.max").read_text())
        return {"passed": False, "note": "Raw evidence requires intervention review."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile", type=Path)
    parser.add_argument("--seconds", type=int, default=600)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--io-only", action="store_true")
    parser.add_argument("--expected-only", action="store_true")
    parser.add_argument("--read-victim", action="store_true")
    parser.add_argument("--victim-iops", type=int, default=800)
    parser.add_argument("--isolated-io", action="store_true")
    parser.add_argument("--fsync-iops", type=int, default=200)
    parser.add_argument("--writer-depth", type=int, default=32)
    parser.add_argument("--writer-jobs", type=int, default=2)
    args = parser.parse_args()
    if args.compile:
        compile_workload(args.compile, args.seconds, args.workers)
    else:
        args.host = "laptop"
        args.story = (
            "io"
            if args.io_only
            else "expected-harm"
            if args.expected_only
            else "remaining"
        )
        Acceptance(args).run()


if __name__ == "__main__":
    main()
