#!/usr/bin/env python3
"""Workers for an explicitly authorized isolated С-1/pilot, never for planning."""

import argparse
import json
import random
import time
from pathlib import Path

PAGE = 4096
MIB = 2**20


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("role", choices=("leak", "victim"))
    p.add_argument("--initial-mib", type=int, required=True)
    p.add_argument("--cap-mib", type=int, required=True)
    p.add_argument("--rate", type=int, default=6)
    p.add_argument("--duration", type=int, required=True)
    p.add_argument("--log", type=Path, required=True)
    args = p.parse_args()
    if not 0 < args.initial_mib <= args.cap_mib or min(args.rate, args.duration) <= 0:
        p.error("positive bounded sizes, rate and duration are required")
    start = time.monotonic()
    blocks = [bytearray(args.initial_mib * MIB)]
    held = args.initial_mib
    rng = random.Random(1)
    pages = list(range(0, len(blocks[0]), PAGE)) if args.role == "victim" else []
    rng.shuffle(pages)
    with args.log.open("a", buffering=1) as log:
        while time.monotonic() - start < args.duration:
            begun = time.monotonic()
            if args.role == "leak":
                wanted = min(
                    args.cap_mib,
                    args.initial_mib + int((begun - start) / 60) * args.rate,
                )
                if wanted > held:
                    blocks.append(bytearray((wanted - held) * MIB))
                    held = wanted
                for block in blocks:
                    block[::PAGE] = b"\x01" * ((len(block) + PAGE - 1) // PAGE)
            else:
                for page in pages:
                    blocks[0][page] = (blocks[0][page] + 1) % 256
            elapsed = time.monotonic() - begun
            log.write(
                json.dumps({"at": time.time(), "mib": held, "sweep_s": elapsed}) + "\n"
            )
            time.sleep(max(0.01, 2 - elapsed))


if __name__ == "__main__":
    main()
