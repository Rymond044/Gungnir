#!/usr/bin/env python3
"""Collect real build history with bounded resources; never manufacture samples.

Run inside a transient systemd service with AllowedCPUs=0,1, MemoryMax=3G,
MemorySwapMax=0 and RuntimeMaxSec=9h. Logs and artifacts remain in --output.
Only private source copies are touched to request genuine recompilation.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=8 * 3600)
    parser.add_argument("--worker", type=int)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.worker is None:
        children = []
        try:
            for worker in range(3):
                children.append(
                    subprocess.Popen(
                        [
                            sys.executable,
                            str(Path(__file__).resolve()),
                            "--output",
                            str(args.output / f"worker-{worker}"),
                            "--seconds",
                            str(args.seconds),
                            "--worker",
                            str(worker),
                        ]
                    )
                )
                time.sleep(3)
            for child in children:
                if child.wait() != 0:
                    raise SystemExit("build worker failed")
        finally:
            for child in children:
                if child.poll() is None:
                    child.terminate()
        return
    target = args.output.resolve() / "target"
    source = args.output.resolve() / "source"
    if not source.exists():
        shutil.copytree(
            ROOT / "agent", source, ignore=shutil.ignore_patterns("target", ".git")
        )
    (args.output / "source-sha256.json").write_text(
        json.dumps(
            {
                str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(source.rglob("*"))
                if p.is_file()
            },
            indent=2,
        )
        + "\n"
    )
    common = [
        "--offline",
        "--manifest-path",
        str(source / "Cargo.toml"),
        "--target-dir",
        str(target),
    ]
    deadline = time.monotonic() + args.seconds
    sequence = 0
    while time.monotonic() < deadline:
        online = [
            p.read_text().strip() == "1"
            for p in Path("/sys/class/power_supply").glob("*/online")
        ]
        if not any(online):
            raise SystemExit("mains disconnected; stopping build history")
        sequence += 1
        started = datetime.now(UTC).isoformat()
        # A private copy has identical source bytes; only its mtime requests
        # another real build, without cargo clean's exclusive registry lock.
        (source / "gungnir-agent/src/main.rs").touch()
        with (args.output / "cargo.log").open("a") as log:
            build = subprocess.run(
                [
                    "cargo",
                    "build",
                    *common,
                    "--release",
                    "--jobs",
                    "2",
                    "-p",
                    "gungnir-agent",
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=900,
                check=False,
            )
        row = {
            "sequence": sequence,
            "started": started,
            "ended": datetime.now(UTC).isoformat(),
            "exit": build.returncode,
        }
        with (args.output / "builds.jsonl").open("a") as file:
            file.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)
        if build.returncode:
            raise SystemExit("real build failed; see cargo.log")


if __name__ == "__main__":
    main()
