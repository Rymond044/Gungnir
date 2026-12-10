from datetime import timedelta

import pytest

from gungnir_server.detection.runner import Runner
from tests import seed
from tests.test_incidents import START, P


def pressure_host(conn, name, seconds):
    host = seed.add_host(conn, name)
    seed.samples(
        conn,
        host,
        [(START + timedelta(seconds=t), "io.pressure_some_ratio", "host", 0.25) for t in seconds],
    )
    runner = Runner.live(conn, host, P)
    runner.at = START
    return host, runner


def impact_rows(conn, host):
    return conn.execute(
        "SELECT started_at, ended_at FROM anomalies WHERE host_id = %s AND detector = 'impact'"
        " ORDER BY started_at",
        (host.id,),
    ).fetchall()


@pytest.mark.parametrize("cadence", [1, 2, 5, 7])
def test_processing_cadence_does_not_change_the_same_observed_samples(conn, cadence):
    whole, batch = pressure_host(conn, "whole", range(0, 65, 5))
    stepped, streaming = pressure_host(conn, "stepped", range(0, 65, 5))
    batch.run(START + timedelta(seconds=61))
    for t in range(1, 62, cadence):
        streaming.run(START + timedelta(seconds=t))
    streaming.run(START + timedelta(seconds=61))
    assert impact_rows(conn, whole) == [(START, None)]
    assert impact_rows(conn, stepped) == impact_rows(conn, whole)


def test_pending_hits_survive_empty_wakes_and_saved_state_restart(conn):
    host, runner = pressure_host(conn, "restart", [0, 5, 10])
    for t in range(1, 10):
        runner.run(START + timedelta(seconds=t))
    assert impact_rows(conn, host) == []
    restored = Runner.live(conn, host, P)
    restored.run(START + timedelta(seconds=11))
    assert impact_rows(conn, host) == [(START, None)]


def test_an_open_record_survives_short_empty_wakes_but_a_real_stale_gap_closes_it(conn):
    host, runner = pressure_host(conn, "stale-open", [0, 5, 10])
    runner.run(START + timedelta(seconds=11))
    for t in range(12, 31):
        runner.run(START + timedelta(seconds=t))
    assert impact_rows(conn, host) == [(START, None)]
    restored = Runner.live(conn, host, P)
    restored.run(START + timedelta(seconds=10 + P.stale_after * P.step_s + 1))
    assert impact_rows(conn, host) == [(START, START + timedelta(seconds=15))]


def test_a_stale_pending_streak_is_not_joined_to_later_samples(conn):
    later = 5 + int(P.stale_after * P.step_s) + 10
    host, runner = pressure_host(conn, "stale-pending", [0, 5, later, later + 5, later + 10])
    runner.run(START + timedelta(seconds=6))
    runner.run(START + timedelta(seconds=later - 1))
    restored = Runner.live(conn, host, P)
    restored.run(START + timedelta(seconds=later + 11))
    assert impact_rows(conn, host) == [(START + timedelta(seconds=later), None)]
