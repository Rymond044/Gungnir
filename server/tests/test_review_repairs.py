"""Regressions for the whole-system review; only the isolated test database."""

from datetime import timedelta

import psycopg
import pytest

from gungnir_server import actions, anomalies, base, baselines, incidents, labels
from gungnir_server.inference import RuleEngine
from gungnir_server.ingest import ActionEntry
from tests import seed
from tests.test_actions import applied, copy_incident
from tests.test_incidents import START, P, detected_until
from tests.test_inference import READER


@pytest.fixture
def setup_case(conn):
    kb = base.load()
    engine = RuleEngine(kb, P)
    host, iid, proposal = copy_incident(conn, kb, engine)
    incidents.decide(conn, host, iid, proposal.id, "confirm", "admin", START)
    aid = actions.queue(conn, kb, P, host, proposal.id, "admin", START)
    return kb, engine, host, iid, aid


def test_late_keep_ack_cannot_clear_a_newer_rollback(conn, setup_case):
    _kb, _engine, host, _iid, aid = setup_case
    applied(conn, host, aid, 160)
    conn.execute("UPDATE actions SET outcome = 'worked' WHERE id = %s", (aid,))
    actions.ask(conn, host, aid, "keep", "admin", START)
    actions.ask(conn, host, aid, "revert", "admin", START)
    actions.record(conn, host, [ActionEntry(seq=2, id=aid, at=0, event="kept")])
    assert actions.one(conn, host, aid).asked == "revert"
    assert actions.commands(conn, host, START)[0]["op"] == "revert"


def test_cancelled_queued_action_is_not_sent_as_apply(conn, setup_case):
    _kb, _engine, host, _iid, aid = setup_case
    actions.ask(conn, host, aid, "revert", "admin", START)
    assert actions.commands(conn, host, START)[0]["op"] == "revert"
    applied(conn, host, aid, 160)
    assert actions.commands(conn, host, START)[0]["op"] == "revert"
    actions.record(conn, host, [ActionEntry(seq=2, id=aid, at=0, event="reverted")])
    assert actions.one(conn, host, aid).state == "reverted"


def test_admission_is_serialized_until_acknowledgement(conn, setup_case, database_url):
    kb, _engine, host, _iid, aid = setup_case
    conn.commit()
    with psycopg.connect(database_url) as other, pytest.raises(actions.Refused, match="must finish"):
        actions.queue(other, kb, P, host, actions.one(conn, host, aid).proposal_id, "admin", START)
    conn.rollback()


def test_missing_victim_data_cannot_be_verified_as_relief(conn, setup_case):
    kb, engine, host, _iid, aid = setup_case
    applied(conn, host, aid, 160)
    conn.execute(
        "DELETE FROM samples r USING series s WHERE r.series_id = s.id AND s.entity = %s AND r.ts >= %s",
        (READER, START + timedelta(seconds=170)),
    )
    detected_until(conn, host, 300)
    actions.Verifier(kb, engine)(conn, host, P, START)
    found = actions.one(conn, host, aid)
    assert found.outcome == "insufficient_data" and found.asked == "revert"


def test_closed_incident_cannot_confirm_a_proposal(conn):
    kb = base.load()
    engine = RuleEngine(kb, P)
    host, iid, proposal = copy_incident(conn, kb, engine)
    conn.execute("UPDATE incidents SET closed_at = last_harm_at WHERE id = %s", (iid,))
    with pytest.raises(incidents.Refused):
        incidents.decide(conn, host, iid, proposal.id, "confirm", "admin", START)


def test_incident_evidence_survives_more_than_one_association(conn, setup_case):
    _kb, _engine, host, iid, _aid = setup_case
    rid = conn.execute(
        "SELECT record_id FROM incident_records WHERE incident_id = %s LIMIT 1", (iid,)
    ).fetchone()[0]
    conn.execute("UPDATE incidents SET closed_at = last_harm_at WHERE id = %s", (iid,))
    second = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at) VALUES (%s,%s,%s) RETURNING id",
        (host.id, START, START),
    ).fetchone()[0]
    conn.execute("INSERT INTO incident_records VALUES (%s, %s, true)", (second, rid))
    assert anomalies.record(conn, host, rid).related_incidents == [iid, second]
    assert (
        conn.execute("SELECT count(*) FROM kept_ranges WHERE reason = %s", (f"incident {iid}",)).fetchone()[0]
        == 1
    )


def test_rebuilding_an_hour_invalidates_independent_books(conn):
    host = seed.add_host(conn)
    hour = START.replace(minute=0)
    seed.samples(conn, host, [(t, "cpu.user_ratio", "host", 0.2) for t in seed.ticks(hour, 12)])
    conn.execute(
        "INSERT INTO facts (host_id, ts, name, entity, value) VALUES (%s,%s,'workload.class','host','idle')",
        (host.id, hour),
    )
    baselines.build_hour(conn, host, hour, P)
    a, b = baselines.Book(conn, host, P), baselines.Book(conn, host, P)
    version = hour + timedelta(hours=1)
    a.at(version)
    b.at(version)
    old = a.revision
    seed.samples(
        conn, host, [(t, "cpu.user_ratio", "host", 0.9) for t in seed.ticks(hour + timedelta(minutes=10), 12)]
    )
    baselines.build_hour(conn, host, hour, P)
    a.at(version)
    b.at(version)
    assert a.revision > old and a.revision == b.revision
    assert a.collected == b.collected and a.collected != {}


def test_late_or_moved_labels_rewind_the_original_hour(conn):
    host = seed.add_host(conn)
    hour = START.replace(minute=0)
    conn.execute("INSERT INTO histogram_state VALUES (%s, %s)", (host.id, hour + timedelta(hours=3)))
    phase = labels.PhaseLabel(
        run="review",
        kind="test",
        phase="load",
        start_ms=int(hour.timestamp() * 1000),
        end_ms=int((hour + timedelta(minutes=1)).timestamp() * 1000),
    )
    labels.import_phases(conn, host, [phase], P.label_tail)
    assert (
        conn.execute("SELECT next_hour FROM histogram_state WHERE host_id = %s", (host.id,)).fetchone()[0]
        == hour
    )


def test_control_channel_authenticates_and_acknowledges_without_telemetry(client, token, pool):
    kb = base.load()
    engine = RuleEngine(kb, P)
    with pool.connection() as conn:
        host = seed.hosts.by_name(conn, "laptop")
        host, iid, proposal = copy_incident(conn, kb, engine, host)
    confirmed = client.post(
        f"/api/v1/hosts/laptop/incidents/{iid}/proposals/{proposal.id}", json={"decision": "confirm"}
    )
    assert confirmed.status_code == 200
    aid = confirmed.json()["action_id"]
    assert client.get("/api/v1/control/commands?wait=0").status_code == 401
    headers = {"Authorization": f"Bearer {token}"}
    commands = client.get("/api/v1/control/commands?wait=0", headers=headers)
    assert commands.status_code == 200 and commands.json()["commands"][0]["id"] == aid
    assert (
        client.post(
            "/api/v1/control/results",
            headers=headers,
            json=[{"seq": 1, "id": aid, "at": int(START.timestamp() * 1000), "event": "applied"}],
        ).status_code
        == 200
    )
    assert client.get(f"/api/v1/hosts/laptop/actions/{aid}").json()["state"] == "applied"
    evidence = client.get(f"/api/v1/hosts/laptop/incidents/{iid}/records?limit=1").json()
    assert evidence["total"] == 3 and len(evidence["rows"]) == 1
    assert (
        client.get(f"/api/v1/hosts/laptop/incidents/{iid}/records?offset=1&limit=1").json()["rows"][0]["id"]
        != evidence["rows"][0]["id"]
    )


def test_empty_frames_close_stale_records_at_the_last_observation(conn):
    from gungnir_server.detection.runner import Runner

    conn.autocommit = True
    host = seed.add_host(conn)
    start = START
    seed.samples(conn, host, [(t, "mem.pressure_full_ratio", "host", 0.7) for t in seed.ticks(start, 12)])
    runner = Runner.live(conn, host, P)
    runner.at = start
    runner.run(start + timedelta(seconds=60))
    assert conn.execute("SELECT count(*) FROM anomalies WHERE ended_at IS NULL").fetchone()[0] > 0
    runner.run(start + timedelta(minutes=10))
    ended, observed = conn.execute(
        "SELECT ended_at, observed_until FROM anomalies ORDER BY id LIMIT 1"
    ).fetchone()
    assert ended <= start + timedelta(seconds=60) and observed <= start + timedelta(seconds=60)


def test_long_cgroup_path_does_not_reject_other_samples():
    from gungnir_server.ingest import Batch
    from tests.test_wire_format import batch, sample

    path = "/".join(["long-unit.scope"] * 40)
    parsed = Batch.model_validate(batch(samples=[sample(), sample(entity=path)]))
    assert len(parsed.samples) == 2 and parsed.samples[1].entity == path


def test_incident_retention_keeps_samples_and_process_context(conn):
    from datetime import UTC, datetime

    from gungnir_server import maintenance, telemetry

    now = datetime.now(UTC)
    old = now - timedelta(days=5)
    maintenance.ensure_partitions(conn, old)
    host = seed.add_host(conn)
    seed.samples(conn, host, [(old, "cpu.user_ratio", "host", 0.5)])
    seed.processes(conn, host, [(old, "test-worker", 1.0, "test.service")])
    iid = conn.execute(
        "INSERT INTO incidents (host_id, opened_at, last_harm_at, closed_at)"
        " VALUES (%s,%s,%s,%s) RETURNING id",
        (host.id, old, old, old),
    ).fetchone()[0]
    incidents.Manager._retain(conn, host, iid, old - timedelta(minutes=1), old + timedelta(minutes=1))
    maintenance.expire(conn, now, maintenance.Report())
    assert conn.execute("SELECT count(*) FROM samples_kept").fetchone()[0] == 1
    assert telemetry.processes_at(conn, host, old)[0].comm == "test-worker"


def test_two_simultaneous_confirmations_admit_one_action(conn, setup_case, database_url):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    kb, _engine, host, _iid, aid = setup_case
    first = actions.one(conn, host, aid).proposal_id
    conn.execute("DELETE FROM actions WHERE id = %s", (aid,))
    second = conn.execute(
        "INSERT INTO proposals (incident_id,hypothesis_id,action,target,parameter,effectiveness,risk,"
        " side_effects,rollback_after,source,rank,created_at)"
        " SELECT incident_id,hypothesis_id,action,target || '/other.scope',parameter,effectiveness,risk,"
        " side_effects,rollback_after,source,rank,created_at FROM proposals WHERE id = %s RETURNING id",
        (first,),
    ).fetchone()[0]
    conn.commit()
    barrier = Barrier(2)

    def confirm(proposal):
        with psycopg.connect(database_url) as other:
            barrier.wait(timeout=5)
            try:
                return actions.queue(other, kb, P, host, proposal, "admin", START)
            except actions.Refused:
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(confirm, [first, second]))
    assert sum(value is not None for value in results) == 1
    assert conn.execute("SELECT count(*) FROM actions").fetchone()[0] == 1


def test_authenticated_post_cannot_execute_replay_proposal(client, token, pool):
    kb = base.load()
    engine = RuleEngine(kb, P)
    with pool.connection() as conn:
        host = seed.hosts.by_name(conn, "laptop")
        host, iid, proposal = copy_incident(conn, kb, engine, host)
        replay = conn.execute(
            "INSERT INTO replays (host_id,variant,since,until,params) VALUES (%s,'live',%s,%s,'{}')"
            " RETURNING id",
            (host.id, START, START + timedelta(minutes=10)),
        ).fetchone()[0]
        conn.execute("UPDATE incidents SET replay_id = %s WHERE id = %s", (replay, iid))
    response = client.post(
        f"/api/v1/hosts/laptop/incidents/{iid}/proposals/{proposal.id}", json={"decision": "confirm"}
    )
    assert response.status_code == 409
    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM actions").fetchone()[0] == 0
        assert actions.commands(conn, host, START) == []
