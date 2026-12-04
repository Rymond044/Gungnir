from dataclasses import replace
from datetime import timedelta

import pytest

from gungnir_server import actions, base, gather, incidents, maintenance
from gungnir_server.detection.detectors import Limit, LimitDetector
from gungnir_server.detection.runner import Runner
from gungnir_server.inference import RuleEngine
from gungnir_server.params import Params
from tests import seed
from tests.test_incidents import START, record
from tests.test_inference import READER, WRITER

SIGNAL = "cgroup.mem_pressure_some_ratio"
P = Params()


@pytest.fixture
def leak(conn):
    host = seed.add_host(conn)
    kb = base.load()
    engine = RuleEngine(kb, P)
    record(conn, host, "cgroup.mem_bytes", WRITER, 0, detector="growth")
    # Even the recovered value remains unusual: no anomaly reopens.
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), signal, entity, value)
            for t in range(10, 100, 5)
            for signal, entity, value in [
                ("cpu.user_ratio", "host", 0.01),
                (SIGNAL, READER, 0.061634 if t < 30 else 0.28 if t < 60 else 0.04),
            ]
        ],
    )
    detector = LimitDetector("robust.mad", "anomaly", [Limit(SIGNAL, 0.03, None, "test baseline")])
    runner = Runner(conn, host, P, [detector], at=START + timedelta(seconds=10))
    runner.run(START + timedelta(seconds=100))
    return host, kb, engine


def diagnose(conn, leak, since, until):
    host, kb, engine = leak
    ev = gather.evidence(conn, host, kb, START + timedelta(seconds=since), START + timedelta(seconds=until))
    d = engine.diagnose(ev)
    h = next(h for h in d.hypotheses if h.cause == "memory_leak" and h.binding.culprit == WRITER)
    return ev, d, h


def test_open_anomaly_can_cross_the_impact_level_without_reopening(conn, leak):
    assert not diagnose(conn, leak, 10, 25)[2].harm
    ev, d, h = diagnose(conn, leak, 10, 50)
    assert h.harm
    victim = next(r for r in ev.records if r.signal == SIGNAL)
    assert victim.value == 0.061634
    assert incidents.harm_of(d, ev) == [
        incidents.Harm(
            (START + timedelta(seconds=30)).timestamp(), (START + timedelta(seconds=50)).timestamp()
        )
    ]


def test_recovery_keeps_history_but_not_current_impact(conn, leak):
    assert diagnose(conn, leak, 10, 95)[2].harm
    assert not diagnose(conn, leak, 70, 95)[2].harm


def test_missing_observations_do_not_extend_the_last_impact(conn, leak):
    conn.execute("DELETE FROM anomaly_observations WHERE at >= %s", (START + timedelta(seconds=50),))
    ev, d, h = diagnose(conn, leak, 10, 95)
    assert h.harm
    assert incidents.harm_of(d, ev)[-1].end == (START + timedelta(seconds=50)).timestamp()
    assert not diagnose(conn, leak, 70, 95)[2].harm


def test_proposals_expire_after_relief_while_history_stays_harmful(conn, leak):
    host, kb, engine = leak
    manager = incidents.Manager(kb, engine)
    manager.step(conn, host, P, START + timedelta(seconds=10), START + timedelta(seconds=25))
    assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 0
    manager.step(conn, host, P, START + timedelta(seconds=25), START + timedelta(seconds=50))
    proposal = conn.execute(
        "SELECT id, target FROM proposals WHERE action = 'memory_high' AND state = 'proposed'"
    ).fetchone()
    assert proposal and proposal[1] == WRITER
    manager.step(conn, host, P, START + timedelta(seconds=50), START + timedelta(seconds=95))
    assert (
        conn.execute("SELECT state FROM proposals WHERE id = %s", (proposal[0],)).fetchone()[0] == "expired"
    )
    assert conn.execute("SELECT harm FROM hypotheses WHERE cause = 'memory_leak'").fetchone()[0]


@pytest.mark.parametrize("confirmation_at", [130, 230])
def test_repeated_victim_impact_restores_the_proposal_and_keeps_both_episodes(conn, confirmation_at):
    host = seed.add_host(conn)
    kb = base.load()
    engine = RuleEngine(kb, P)
    record(conn, host, "cgroup.mem_bytes", WRITER, 0, detector="growth")
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), signal, entity, value)
            for t in range(10, 180, 5)
            for signal, entity, value in [
                ("cpu.user_ratio", "host", 0.01),
                (SIGNAL, READER, 0.28 if t < 60 or 100 <= t < 140 else 0.0),
            ]
        ],
    )
    detector = LimitDetector("robust.mad", "anomaly", [Limit(SIGNAL, 0.03, None, "test baseline")])
    runner = Runner(conn, host, P, [detector], at=START + timedelta(seconds=10))
    runner.run(START + timedelta(seconds=130))
    episodes = conn.execute(
        "SELECT id, started_at, ended_at FROM anomalies WHERE observations_tracked ORDER BY started_at"
    ).fetchall()
    assert len(episodes) == 2
    assert episodes[0][2] == START + timedelta(seconds=60)
    assert episodes[1][1] == START + timedelta(seconds=100)
    assert episodes[1][2] is None
    manager = incidents.Manager(kb, engine)
    manager.step(conn, host, P, START + timedelta(seconds=10), START + timedelta(seconds=50))
    proposal = conn.execute(
        "SELECT id, hypothesis_id FROM proposals WHERE action = 'memory_high' AND state = 'proposed'"
    ).fetchone()
    assert proposal
    original = diagnose(conn, (host, kb, engine), 10, 50)[2]
    manager.step(conn, host, P, START + timedelta(seconds=50), START + timedelta(seconds=95))
    assert (
        conn.execute("SELECT state FROM proposals WHERE id = %s", (proposal[0],)).fetchone()[0] == "expired"
    )
    manager.step(conn, host, P, START + timedelta(seconds=95), START + timedelta(seconds=130))
    assert conn.execute(
        "SELECT state, target, hypothesis_id FROM proposals WHERE id = %s", (proposal[0],)
    ).fetchone() == ("proposed", WRITER, proposal[1])
    ev, d, h = diagnose(conn, (host, kb, engine), 10, 130)
    assert h.confidence == original.confidence
    assert h.support == original.support
    assert h.matched_symptoms == original.matched_symptoms
    assert {r.id for r in h.hurt} == {str(r[0]) for r in episodes}
    assert incidents.harm_of(d, ev) == [
        incidents.Harm((START + timedelta(seconds=a)).timestamp(), (START + timedelta(seconds=b)).timestamp())
        for a, b in [(10, 60), (100, 130)]
    ]
    tree = conn.execute("SELECT tree FROM hypotheses WHERE id = %s", (proposal[1],)).fetchone()[0]
    assert {s["evidence"]["id"] for s in tree["symptoms"] if s["impact"] and s["hurting"]} == {
        str(r[0]) for r in episodes
    }
    if confirmation_at == 130:
        assert actions.queue(conn, kb, P, host, proposal[0], "admin", START + timedelta(seconds=130))
    else:
        with pytest.raises(actions.Refused, match="observations are stale"):
            actions.queue(conn, kb, P, host, proposal[0], "admin", START + timedelta(seconds=230))
    runner.run(START + timedelta(seconds=180))
    manager.step(conn, host, P, START + timedelta(seconds=130), START + timedelta(seconds=175))
    assert (
        conn.execute("SELECT state FROM proposals WHERE id = %s", (proposal[0],)).fetchone()[0] == "expired"
    )
    assert conn.execute("SELECT harm FROM hypotheses WHERE id = %s", (proposal[1],)).fetchone()[0]


@pytest.mark.parametrize("now, stale", [(50, False), (95, False), (160, True)])
def test_confirmation_rechecks_observations_even_if_diagnosis_is_behind(conn, leak, now, stale):
    host, kb, engine = leak
    incidents.Manager(kb, engine).step(
        conn, host, P, START + timedelta(seconds=10), START + timedelta(seconds=50)
    )
    (proposal,) = conn.execute("SELECT id FROM proposals WHERE action = 'memory_high'").fetchone()
    if stale:
        conn.execute("DELETE FROM anomaly_observations WHERE at >= %s", (START + timedelta(seconds=50),))
    if now == 50:
        assert actions.queue(conn, kb, P, host, proposal, "admin", START + timedelta(seconds=now))
    else:
        with pytest.raises(actions.Refused, match=r"impact is absent|observations are stale"):
            actions.queue(conn, kb, P, host, proposal, "admin", START + timedelta(seconds=now))


@pytest.mark.parametrize("entity", ["host", WRITER])
def test_current_pressure_does_not_turn_own_waiting_into_impact(conn, leak, entity):
    ev, _d, _h = diagnose(conn, leak, 10, 50)
    signal = "mem.pressure_some_ratio" if entity == "host" else SIGNAL
    records = tuple(replace(r, entity=entity, signal=signal) if r.signal == SIGNAL else r for r in ev.records)
    d = leak[2].diagnose(replace(ev, records=records))
    assert not any(h.harm for h in d.hypotheses if h.cause == "memory_leak")


def test_verification_distinguishes_past_impact_from_relief(conn, leak):
    host, kb, engine = leak
    verifier = actions.Verifier(kb, engine)
    assert f"{SIGNAL}@{READER}" in verifier.hurt(
        conn, host, WRITER, START + timedelta(seconds=30), START + timedelta(seconds=50)
    )
    assert (
        verifier.hurt(conn, host, WRITER, START + timedelta(seconds=70), START + timedelta(seconds=95)) == []
    )


def test_observations_continue_after_restart_without_reopening(conn, leak):
    host, _kb, _engine = leak
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), signal, entity, value)
            for t in (100, 105, 110)
            for signal, entity, value in [("cpu.user_ratio", "host", 0.01), (SIGNAL, READER, 0.28)]
        ],
    )
    runner = Runner.live(conn, host, P)
    assert runner.at == START + timedelta(seconds=100)
    runner.detectors = [LimitDetector("robust.mad", "anomaly", [Limit(SIGNAL, 0.03, None, "test baseline")])]
    runner.run(START + timedelta(seconds=115))
    assert diagnose(conn, leak, 100, 115)[2].harm
    assert conn.execute("SELECT count(*) FROM anomalies WHERE observations_tracked").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM anomaly_observations").fetchone()[0] == 21


def test_observation_retention_preserves_labeled_ranges(conn, leak):
    host, _kb, _engine = leak
    conn.execute(
        "INSERT INTO kept_ranges (host_id, since, until, reason) VALUES (%s,%s,%s,'labeled run')",
        (host.id, START + timedelta(seconds=30), START + timedelta(seconds=50)),
    )
    maintenance.expire(conn, START + timedelta(days=95), maintenance.Report())
    assert conn.execute("SELECT count(*) FROM anomaly_observations").fetchone()[0] == 4
    assert diagnose(conn, leak, 30, 50)[2].harm
