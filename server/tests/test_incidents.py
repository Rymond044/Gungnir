from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.types.json import Jsonb

from gungnir_server import base, incidents
from gungnir_server.evidence import Evidence, Record
from gungnir_server.incidents import Current, Harm, advance
from gungnir_server.inference import Diagnosis, RuleEngine
from gungnir_server.params import Params
from gungnir_server.telemetry import SeriesIds
from tests import seed
from tests.test_inference import DISK, READER, WRITER

P = Params()
QUIET = P.incident_quiet.total_seconds()


def test_an_incident_opens_on_harm_and_closes_after_the_quiet_period():
    assert advance(None, [], 1000, None, QUIET).incident is None
    step = advance(None, [Harm(100, None)], 200, None, QUIET)
    assert step.opened and step.incident == Current(100, 200) and step.closed_at is None
    # Harm that lasts keeps it open; its end starts the quiet period.
    step = advance(step.incident, [Harm(100, 300)], 400, None, QUIET)
    assert step.incident.last_harm == 300 and step.closed_at is None
    step = advance(step.incident, [Harm(100, 300)], 300 + QUIET, None, QUIET)
    assert step.closed_at == 300 + QUIET


def test_harm_of_the_closed_incident_opens_no_new_one():
    assert advance(None, [Harm(100, 300)], 1000, 300, QUIET).incident is None
    later = advance(None, [Harm(100, 300), Harm(900, 950)], 1000, 300, QUIET)
    assert later.incident == Current(900, 950) and later.opened


def test_harm_that_ended_long_ago_opens_and_closes_in_one_step():
    # Catching up on detection: the whole incident lies inside the step.
    step = advance(None, [Harm(100, 130)], 900, None, QUIET)
    assert step.opened and step.closed_at == 130 + QUIET


def test_open_summary_follows_current_rank_and_closed_summary_preserves_the_peak(conn):
    host = seed.add_host(conn)
    incident_id = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at) VALUES (%s, %s, %s) RETURNING id",
        (host.id, START, START),
    ).fetchone()[0]
    conn.cursor().executemany(
        "INSERT INTO hypotheses (incident_id, cause, culprit, first_seen, last_seen, confidence,"
        " peak_confidence, harm, expected, rank, tree)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, false, %s, '{}')",
        [
            (incident_id, "cpu_hog", WRITER, START, START, 0.65, 0.75, True, 1),
            (incident_id, "bulk_reader", READER, START, START, 0.60, 0.95, True, 2),
            (incident_id, "swap_io", READER, START, START, 0.99, 0.99, True, None),
            (incident_id, "process_churn", WRITER, START, START, 1.0, 1.0, False, 3),
        ],
    )
    current = incidents.open_summary(conn, host)
    assert (current.cause, current.culprit, current.confidence) == ("cpu_hog", WRITER, 0.65)
    assert incidents.one(conn, host, incident_id).summary == current
    assert incidents.summaries(conn, host, START, START + timedelta(hours=1)) == [current]

    conn.execute("UPDATE hypotheses SET rank = NULL WHERE incident_id = %s", (incident_id,))
    unexplained = incidents.open_summary(conn, host)
    assert (unexplained.cause, unexplained.culprit, unexplained.confidence) == (None, None, None)

    conn.execute("UPDATE incidents SET closed_at = %s WHERE id = %s", (START, incident_id))
    historical = incidents.one(conn, host, incident_id).summary
    assert (historical.cause, historical.culprit, historical.confidence) == ("swap_io", READER, 0.99)


# Yesterday: raw samples are kept for a few days around today.
START = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0) - timedelta(days=1)


def record(
    conn,
    host,
    signal,
    entity,
    at_s,
    end_s=None,
    kind="anomaly",
    context=None,
    replay_id=None,
    detector=None,
    direction="up",
):
    ids = SeriesIds().resolve(conn, host.id, {(signal, entity)})
    conn.execute(
        "INSERT INTO anomalies (host_id, series_id, kind, detector, level, started_at, ended_at,"
        " direction, peak_score, baseline, context, replay_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 9, '{}', %s, %s)",
        (
            host.id,
            ids[(signal, entity)],
            kind,
            detector or ("impact" if kind == "impact" else "robust.mad"),
            "noticeable" if kind == "impact" else None,
            START + timedelta(seconds=at_s),
            None if end_s is None else START + timedelta(seconds=end_s),
            direction,
            Jsonb(context) if context else None,
            replay_id,
        ),
    )


def detected_until(conn, host, at_s):
    conn.execute(
        "INSERT INTO detection_state (host_id, at, state) VALUES (%s, %s, '{}')"
        " ON CONFLICT (host_id) DO UPDATE SET at = EXCLUDED.at",
        (host.id, START + timedelta(seconds=at_s)),
    )
    conn.commit()


@pytest.fixture(scope="module")
def manager():
    kb = base.load()
    return incidents.Manager(kb, RuleEngine(kb, P))


def test_a_copy_that_makes_a_reader_wait_gives_an_incident_and_a_proposal(conn, manager):
    host = seed.add_host(conn)
    # The copy wrote 80 MB/s for the last minute.
    seed.samples(
        conn,
        host,
        [(START + timedelta(seconds=s), "cgroup.write_bytes_per_s", WRITER, 80e6) for s in range(60, 180, 5)],
    )
    record(conn, host, "cgroup.write_bytes_per_s", WRITER, 100, 170)
    record(conn, host, "disk.write_bytes_per_s", DISK, 105, 170, context={"disk.write_request_bytes": 131072})
    record(conn, host, "cgroup.io_pressure_some_ratio", READER, 110, 170)
    # A record of the host before the incident and far from it is not its evidence.
    record(conn, host, "cpu.user_ratio", "host", -3000, -2900)
    conn.execute(
        "INSERT INTO incident_state (host_id, at) VALUES (%s, %s)", (host.id, START + timedelta(seconds=60))
    )
    detected_until(conn, host, 180)
    manager(conn, host, P, START)

    [found] = incidents.summaries(conn, host, START - timedelta(hours=1), START + timedelta(hours=1))
    assert found.closed_at is None and found.cause == "bulk_sequential_writer" and found.culprit == WRITER
    assert found.records == 3
    incident = incidents.one(conn, host, found.id)
    top = incident.hypotheses[0]
    assert top.harm and top.rank == 1
    # The writer is the culprit of more than one cause; its writes are limited once,
    # for the best of them.
    [proposal] = [p for p in incident.proposals if p.action == "io_max_wbps"]
    assert proposal.hypothesis_id == top.id and proposal.rank == min(p.rank for p in incident.proposals)
    assert proposal.target == WRITER and proposal.state == "proposed"
    assert proposal.parameter["current"] == 80e6 and proposal.parameter["value"] == 40e6
    assert proposal.risk == "characteristic" and proposal.rollback_after_s == 1800
    assert incidents.open_summary(conn, host).id == found.id

    decided = incidents.decide(conn, host, found.id, proposal.id, "reject", "operator", START)
    assert decided.state == "rejected" and decided.decided_by == "operator"
    with pytest.raises(incidents.Refused):
        incidents.decide(conn, host, found.id, proposal.id, "confirm", "operator", START)

    # Two quiet minutes after the reader stopped waiting it closes.
    detected_until(conn, host, 170 + QUIET + 10)
    manager(conn, host, P, START)
    closed = incidents.one(conn, host, found.id)
    assert closed.summary.closed_at == START + timedelta(seconds=170 + QUIET)
    assert {p.state for p in closed.proposals if p.id != proposal.id} <= {"expired"}
    assert incidents.open_summary(conn, host) is None


def test_a_slice_is_never_the_target_of_an_action(conn, manager):
    host = seed.add_host(conn)
    record(conn, host, "cgroup.write_bytes_per_s", "system.slice", 100, 170)
    record(conn, host, "disk.write_bytes_per_s", DISK, 105, 170, context={"disk.write_request_bytes": 131072})
    record(conn, host, "cgroup.io_pressure_some_ratio", READER, 110, 170)
    detected_until(conn, host, 180)
    conn.execute("UPDATE incident_state SET at = %s", (START,))
    manager(conn, host, P, START)
    [found] = incidents.summaries(conn, host, START - timedelta(hours=1), START + timedelta(hours=1))
    assert found.culprit == "system.slice"
    assert incidents.one(conn, host, found.id).proposals == []


def test_activity_that_hurt_nobody_opens_no_incident(conn, manager):
    host = seed.add_host(conn)
    record(conn, host, "cgroup.write_bytes_per_s", WRITER, 100, 170)
    record(conn, host, "disk.write_bytes_per_s", DISK, 105, 170, context={"disk.write_request_bytes": 131072})
    detected_until(conn, host, 400)
    manager(conn, host, P, START)
    assert incidents.summaries(conn, host, START - timedelta(hours=1), START + timedelta(hours=1)) == []


def test_a_parameter_is_taken_while_the_culprit_was_active_and_is_never_zero(conn):
    host = seed.add_host(conn)
    # Wrote 60 MB/s from 100 s to 160 s, then nothing (a sparse group sends no zeros).
    signal = "cgroup.write_bytes_per_s"
    wrote = [(START + timedelta(seconds=s), signal, WRITER, 60e6) for s in range(100, 160, 5)]
    seed.samples(conn, host, wrote)
    active = (START + timedelta(seconds=100), START + timedelta(seconds=160))
    assert incidents.consumption(conn, host, P, WRITER, "cgroup.write_bytes_per_s", active) == 60e6
    # Long after it stopped there is nothing to take a share of.
    later = (START + timedelta(seconds=600), START + timedelta(seconds=700))
    assert incidents.consumption(conn, host, P, WRITER, "cgroup.write_bytes_per_s", later) is None


def test_a_replay_has_incidents_of_its_own_records_only(conn, manager):
    host = seed.add_host(conn)
    (replay_id,) = conn.execute(
        "INSERT INTO replays (host_id, variant, since, until, params) VALUES (%s, 'live', %s, %s, '{}')"
        " RETURNING id",
        (host.id, START, START + timedelta(minutes=10)),
    ).fetchone()
    for at, end, signal, entity, extra in (
        (100, 170, "cgroup.write_bytes_per_s", WRITER, None),
        (105, 170, "disk.write_bytes_per_s", DISK, {"disk.write_request_bytes": 131072}),
        (110, 170, "cgroup.io_pressure_some_ratio", READER, None),
    ):
        record(conn, host, signal, entity, at, end, context=extra, replay_id=replay_id)
    # A live record of the same time is not the replay's evidence.
    record(conn, host, "cgroup.io_pressure_some_ratio", READER, 400, 450, kind="impact")
    conn.commit()
    assert manager.replay(conn, host, P, replay_id, START, START + timedelta(minutes=10)) == 1
    [(opened, closed, cause)] = conn.execute(
        "SELECT i.opened_at, i.closed_at, h.cause FROM incidents i JOIN hypotheses h ON h.incident_id = i.id"
        " WHERE i.replay_id = %s AND h.rank = 1",
        (replay_id,),
    ).fetchall()
    assert opened == START + timedelta(seconds=110) and closed == START + timedelta(seconds=170 + QUIET)
    assert cause == "bulk_sequential_writer"
    assert incidents.summaries(conn, host, START, START + timedelta(hours=1)) == []
    # Replaying again replaces its incidents.
    assert manager.replay(conn, host, P, replay_id, START, START + timedelta(minutes=10)) == 1


def test_the_hosts_own_pressure_beside_a_culprit_is_not_harm(conn, manager):
    host = seed.add_host(conn)
    # A fork storm: the host waits for CPU, but only the storm's own threads do.
    record(conn, host, "cgroup.cpu_cores", WRITER, 100, 170)
    record(conn, host, "cpu.idle_ratio", "host", 102, 170, direction="down")
    record(conn, host, "cpu.pressure_some_ratio", "host", 105, 170, kind="impact")
    # Its group waits for what it overloads, from the moment it starts.
    record(conn, host, "cgroup.cpu_pressure_some_ratio", WRITER, 105, 170, kind="impact")
    detected_until(conn, host, 400)
    manager(conn, host, P, START)
    assert incidents.summaries(conn, host, START - timedelta(hours=1), START + timedelta(hours=1)) == []
    # Another program waiting in its own group is.
    record(conn, host, "cgroup.cpu_pressure_some_ratio", READER, 110, 170, kind="impact")
    conn.execute("UPDATE incident_state SET at = %s WHERE host_id = %s", (START, host.id))
    manager(conn, host, P, START)
    [found] = incidents.summaries(conn, host, START - timedelta(hours=1), START + timedelta(hours=1))
    assert found.cause == "cpu_hog" and found.culprit == WRITER


def limit_hypotheses(manager, pressure_a, pressure_b):
    groups = ("system.slice/aaa.service", "system.slice/zzz.service")
    records = tuple(
        Record(f"{signal}@{group}", signal, group, "anomaly", "threshold", "up", at, value=value)
        for group, pressure in zip(groups, (pressure_a, pressure_b), strict=True)
        for signal, at, value in (
            ("cgroup.mem_max_events", 100.0, 1.0),
            ("cgroup.mem_pressure_some_ratio", 110.0, pressure),
        )
    )
    diagnosis = manager.engine.diagnose(Evidence(records=records, since=100.0, until=400.0))
    return tuple(h for h in diagnosis.hypotheses if h.cause == "group_memory_limit")


def test_stored_limit_explanation_keeps_the_subject_that_was_hurt(conn, manager):
    host = seed.add_host(conn)
    incident_id = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at) VALUES (%s, %s, %s) RETURNING id",
        (host.id, START, START),
    ).fetchone()[0]
    hypotheses = limit_hypotheses(manager, 0.001, 0.20)
    assert len(hypotheses) == 2 and not hypotheses[0].harm and hypotheses[1].harm
    manager._hypotheses(conn, incident_id, Diagnosis(hypotheses, (), (), ()), START)
    [(cause, culprit, device, filesystem, harm, tree)] = conn.execute(
        "SELECT cause, culprit, device, filesystem, harm, tree FROM hypotheses WHERE incident_id = %s",
        (incident_id,),
    ).fetchall()
    # Keep the existing unbound storage key, using the actually harmful subject as its explanation.
    assert (cause, culprit, device, filesystem) == ("group_memory_limit", "", "", "")
    assert harm and tree["harm"]
    leading = next(symptom for symptom in tree["symptoms"] if symptom["leading"])
    assert leading["evidence"]["entity"] == "system.slice/zzz.service"
    assert incidents.open_summary(conn, host).cause == "group_memory_limit"


@pytest.mark.parametrize(
    ("harms", "expected_subject"),
    [
        ((False, True), "system.slice/zzz.service"),
        ((True, True), "system.slice/aaa.service"),
        ((False, False), "system.slice/aaa.service"),
    ],
)
def test_storage_prefers_harm_but_preserves_ranking_within_each_outcome(
    conn, manager, harms, expected_subject
):
    host = seed.add_host(conn)
    incident_id = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at) VALUES (%s, %s, %s) RETURNING id",
        (host.id, START, START),
    ).fetchone()[0]
    first, second = limit_hypotheses(manager, 0.20 if harms[0] else 0.001, 0.20 if harms[1] else 0.001)
    assert (first.harm, second.harm) == harms
    hypotheses = (replace(first, confidence=0.95), replace(second, confidence=0.75))
    manager._hypotheses(conn, incident_id, Diagnosis(hypotheses, (), (), ()), START)
    [(tree,)] = conn.execute("SELECT tree FROM hypotheses WHERE incident_id = %s", (incident_id,)).fetchall()
    leading = next(symptom for symptom in tree["symptoms"] if symptom["leading"])
    assert leading["evidence"]["entity"] == expected_subject


def test_storage_ranks_the_selected_harmful_representatives_in_diagnosis_order(conn, manager):
    host = seed.add_host(conn)
    incident_id = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at) VALUES (%s, %s, %s) RETURNING id",
        (host.id, START, START),
    ).fetchone()[0]
    harmless, harmful = limit_hypotheses(manager, 0.001, 0.20)
    quota = manager.engine.diagnose(
        Evidence(
            records=(
                Record(
                    "quota",
                    "cgroup.throttled_ratio",
                    WRITER,
                    "anomaly",
                    "robust.mad",
                    "up",
                    100.0,
                    value=0.20,
                ),
                Record(
                    "wait",
                    "cgroup.cpu_pressure_some_ratio",
                    WRITER,
                    "anomaly",
                    "robust.mad",
                    "up",
                    110.0,
                    value=0.20,
                ),
            ),
            since=100.0,
            until=400.0,
        )
    )
    [other_harmful] = [h for h in quota.hypotheses if h.cause == "cpu_quota_throttling"]
    assert other_harmful.harm
    diagnosis = Diagnosis(
        (
            replace(harmless, confidence=0.95),
            replace(other_harmful, confidence=0.90),
            replace(harmful, confidence=0.75),
        ),
        (),
        (),
        (),
    )
    manager._hypotheses(conn, incident_id, diagnosis, START)
    rows = conn.execute(
        "SELECT cause, confidence, harm FROM hypotheses WHERE incident_id = %s ORDER BY rank", (incident_id,)
    ).fetchall()
    assert rows == [("cpu_quota_throttling", 0.90, True), ("group_memory_limit", 0.75, True)]
