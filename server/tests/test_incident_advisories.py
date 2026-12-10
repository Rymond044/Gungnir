from dataclasses import replace
from datetime import timedelta

from gungnir_server import base, gather, incidents
from gungnir_server.detection.runner import Runner, live_detectors
from gungnir_server.inference import RuleEngine
from tests import seed
from tests.test_incidents import START, P


def test_unexplained_impact_keeps_its_advisory_through_storage_api_and_close(conn, client):
    host = seed.add_host(conn, "unexplained")
    kb = base.load()
    engine = RuleEngine(kb, P)
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), signal, "host", value)
            for t in range(0, 95, 5)
            for signal, value in [
                ("cpu.user_ratio", 0.01),
                ("io.pressure_some_ratio", 0.25 if t < 45 else 0.0),
            ]
        ],
    )
    runner = Runner(conn, host, P, live_detectors(conn, host, P), at=START)
    manager = incidents.Manager(kb, engine)
    runner.run(START + timedelta(seconds=30))
    manager.step(conn, host, P, START, START + timedelta(seconds=30))
    iid = conn.execute("SELECT id FROM incidents WHERE host_id = %s", (host.id,)).fetchone()[0]
    conn.commit()
    url = f"/api/v1/hosts/unexplained/incidents/{iid}"
    opened = client.get(url).json()
    assert opened["hypotheses"] == [] and opened["proposals"] == []
    [advisory] = opened["advisories"]
    assert advisory["resource"] == "disk" and advisory["text"] and advisory["source"]

    runner.run(START + timedelta(seconds=90))
    manager.step(conn, host, P, START + timedelta(seconds=30), START + timedelta(seconds=250))
    conn.commit()
    closed = client.get(url).json()
    assert closed["summary"]["closed_at"] is not None
    assert closed["advisories"] == opened["advisories"]
    # Reading an old incident must not reinterpret it with today's knowledge.
    client.app.state.engine = RuleEngine(replace(kb, policy=replace(kb.policy, advisories=())), P)
    assert client.get(url).json()["advisories"] == opened["advisories"]


def test_harmless_unexplained_activity_opens_no_incident_or_advisory(conn):
    host = seed.add_host(conn, "harmless")
    kb = base.load()
    conn.execute(
        "INSERT INTO collector_states (host_id, collector, state, origin, reported_at)"
        " VALUES (%s, 'journal', 'preferred', 'test journal', %s)",
        (host.id, START),
    )
    seed.samples(
        conn,
        host,
        [
            (START + timedelta(seconds=t), signal, entity, value)
            for t in range(0, 60, 5)
            for signal, entity, value in [
                ("cpu.user_ratio", "host", 0.01),
                ("disk.read_await_ms", "testdisk", 30.0),
                ("disk.read_ops_per_s", "testdisk", 100.0),
                ("cgroup.write_bytes_per_s", "system.slice/quiet.service", 0.0),
                ("cgroup.read_bytes_per_s", "system.slice/quiet.service", 0.0),
            ]
        ],
    )
    until = START + timedelta(seconds=60)
    Runner(conn, host, P, live_detectors(conn, host, P), at=START).run(until)
    engine = RuleEngine(kb, P)
    evidence = gather.evidence(conn, host, kb, START, until)
    diagnosis = engine.diagnose(evidence)
    assert diagnosis.unexplained and not diagnosis.advisories
    incidents.Manager(kb, engine).step(conn, host, P, START, until)
    assert conn.execute("SELECT count(*) FROM incidents WHERE host_id = %s", (host.id,)).fetchone()[0] == 0
