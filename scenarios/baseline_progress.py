#!/usr/bin/env python3
"""Read-only progress for the currently running real-build acceptance check."""

import argparse
import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUERY = """BEGIN READ ONLY;
SELECT coalesce(json_agg(r), '[]') FROM (
 SELECT s.signal,s.entity,sum((SELECT sum(n) FROM unnest(z.counts) n)) AS samples,
 sum((SELECT sum(n) FROM unnest(z.counts) n))*5.0/3600 AS hours
 FROM histograms z JOIN series s ON s.id=z.series_id JOIN hosts h ON h.id=s.host_id
 WHERE h.name='laptop' AND z.class='build' AND z.hour>=date_trunc('hour',now())-interval '7 days'
 AND ((s.signal='cpu.idle_ratio' AND s.entity='host') OR
 (s.signal='cgroup.cpu_cores' AND s.entity LIKE '%/gungnir-build-history-20261211.service'))
 GROUP BY s.signal,s.entity ORDER BY s.signal
) r;
COMMIT"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 9 * 3600
    while time.monotonic() < deadline:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(ROOT / "deploy/compose.yaml"),
                "exec",
                "-T",
                "db",
                "psql",
                "-XAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "gungnir",
                "-d",
                "gungnir",
                "-c",
                QUERY,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        row = {"at": datetime.now(UTC).isoformat(), "ready": False}
        if result.returncode == 0:
            lines = [
                s for s in result.stdout.splitlines() if s not in ("BEGIN", "COMMIT")
            ]
            row["series"] = json.loads("\n".join(lines))
            row["ready"] = len(row["series"]) == 2 and all(
                r["samples"] >= 4320 for r in row["series"]
            )
        else:
            row["error"] = "read-only histogram query failed"
        (args.output / "baseline-progress.json").write_text(
            json.dumps(row, indent=2) + "\n"
        )
        with (args.output / "baseline-progress.jsonl").open("a") as file:
            file.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)
        if row["ready"]:
            return
        time.sleep(300)
    raise SystemExit("six eligible build hours were not reached within nine hours")


if __name__ == "__main__":
    main()
