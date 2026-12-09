"""Causal regressions from the December 6-7 S9 control."""

from dataclasses import replace

import pytest

from gungnir_server import base
from gungnir_server.evidence import Event, Evidence, Record, Value
from gungnir_server.inference import RuleEngine
from gungnir_server.params import Params


@pytest.fixture(scope="module")
def engine():
    return RuleEngine(base.load(), Params())


@pytest.mark.parametrize(
    "kind,expected", [("memcg_oom_kill", True), ("unit_out_of_memory", False), ("oom_kill", False)]
)
def test_short_lived_memcg_oom_is_diagnosed_without_a_polled_group(engine, kind, expected):
    ev = Evidence(events=(Event("kill", kind, 100),), since=99, until=101)
    hs = [h for h in engine.diagnose(ev).harmful() if h.cause == "group_memory_limit"]
    assert bool(hs) == expected
    assert all(h.binding.culprit is None for h in hs)


def test_memcg_oom_does_not_temporarily_name_global_exhaustion(engine):
    ev = Evidence(
        records=(
            Record("oom", "mem.oom_kills", "host", "impact", "impact", "up", 100, level="severe", value=1),
        ),
        events=(Event("kill", "memcg_oom_kill", 99),),
        since=98,
        until=101,
    )
    causes = [h.cause for h in engine.diagnose(ev).harmful()]
    assert "group_memory_limit" in causes
    assert "memory_exhaustion" not in causes


@pytest.mark.parametrize("operation", ["read", "write"])
def test_small_random_io_requires_request_size_in_its_activity_direction(engine, operation):
    other = "write" if operation == "read" else "read"
    records = (
        Record(
            "activity",
            f"cgroup.{operation}_bytes_per_s",
            "app/writer.scope",
            "anomaly",
            "robust.mad",
            "up",
            100,
            value=6e8,
        ),
        Record(
            "ops", f"disk.{operation}_ops_per_s", "nvme0n1", "anomaly", "robust.mad", "up", 100, value=4400
        ),
        Record(
            "victim",
            "cgroup.io_pressure_some_ratio",
            "app/victim.scope",
            "anomaly",
            "robust.mad",
            "up",
            110,
            value=0.28,
        ),
    )
    ev = Evidence(
        records=records,
        values=(
            Value(f"disk.{operation}_request_bytes", "nvme0n1", 126545, 100),
            Value(f"disk.{other}_request_bytes", "nvme0n1", 4192, 100),
        ),
        since=99,
        until=180,
    )
    assert "small_random_io" not in [h.cause for h in engine.diagnose(ev).harmful()]
    small = replace(ev, values=(Value(f"disk.{operation}_request_bytes", "nvme0n1", 4192, 100),))
    assert "small_random_io" in [h.cause for h in engine.diagnose(small).harmful()]


def test_a_memcg_event_does_not_make_another_groups_max_attempt_harmful(engine):
    ev = Evidence(
        records=(
            Record(
                "max", "cgroup.mem_max_events", "unrelated.scope", "anomaly", "threshold", "up", 100, value=1
            ),
        ),
        events=(Event("kill", "memcg_oom_kill", 101),),
        since=99,
        until=500,
    )
    hs = [h for h in engine.diagnose(ev).harmful() if h.cause == "group_memory_limit"]
    assert hs
    for h in hs:
        assert all(
            not isinstance(f.item, Record) or f.item.entity != "unrelated.scope" for f in h.found if f.item
        )
