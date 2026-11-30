from datetime import timedelta

from gungnir_server import base, hosts
from gungnir_server.inference import RuleEngine
from tests.test_actions import copy_incident
from tests.test_incidents import START, P, record


def test_counted_records_are_disjoint_clamped_filtered_and_backward_compatible(client, token, pool):
    with pool.connection() as conn:
        host = hosts.by_name(conn, "laptop")
        for i in range(65):
            record(
                conn,
                host,
                "cgroup.cpu_cores",
                f"test-{i}.scope",
                0,
                60,
                kind="impact" if i % 2 else "anomaly",
            )
    root = "/api/v1/hosts/laptop/anomalies"
    args = {
        "since": START.isoformat(),
        "until": (START + timedelta(hours=1)).isoformat(),
        "paginated": True,
        "limit": 25,
    }
    a = client.get(root, params=args).json()
    b = client.get(root, params=args | {"offset": 25}).json()
    assert a["total"] == b["total"] == 65 and len(a["rows"]) == len(b["rows"]) == 25
    assert not {r["id"] for r in a["rows"]} & {r["id"] for r in b["rows"]}
    last = client.get(root, params=args | {"offset": 10000}).json()
    assert last["offset"] == 50 and len(last["rows"]) == 15
    filtered = client.get(root, params=args | {"kind": "impact"}).json()
    assert filtered["total"] == 32
    assert isinstance(
        client.get(root, params={k: v for k, v in args.items() if k != "paginated"}).json(), list
    )


def test_incidents_and_actions_report_exact_totals(client, token, pool):
    with pool.connection() as conn:
        host = hosts.by_name(conn, "laptop")
        kb = base.load()
        copy_incident(conn, kb, RuleEngine(kb, P), host)
    args = {
        "since": START.isoformat(),
        "until": (START + timedelta(hours=1)).isoformat(),
        "paginated": True,
        "offset": 9999,
        "limit": 10,
    }
    incidents = client.get("/api/v1/hosts/laptop/incidents", params=args).json()
    assert incidents["total"] == 1 and incidents["offset"] == 0 and len(incidents["rows"]) == 1
    actions = client.get("/api/v1/hosts/laptop/actions", params=args).json()
    assert actions == {"rows": [], "total": 0, "offset": 0, "limit": 10}
