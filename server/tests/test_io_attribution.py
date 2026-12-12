"""Captured replay-103 attribution failures and adjacent ambiguity controls."""

import json
from dataclasses import fields, replace
from pathlib import Path

import pytest

from gungnir_server import base
from gungnir_server.comparison import Suspect, Window, rank_causes
from gungnir_server.evidence import Event, Evidence, Pressure, Record, SeenProcess, Value
from gungnir_server.inference import RuleEngine, _culprit_score
from gungnir_server.params import Params

CAPTURE = json.loads((Path(__file__).parent / "fixtures/s9-culprit-pairs.json").read_text())


def captured_evidence(case):
    groups = {c: [] for c in (Record, Value, Event, SeenProcess)}
    for item in case["items"]:
        cls = {"record": Record, "value": Value, "event": Event, "process": SeenProcess}[item["type"]]
        kw = {k: v for k, v in item.items() if k in {f.name for f in fields(cls)}}
        if cls is SeenProcess:
            kw.setdefault("group", None)
        if kw.get("pressure"):
            kw["pressure"] = Pressure(
                **{**kw["pressure"], "intervals": tuple(tuple(v) for v in kw["pressure"]["intervals"])}
            )
        groups[cls].append(cls(**kw))
    return Evidence(
        records=tuple(groups[Record]),
        values=tuple(groups[Value]),
        events=tuple(groups[Event]),
        processes=tuple(groups[SeenProcess]),
        since=case["since"],
        until=max(r.end or r.start for r in groups[Record]) + 1,
    )


@pytest.fixture(scope="module")
def engine():
    return RuleEngine(base.load(), Params())


@pytest.mark.parametrize("case", CAPTURE["cases"], ids=lambda c: c["expected"].rsplit("/", 1)[-1])
def test_captured_io_culprit_uses_resource_activity_instead_of_relative_outlier_score(engine, case):
    diagnosis = engine.diagnose(captured_evidence(case))
    candidates = [h for h in diagnosis.hypotheses if h.cause == case["cause"]]
    assert candidates[0].binding.culprit == case["expected"]
    # Concurrent alternatives remain available, including the database victim.
    assert len({h.binding.culprit for h in candidates}) >= 2


def test_missing_io_context_does_not_fall_back_to_outlier_score(engine):
    case = CAPTURE["cases"][0]
    ev = captured_evidence(case)
    ev = replace(ev, records=tuple(replace(r, io_activity=None) for r in ev.records))
    candidates = [h for h in engine.diagnose(ev).hypotheses if h.cause == case["cause"]]
    assert candidates and all(_culprit_score(h) == 0 for h in candidates)


def test_expired_io_activity_does_not_rank_as_current_contribution(engine):
    case = CAPTURE["cases"][0]
    candidates = [h for h in engine.diagnose(captured_evidence(case)).hypotheses if h.cause == case["cause"]]
    old = next(h for h in candidates if h.binding.culprit == "system.slice")
    assert _culprit_score(old) == 0


def test_equal_confidence_scoring_follows_saved_rank_independently_of_input_order():
    window = Window("phase", 100, 200, True, "bulk_reader", "reader.scope")
    a = Suspect(1, "bulk_reader", "system.slice", 110, 150, 0.9, rank=2)
    b = Suspect(1, "bulk_reader", "reader.scope", 110, 150, 0.9, rank=1)
    assert rank_causes(window, {1}, [a, b], 0) == [b]
    assert rank_causes(window, {1}, [b, a], 0) == [b]


def test_equal_io_activity_retains_ambiguous_candidates(engine):
    case = CAPTURE["cases"][1]
    ev = captured_evidence(case)
    ev = replace(
        ev,
        records=tuple(
            replace(r, io_activity=1_000_000) if r.io_activity is not None else r for r in ev.records
        ),
    )
    candidates = [h for h in engine.diagnose(ev).hypotheses if h.cause == case["cause"]]
    assert len({h.binding.culprit for h in candidates}) == 2
    assert all(h.culprit_ambiguous for h in candidates)


def test_detection_context_is_clock_bounded_and_reaches_gather(conn):
    from datetime import timedelta

    from gungnir_server import frame, gather
    from gungnir_server.detection.runner import CONTEXT_SQL
    from tests import seed
    from tests.test_incidents import START, record

    host = seed.add_host(conn)
    group = "app.slice/writer.scope"
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), "cgroup.write_bytes_per_s", group, v)
            for t, v in [(10, 100), (15, 300), (20, 500), (22, 900), (30, 1_000_000)]
        ],
    )
    record(conn, host, "cgroup.write_bytes_per_s", group, 10, 25)
    [(rid,)] = conn.execute("SELECT id FROM anomalies").fetchall()
    conn.execute(
        CONTEXT_SQL,
        {
            "signals": list(frame.CONTEXT_SIGNALS),
            "io_signals": ["cgroup.write_bytes_per_s"],
            "ids": [rid],
            "until": START + timedelta(seconds=20),
        },
    )
    ev = gather.evidence(conn, host, base.load(), START, START + timedelta(seconds=40))
    assert ev.records[0].io_activity == 300
    # A closed interval cannot borrow a later burst.
    conn.execute(
        CONTEXT_SQL,
        {
            "signals": list(frame.CONTEXT_SIGNALS),
            "io_signals": ["cgroup.write_bytes_per_s"],
            "ids": [rid],
            "until": START + timedelta(seconds=40),
        },
    )
    after = gather.evidence(conn, host, base.load(), START, START + timedelta(seconds=40))
    assert after.records[0].io_activity == 400


def test_read_and_write_candidates_do_not_exchange_rank_slots(engine):
    from gungnir_server.inference import _rank_io_culprits

    case = CAPTURE["cases"][1]
    candidates = [h for h in engine.diagnose(captured_evidence(case)).hypotheses if h.cause == case["cause"]]
    a, b = candidates[:2]
    a = replace(
        a,
        found=tuple(
            replace(f, item=replace(f.item, signal="cgroup.read_bytes_per_s"))
            if isinstance(f.item, Record) and f.symptom.role == "culprit"
            else f
            for f in a.found
        ),
    )
    assert _rank_io_culprits([b, a]) == [b, a]
