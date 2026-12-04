import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

from gungnir_server.detection.detectors import Context
from gungnir_server.detection.growth import Growth
from gungnir_server.frame import Frame, SeriesMeta
from gungnir_server.params import Params

source = Path(__file__).resolve().parents[2] / "scenarios/leak_plan.py"
spec = importlib.util.spec_from_file_location("leak_plan", source)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)


def memory(available=7200, swap=5000):
    return {"MemTotal": 16000, "MemAvailable": available, "SwapFree": swap}


def test_isolated_budgets_leave_host_and_swap_reserves_without_claiming_acceptance():
    result = planner.plan(memory())
    assert result["snapshot_fit"] and not result["runner_ready"]
    assert result["combined_capacity_margin_mib"] == 640
    times = result["timing_minutes"]
    assert times["capacity_pressure_earliest"] == 256
    assert times["capacity_pressure_latest"] == pytest.approx(277.33)
    assert times["allocation_cap_at"] == 320
    assert result["kind"] == "proposal_only" and result["unproven"]


def test_inadequate_headroom_or_unworkable_growth_budget_refuses_the_plan():
    assert not planner.plan(memory(5000))["snapshot_fit"]
    assert not planner.plan(memory(swap=2000))["snapshot_fit"]
    assert not planner.plan(memory(), rate=30)["snapshot_fit"]
    assert not planner.plan(memory(), cap=4096)["snapshot_fit"]
    with pytest.raises(ValueError):
        planner.plan(memory(), rate=0)


def test_missing_memory_data_is_not_zero_capacity():
    with pytest.raises(ValueError):
        planner.memory_snapshot("MemTotal: 16000000 kB\n")


@pytest.mark.parametrize("offset_minutes", range(60))
def test_default_linear_growth_is_seen_by_real_detector_before_capacity_pressure(offset_minutes):
    # Synthetic numbers only: no process allocation or kernel resource changes.
    # Test every starting minute, including a short first partial hour.
    p = Params()
    elapsed = np.arange(0, 256 * 60, 300)
    ticks = (elapsed + offset_minutes * 60) * 1000
    values = (128 + 6 * elapsed / 60) * 2**20
    f = Frame(ticks.astype(np.int64), [SeriesMeta(1, "cgroup.mem_bytes", "test/leak.scope")], values[None, :])
    ctx = Context(
        f, 0, np.full(ticks.size, "interactive", dtype=object), np.full(ticks.size, "eco/ac", dtype=object), p
    )
    [evaluation] = Growth().evaluate(ctx)
    hits = np.flatnonzero(evaluation.flags)
    assert hits.size
    ready = math.ceil(elapsed[hits[0]] / 60)
    assert ready <= planner.plan(memory())["timing_minutes"]["conservative_growth_ready_by"]
