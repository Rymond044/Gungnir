# Commands

Everyday commands for running, checking and showing gungnIR. Run them from `gungnir/` (the repository root) unless said otherwise. Times shown by the CLI are in the host's local time; SQL shows UTC.

A shorthand used below:

```sh
alias server='docker compose -f deploy/compose.yaml exec -T server gungnir-server'
alias dc='docker compose -f deploy/compose.yaml'
```

Commands that write files on the host (`workload assign`, `evaluate --out`, `smd`) run outside the container: `cd server && uv run gungnir-server ...`. The host-side CLI talks to the same database on `localhost:5432`.

## Start, stop, rebuild

| What | Command |
|---|---|
| Start server and database | `dc up -d` |
| Stop (data kept) | `dc down` |
| Delete all data | `dc down -v` (asks nothing, think first) |
| New server version after a code change | `dc up -d --build server` (migrations apply at start; the agent spools meanwhile) |
| New interface version | `dc up -d --build web` |
| Server logs | `dc logs -f server \| grep -v ingest` |
| Upgrade installed agent and actuator | `(cd agent && cargo build --release -j 2) && sudo sh deploy/agent/upgrade.sh` |
| First agent and actuator installation | `(cd agent && cargo build --release -j 2) && (cd deploy/agent && sudo ./install.sh TOKEN_FILE)` |
| Agent logs | `journalctl -u gungnir-agent -f` |
| Actuator logs: every change, refusal and rollback | `journalctl -u gungnir-actuator -f` |
| What the agent sees | `gungnir-agent --probe` |

Back up the database before anything risky, restore into a scratch database to look at it:

```sh
mkdir -p ../backups
dc exec -T db pg_dump -U gungnir -Fc gungnir > ../backups/gungnir-$(date -u +%Y%m%dT%H%M%SZ).dump
dc exec -T db psql -U gungnir -c "CREATE DATABASE scratch"
dc exec -T db pg_restore -U gungnir -d scratch < ../backups/<file>.dump
```

## Is it working?

```sh
server host list                       # hosts and when their agent was last seen
server status laptop                   # collectors, facts (incl. workload.class), top processes, latest values
server status laptop --groups          # also control group series
server workload show laptop            # class changes of the last 24 h, and a class still pending
server anomalies laptop                # live records of the last 24 h
server anomalies laptop --open         # records still open
dc exec db psql -U gungnir -c "SELECT now() - at AS behind FROM detection_state"   # processing lag; inspect sample freshness separately
```

Interface: http://127.0.0.1:3000 (overview, incidents, actions, anomalies, audit, knowledge base). API in the browser: http://127.0.0.1:8080/docs; every endpoint but ingest and login needs a session (ADR 0064).

## Login

The account is `admin`. Its first password is made at the server's first start and shown only on this machine; the first login must change it.

```sh
server admin initial-password          # the initial password, while it is not changed
server admin reset-password            # forgot it: a new initial password, every session ends
```

## Tests and code checks

```sh
cd server && uv run ruff check && uv run ruff format --check && uv run pytest -q    # server; needs the database up
cd agent && cargo fmt --check && cargo clippy --all-targets && cargo test          # agent
cd web && pnpm check                                                                # interface: prettier, eslint, tsc, vitest
bash -n scenarios/*.sh                                                              # scripts parse
```

The interface in development, with hot reload against the running server: `cd web && pnpm install && pnpm dev`, then http://localhost:5173.

## Detection

### Records

```sh
server anomalies laptop --hours 2                  # last two hours
server anomalies laptop --detector robust          # robust.mad and robust.ewma only (also: threshold, impact, iforest)
server anomalies laptop --replay 7 --hours 200     # records of a replay
```

Each record is two lines: when (start, end or `open`, length), what (kind, detector, signal and entity, direction, score), then the value that opened it, the workload class and power profile, and what it was judged against. The score means:

- robust: |z|, alarm above 3;
- threshold and impact: value divided by the limit, alarm above 1 (`>999` when a "below" limit met zero);
- impact.budget: observed stalled seconds in the trailing minute divided by
  its allowed pressure budget; it opens at 1 while current pressure is still
  above the resource's impact level;
- forest: window score divided by the forest's threshold, alarm above 1.

New groups without their own baseline can be named from their measured share
of current device I/O, bounded by calibration. This activity alone does not
establish impact. A conclusive memcg OOM event can establish a group-limit cause
when periodic polling never saw the group; it does not invent an exact target.

### Workload classes

```sh
server workload show laptop --hours 48
server workload unmatched laptop                    # noticeable processes and units no rule covers
cd server && uv run gungnir-server workload assign laptop build --command zig       # or --unit name.service
```

`assign` appends a rule with provenance "operator, host, date" to `knowledge/local/laptop.toml`; the server reads it on its next step. Shipped rules: `knowledge/expected/workload_classes.toml`.

### Baselines

```sh
server baselines laptop                    # every series and class with a baseline
server baselines laptop --signal 'disk.*'
```

A class gets a baseline after 6 hours of samples in the last 7 days; until then the command shows how many hours each class has.

### Labeled runs and calibration

```sh
scenarios/calibrate.sh laptop            # about 17 min, leave the laptop alone; imports, calibrates, lists unmatched
scenarios/overhead.sh 60                 # agent overhead, 60 s per phase; then import its file:
server runs import laptop - < scenarios/runs/<file>.jsonl
server runs list laptop
server calibrate laptop <run>              # derive capacity again from an imported calibration run
server runs quiet laptop 2026-10-30T22:00+03:00 2026-10-30T23:00+03:00    # an hour you know was quiet
```

Label files and result tables in `scenarios/runs/` are local, not in git.

## Comparing detectors

```sh
server replay laptop                               # five compared variants and impact over all stored data
server replay laptop live --since 2026-11-09T12:00+00:00 --until 2026-11-13T10:00+00:00   # every live branch at once
server replay laptop robust-classes --since 2026-10-30T00:00+00:00 --until 2026-10-31T00:00+00:00
server evaluate laptop                             # table of the latest replay of each variant
cd server && uv run gungnir-server evaluate laptop --out ../scenarios/runs/$(date -u +%Y%m%dT%H%M%SZ)-evaluation.md
cd server && uv run gungnir-server smd ~/datasets/OmniAnomaly/ServerMachineDataset \
    --out ../scenarios/runs/$(date -u +%Y%m%dT%H%M%SZ)-smd.md                 # all 28 machines, about a minute
cd server && uv run gungnir-server smd ~/datasets/OmniAnomaly/ServerMachineDataset --machine machine-1-1
```

### Fault scenarios and the three approaches (S9)

```sh
scenarios/suite.sh laptop --pilot          # one pass at middle intensity, about 70 min; leave the laptop alone
scenarios/suite.sh laptop                  # five passes, intensity low, middle, high, about 6 h (a night)
scenarios/suite.sh laptop --level 2 cpu_hog writeback_storm    # some scenarios at one intensity
scenarios/actions.sh laptop                # cpu_hog, writeback_storm, two_hogs: a proposal confirmed by the script, about 25 min
scenarios/leak.sh laptop --plan            # read-only sizing for isolated С-1; no workload or units
server replay laptop live --since <first phase> --until <last phase + 5 min>    # also replays incidents
server compare laptop                      # alerts of thresholds, statistics and the hybrid; causes of the hybrid
cd server && uv run gungnir-server compare laptop --out ../scenarios/runs/$(date -u +%Y%m%dT%H%M%SZ)-comparison.md
```

Each phase's label says the cause and whether someone was hurt: the script measures the victim's own stall (pressure counters of its scope) and calls it harm from 0.10 on; a group held by its own limit is hurt by construction. `runs/<run>.harm.tsv` keeps the measured shares. A phase that hurt nobody should raise no alert; one that did should raise one, and the hybrid should name its cause and culprit. Raw samples live three days: replay within them, and dump the database after a night run.

Isolated С-1 uses a bounded temporary user slice with separate victim/leak
scopes. `leak.sh HOST` is also plan-only by default; the old automatic-confirmation
runner has been replaced. See workspace ADR 0074 for the sizing and acceptance
limits. Restart the server to load the changed memory_leak policy before a
future authorized pilot, and verify its current-use share in the knowledge UI.
No restart or workload run is implied by the plan command.

The short pilot and full run need **separate launch authorization**. Start only
one selected mode, never both as a batch:

```sh
scenarios/leak.sh laptop --pilot --run     # 20 min including warm-up; NOT slow-leak acceptance
```

```sh
scenarios/leak.sh laptop --run             # full growth windows; at most 6 h 30 min
```

The launcher prints its durable controller unit and ignored evidence directory.
Inspect its journal/result before starting anything else. Wait for the expected
memory_hog (pilot) or memory_leak (full) diagnosis with the exact culprit. Confirm
only memory_high with share=1.0 and signal=cgroup.mem_bytes for that exact leaf
scope in Chrome; a deduplicated equivalent proposal may name swap_io. The runner
records its actual cause separately from the expected diagnosis. After successful
verification use Revert and wait for acknowledged restoration; Keep does not pass
this restoration check. The runner never confirms, keeps, reverts or imports labels
on behalf of the operator. Result files distinguish a pilot from full acceptance.
Before retention expires, preserve raw telemetry and import/reconcile the measured
phase only after reviewing its timestamps, guard outcomes and cleanup evidence.
The code is prepared and checked offline; cgroup lifecycle, actual victim impact,
I/O attribution and action effectiveness await the separately authorized pilot.

Proposals and actions from the server's machine (the scenario scripts use these):

```sh
server proposals list laptop                                # waiting proposals of the open incident
server proposals confirm laptop <id> --by "<who>"           # or reject; written to the action log
server actions laptop --hours 6                             # state, outcome, who confirmed
```

Variants: `thresholds`, `robust-host`, `robust-classes`, `iforest`, `robust-classes+iforest`, `impact`. Table columns: phases found (a record of an expected signal overlaps the phase), opened inside (that record started inside the phase), recall, median delay, false alarms per hour outside phases, false alarms per hour on quiet intervals.

### Trying other parameters

Every tunable is in `server/src/gungnir_server/params.py`. Override some for a host-side run with a TOML file:

```sh
printf 'robust_k = 4.0\nbaseline_min_hours = 12\n' > /tmp/p.toml
cd server && GUNGNIR_PARAMS=/tmp/p.toml uv run gungnir-server replay laptop robust-classes
```

The live server uses the defaults.

Recomputing live records after a change of detection: raw samples are kept three days, so only records from the oldest raw sample on can be recomputed; never reset further back (the records before it are lost). Back up first, then with the server stopped:

```sql
SELECT min(ts) FROM samples s JOIN series x ON x.id = s.series_id WHERE x.signal = 'cpu.idle_ratio';  -- T
BEGIN;
DELETE FROM incidents;                                             -- rebuilt from the records
DELETE FROM anomalies WHERE replay_id IS NULL AND started_at >= 'T';
UPDATE anomalies SET ended_at = 'T' WHERE replay_id IS NULL AND (ended_at IS NULL OR ended_at > 'T');
UPDATE detection_state SET at = 'T', state = '{}';
UPDATE incident_state SET at = '<when the incidents should start>';
COMMIT;
```

Deleting incidents loses the operator's decisions: check `SELECT count(*) FROM proposals WHERE decided_at IS NOT NULL` first.

## Knowledge base

```sh
cd server && uv run gungnir-server knowledge check    # ontology, every layer, knowledge tests, HermiT
server knowledge check --no-hermit                    # in the container: no Java there, so no HermiT
```

The ontology is `knowledge/ontology/gungnir.ttl`; open it in Protégé (File → Open) to browse it and run HermiT there (Reasoner → HermiT). Saving from Protégé rewrites the file in its own order and drops the `#` comments, so edits are made in the text and checked with the command above. HermiT reports how it classified the root causes (disk, filesystem, memory, CPU).

## Manual demonstration stories

The [three-story guide](../docs/demonstration.md) covers browser confirmation,
actual verification, independent victim measurements and acknowledged rollback.
Run each story separately; no proposal is automatically confirmed:

```sh
python3 scenarios/demo.py laptop cpu --check                 # read-only readiness
python3 scenarios/demo.py laptop cpu --victim-workers 6       # CPU relief, desktop headroom
python3 scenarios/demo.py laptop rollback                    # ineffective action, two culprits
python3 scenarios/demo.py laptop expected                    # real offline build, expected annotation
```

The three-story runner preserves local evidence and imports fresh
`normal=false` labels; no leak, full control suite, replay or historical
rescoring is included. After successful verification, use Revert in Chrome
when prompted. It waits for actuator acknowledgement and checks the original
file value before stopping its scopes. Evidence and actual results are recorded
in the [2026-11-25 review](../docs/reviews/2026-11-25-demonstrations.md).

Remaining functional capture tools (run only within an authorized acceptance
session, with a healthy server and no existing incident/action):

```sh
python3 scenarios/acceptance_remaining.py --check
python3 scenarios/acceptance_remaining.py --expected-only
python3 scenarios/acceptance_remaining.py --io-only --isolated-io --fsync-iops 100 --writer-depth 4 --writer-jobs 1
```

These are raw captures, not automatic acceptance verdicts: `result.json` keeps
`passed=false` and the base runner exits unsuccessfully until a separate
case-specific review establishes the outcome. Preserve that file and save
reviewed judgments separately. Confirmation/restoration happen only through
the browser. The I/O fixture limits its own shared parent to 400 MB/s on the
laptop's NVMe; it does not cap the desktop or database. It records actual
kernel PSI, io.max and io.stat, then stops its scopes and reverts its slice
runtime settings. Expected-culprit capture requires an explicit operator
workload-class assignment for the exact build scope pattern; command-based
host classification does not establish a group's class.

`scenarios/build_history.py --output PATH` performs real offline agent release
builds from byte-identical private source copies, with per-build exit/timing
logs and source hashes. Run it in a bounded transient service (two allowed
CPUs, low priority, 3 GiB memory, no swap, maximum nine hours); its own workers
stop after eight hours or when mains disconnects. Exclude fault/acceptance
capture windows through normal labels. `scenarios/baseline_progress.py
--output PATH` polls settled eligible build histograms every five minutes;
its current laptop/service-specific ready threshold is six hours, not wall
time or generated history. A ready watcher does not itself close C-5: check a
fresh harmless build and the actual learned class band.

## Showing it (about 7 minutes)

Before: server up, calibration run done, a day of data collected.

1. `server status laptop`: the agent, its collectors, the current `workload.class`.
2. `server workload show laptop`, then start a build (`cd agent && cargo clean -p gungnir-agent && cargo build --release`); after about 30 s `workload show` reports `build`. Open `knowledge/expected/workload_classes.toml`: every rule has its source.
3. `stress-ng --cpu 0 --timeout 60s`, wait 40 s, `server anomalies laptop --hours 1`: a `threshold` record on `cpu.idle_ratio`, and after a baseline exists a `robust.mad` one; it closes about 15 s after the load ends.
4. `systemd-run --user --scope -p MemoryHigh=200M stress-ng --vm 1 --vm-bytes 400M --timeout 60s`: memory pressure in the group, an `impact` record when it is high enough.
5. `server baselines laptop --signal 'cpu.*'`: medians per class, power factors.
6. The comparison tables: `server evaluate laptop` and the latest `scenarios/runs/*-smd.md`.
7. `cd server && uv run pytest -q`.

## Raw SQL

```sh
dc exec db psql -U gungnir
```

```sql
SELECT detector, count(*) FROM anomalies WHERE replay_id IS NULL GROUP BY 1;
SELECT ts, value FROM facts WHERE name = 'workload.class' ORDER BY ts DESC LIMIT 20;
SELECT * FROM host_capacity;
SELECT id, variant, since, until FROM replays ORDER BY id;
SELECT hour, class, power, count(*) FROM histograms GROUP BY 1, 2, 3 ORDER BY 1 DESC LIMIT 20;
```

## When something is off

- No records although loads ran: `dc logs server | grep -i "cannot read knowledge"`. The server runs as uid 999 and reads `knowledge/` through a read-only mount, so the directory must be world-readable: `chmod 755 knowledge`. Then `dc restart server`.
- `calibrate.sh` stopped after the loads: the phases are in `scenarios/runs/<time>-calibration.jsonl`; finish by hand with `server runs import laptop - < <file>`, `server calibrate laptop <run>`, `server workload unmatched laptop`.
- Detection far behind: `SELECT now() - at FROM detection_state`; after a long stop it catches up one hour per step.

## Explanatory note

From the workspace (`DIPLOMA/`):

```sh
cd report/coursework && make -C diagrams && latexmk -pdf -shell-escape cource/cource_report.tex
```
