"""Failures from the December 6-7 control, with adjacent harmless cases."""

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from gungnir_server import base, frame
from gungnir_server.detection.detectors import Context, Robust, group_cold, pressure_levels
from gungnir_server.detection.records import Opened, Tracker
from gungnir_server.evidence import Evidence, Record, Value
from gungnir_server.inference import RuleEngine
from gungnir_server.params import Params

P = Params()
FIXTURE = json.loads((Path(__file__).parent / "fixtures/s9-control-io.json").read_text())


@pytest.fixture(scope="module")
def engine():
    return RuleEngine(base.load(), P)


def captured_frame(phase):
    rows = [r for r in FIXTURE["series"] if r["phase"] == phase]
    grid = np.array(sorted({round(t * 1000) for r in rows for t, v in r["samples"]}), dtype=np.int64)
    series = [frame.SeriesMeta(i + 1, r["signal"], r["entity"]) for i, r in enumerate(rows)]
    samples = {
        i + 1: (
            np.array([round(t * 1000) for t, v in r["samples"]], dtype=np.int64),
            np.array([v for t, v in r["samples"]]),
        )
        for i, r in enumerate(rows)
    }
    return frame.build(grid, series, samples)


class NewGroups:
    def lookup(self, meta, cls, power):
        return None

    def cold(self, meta, ctx):
        return (
            group_cold(
                meta,
                ctx,
                {("disk.write_bytes_per_s", "nvme0n1"): FIXTURE["write_capacity"]},
                pressure_levels(),
            )
            if meta.signal.startswith("cgroup.")
            else None
        )


@pytest.mark.parametrize("phase", ["bulk_sequential_writer-4", "writeback_storm-4", "writeback_storm-5"])
def test_captured_new_writer_contribution_is_available_for_attribution(phase):
    f = captured_frame(phase)
    n = len(f.ts)
    ctx = Context(f, 0, np.full(n, "interactive", dtype=object), np.full(n, "balanced/ac", dtype=object), P)
    opened = [
        e
        for ev in Robust(NewGroups(), ewma=False).evaluate(ctx)
        for e in Tracker(P).feed(ev)
        if isinstance(e, Opened)
    ]
    targets = {
        f.series[r.series_id - 1].entity
        for e in opened
        for r in e.records
        if f.series[r.series_id - 1].signal == "cgroup.write_bytes_per_s"
    }
    expected = phase.rsplit("-", 1)[0] + ".scope"
    assert any(entity.endswith(expected) and "victim-" not in entity for entity in targets)


def test_new_writer_activity_does_not_claim_harm_by_itself(engine):
    f = captured_frame("bulk_sequential_writer-1")
    n = len(f.ts)
    ctx = Context(f, 0, np.full(n, "interactive", dtype=object), np.full(n, "balanced/ac", dtype=object), P)
    records = []
    for evaluation in Robust(NewGroups(), ewma=False).evaluate(ctx):
        for event in Tracker(P).feed(evaluation):
            if not isinstance(event, Opened):
                continue
            for spec in event.records:
                meta = next(s for s in f.series if s.id == spec.series_id)
                records.append(
                    Record(
                        str(len(records)),
                        meta.signal,
                        meta.entity,
                        event.kind,
                        event.detector,
                        spec.direction,
                        event.started_ms / 1000,
                        value=spec.value,
                    )
                )
    assert any(r.signal == "cgroup.write_bytes_per_s" for r in records)
    assert not engine.diagnose(Evidence(records=tuple(records), since=0, until=80)).harmful()


@pytest.mark.parametrize(
    "phase,expected", [("bulk_sequential_writer-4", True), ("bulk_sequential_writer-1", False)]
)
def test_captured_short_impact_uses_a_stall_budget_not_one_high_sample(phase, expected):
    from gungnir_server.detection.detectors import PressureBursts

    f = captured_frame(phase)
    n = len(f.ts)
    ctx = Context(f, 0, np.full(n, "interactive", dtype=object), np.full(n, "balanced/ac", dtype=object), P)
    found = [
        e
        for ev in PressureBursts(pressure_levels()).evaluate(ctx)
        for e in Tracker(P).feed(ev)
        if isinstance(e, Opened)
    ]
    victim_ids = {s.id for s in f.series if "victim-" in s.entity}
    assert any(r.series_id in victim_ids for e in found for r in e.records) == expected


def test_a_single_short_stall_and_a_long_gap_do_not_manufacture_impact():
    from gungnir_server.detection.detectors import PressureBursts

    for ts, values in [
        (np.arange(20) * 5000, [0] * 5 + [0.9] + [0] * 14),
        (np.array([0, 5000, 100000, 105000]), [0, 0, 0.9, 0]),
    ]:
        f = frame.Frame(
            ts,
            [frame.SeriesMeta(1, "cgroup.io_pressure_some_ratio", "victim.scope")],
            np.array([values], dtype=float),
        )
        ctx = Context(
            f,
            0,
            np.full(len(ts), "interactive", dtype=object),
            np.full(len(ts), "balanced/ac", dtype=object),
            P,
        )
        assert not [
            e
            for ev in PressureBursts(pressure_levels()).evaluate(ctx)
            for e in Tracker(P).feed(ev)
            if isinstance(e, Opened)
        ]


@pytest.mark.parametrize(
    "phase,cause,device_at,device_value,dirty",
    [
        ("bulk_sequential_writer-4", "bulk_sequential_writer", 2.232, 124927268.6488553, None),
        ("writeback_storm-4", "writeback_storm", 1.430, 632944645.0217829, (11.430, 2210754560.0)),
        ("writeback_storm-5", "writeback_storm", 4.477, 2156813276.2265916, (4.477, 1874272256.0)),
    ],
)
def test_writer_activity_and_short_victim_stall_reach_the_real_inference_engine(
    engine, phase, cause, device_at, device_value, dirty
):
    from gungnir_server.detection.detectors import PressureBursts
    from gungnir_server.incidents import harm_of

    f = captured_frame(phase)
    n = len(f.ts)
    ctx = Context(f, 0, np.full(n, "interactive", dtype=object), np.full(n, "balanced/ac", dtype=object), P)
    evidence = []
    for detector in [Robust(NewGroups(), ewma=False), PressureBursts(pressure_levels())]:
        tracker = Tracker(P)
        for evaluation in detector.evaluate(ctx):
            for e in tracker.feed(evaluation):
                if not isinstance(e, Opened):
                    continue
                for spec in e.records:
                    meta = next(s for s in f.series if s.id == spec.series_id)
                    evidence.append(
                        Record(
                            str(len(evidence)),
                            meta.signal,
                            meta.entity,
                            e.kind,
                            e.detector,
                            spec.direction,
                            e.started_ms / 1000,
                            level=e.level,
                            value=spec.value,
                        )
                    )
    evidence.append(
        Record(
            "device",
            "disk.write_bytes_per_s",
            "nvme0n1",
            "anomaly",
            "robust.mad",
            "up",
            device_at,
            value=device_value,
        )
    )
    if dirty is not None:
        evidence.append(
            Record(
                "dirty", "mem.dirty_bytes", "host", "anomaly", "robust.mad", "up", dirty[0], value=dirty[1]
            )
        )
    ev = Evidence(
        records=tuple(evidence),
        values=(Value("disk.write_request_bytes", "nvme0n1", 114304, device_at),),
        since=0,
        until=80,
    )
    d = engine.diagnose(ev)
    assert any(
        h.cause == cause
        and (h.binding.culprit or "").endswith(phase.rsplit("-", 1)[0] + ".scope")
        and "victim-" not in h.binding.culprit
        for h in d.harmful()
    )
    assert harm_of(d, ev)


def test_captured_short_impact_is_persisted_and_opens_an_exact_target_proposal(conn, engine):
    from datetime import timedelta

    from gungnir_server import incidents
    from gungnir_server.detection.detectors import PressureBursts
    from gungnir_server.detection.runner import Runner
    from gungnir_server.telemetry import SeriesIds
    from tests import seed
    from tests.test_incidents import START, record

    host = seed.add_host(conn)
    start = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0) - timedelta(days=1)
    relative = captured_frame("bulk_sequential_writer-4")
    ids = SeriesIds().resolve(conn, host.id, {(s.signal, s.entity) for s in relative.series})
    f = frame.Frame(
        relative.ts + frame.to_ms(start),
        [frame.SeriesMeta(ids[(s.signal, s.entity)], s.signal, s.entity) for s in relative.series],
        relative.values,
    )
    seed.samples(
        conn,
        host,
        [
            (frame.from_ms(int(t)), s.signal, s.entity, float(f.values[i, j]))
            for i, s in enumerate(f.series)
            for j, t in enumerate(f.ts)
            if np.isfinite(f.values[i, j])
        ],
    )
    # The archived device anomaly opened before the cold leaf was recognized.
    offset = (start - START).total_seconds()
    record(
        conn,
        host,
        "disk.write_bytes_per_s",
        "nvme0n1",
        offset + 2.232,
        offset + 67.232,
        context={"disk.write_request_bytes": 114304},
    )
    runner = Runner(conn, host, P, [Robust(NewGroups(), ewma=False), PressureBursts(pressure_levels())])
    runner.step(f, 0)
    manager = incidents.Manager(base.load(), engine)
    manager.step(conn, host, P, start, start + timedelta(seconds=43))
    target = next(s.entity for s in f.series if s.entity.endswith("p4-bulk_sequential_writer.scope"))
    assert (
        conn.execute(
            "SELECT count(*) FROM proposals WHERE target=%s AND state='proposed'", (target,)
        ).fetchone()[0]
        >= 1
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM anomaly_observations o JOIN anomalies a ON a.id=o.anomaly_id"
            " WHERE a.detector='impact.budget'"
        ).fetchone()[0]
        > 0
    )
    manager.step(conn, host, P, start + timedelta(seconds=43), start + timedelta(seconds=80))
    assert not conn.execute(
        "SELECT 1 FROM proposals WHERE target=%s AND state='proposed'", (target,)
    ).fetchone()
