from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np

from gungnir_server import baselines
from gungnir_server.detection import forest
from gungnir_server.detection.detectors import (
    BookBaselines,
    Cold,
    Context,
    Limit,
    LimitDetector,
    Robust,
    available_cold,
    ewma,
    group_cold,
    pressure_levels,
)
from gungnir_server.detection.records import Tracker
from gungnir_server.frame import Frame, SeriesMeta, is_group
from gungnir_server.params import Params

P = Params()


class Fixed:
    def __init__(self, table, cold=None):
        self.table, self.cold_limits = table, cold or {}

    def lookup(self, meta, cls, power):
        found = self.table.get((meta.signal, cls))
        return None if found is None else (*found, {"basis": "baseline"})

    def cold(self, meta, ctx):
        limit = self.cold_limits.get(meta.signal)
        return None if limit is None else Cold(limit, {"basis": "calibration"})


class GroupsOnly(Fixed):
    """No baselines at all: every group is new."""

    def __init__(self, capacity=None, pressure=None):
        super().__init__({})
        self.capacity, self.pressure = capacity or {}, pressure or {}

    def cold(self, meta, ctx):
        if meta.signal == "mem.available_bytes":
            return available_cold(ctx)
        return group_cold(meta, ctx, self.capacity, self.pressure) if is_group(meta.signal) else None


def make_frame(rows: dict[str, np.ndarray], entities: dict[str, str] | None = None) -> Frame:
    n = len(next(iter(rows.values())))
    entities = entities or {}
    series = [SeriesMeta(i + 1, s, entities.get(s, "host")) for i, s in enumerate(rows)]
    return Frame(np.arange(n, dtype=np.int64) * 5000, series, np.array(list(rows.values()), dtype=float))


def context(f, cls="interactive"):
    n = f.ts.size
    return Context(f, 0, np.full(n, cls, dtype=object), np.full(n, "eco/ac", dtype=object), P)


def with_params(ctx, params):
    return replace(ctx, params=params)


def records(detector, ctx):
    t = Tracker(P)
    out = []
    for ev in detector.evaluate(ctx):
        out += [(ev.detector, e) for e in t.feed(ev)]
    return out


def test_robust_flags_a_jump_against_the_class_baseline():
    x = np.full(40, 0.20)
    x[20:26] = 0.60
    ctx = context(make_frame({"cpu.user_ratio": x}))
    found = records(Robust(Fixed({("cpu.user_ratio", "interactive"): (0.2, 0.02)}), ewma=False), ctx)
    [(_, opened), (_, closed)] = found
    assert opened.started_ms == 100_000 and opened.records[0].direction == "up"
    assert closed.ended_ms == 130_000
    # The same jump is normal in a class whose baseline is high.
    ctx = context(make_frame({"cpu.user_ratio": x}), cls="build")
    assert records(Robust(Fixed({("cpu.user_ratio", "build"): (0.5, 0.1)}), ewma=False), ctx) == []


def test_cold_start_judges_against_capacity():
    x = np.full(20, 1e8)
    x[5:10] = 2e9
    ctx = context(make_frame({"disk.write_bytes_per_s": x}))
    found = records(Robust(Fixed({}, cold={"disk.write_bytes_per_s": 1.6e9})), ctx)
    assert [d for d, _ in found] == ["robust.mad", "robust.mad"]
    assert found[0][1].records[0].baseline == {"basis": "calibration"}


def test_robust_uses_pooled_history_until_the_current_class_is_learned():
    x = np.full(40, 0.20)
    x[20:26] = 0.60
    ctx = context(make_frame({"cpu.user_ratio": x}), cls="build")
    book = baselines.Book(None, None, P)
    book.version = datetime(2026, 11, 24, tzinfo=UTC)
    book.baselines[(1, "*")] = baselines.Baseline(0.2, 0.02, 5000)
    found = records(Robust(BookBaselines(book), ewma=False), ctx)
    [(_, opened), (_, closed)] = found
    assert opened.started_ms == 100_000 and closed.ended_ms == 130_000
    assert opened.records[0].baseline["class"] == "*"
    book.baselines[(1, "build")] = baselines.Baseline(0.5, 0.1, 5000)
    assert records(Robust(BookBaselines(book), ewma=False), ctx) == []


GROUP = "user.slice/user-1000.slice/user@1000.service/app.slice/app-cp.scope"


def group_records(rows: dict[str, np.ndarray], **cold) -> list:
    """Records of the group series in `rows`, the others being host series."""
    entities = {s: GROUP for s in rows if s.startswith("cgroup.")}
    found = records(Robust(GroupsOnly(**cold), ewma=False), context(make_frame(rows, entities)))
    return [(e.records[0].baseline["of"], e.records[0].direction) for _, e in found if hasattr(e, "records")]


def test_a_new_group_is_judged_against_noticeable_levels():
    busy = np.full(20, 0.1)
    busy[5:10] = 1.5
    assert group_records({"cgroup.cpu_cores": busy}) == [("noticeable cores", "up")]
    # A slice sums its children, which are judged themselves.
    slice_ctx = context(make_frame({"cgroup.cpu_cores": busy}, {"cgroup.cpu_cores": "user.slice"}))
    assert records(Robust(GroupsOnly(), ewma=False), slice_ctx) == []
    writes = np.full(20, 1e6)
    writes[5:10] = 9e8
    capacity = {("disk.write_bytes_per_s", "nvme0n1"): 2e9}
    assert group_records({"cgroup.write_bytes_per_s": writes}, capacity=capacity) == [
        ("20% of measured disk.write_bytes_per_s", "up")
    ]
    # Without a calibration there is nothing to judge I/O against.
    assert group_records({"cgroup.write_bytes_per_s": writes}) == []
    stalled = np.full(20, 0.0)
    stalled[5:10] = 0.4
    levels = {"io.pressure_some_ratio": 0.3}
    assert group_records({"cgroup.io_pressure_some_ratio": stalled}, pressure=levels) == [
        ("noticeable impact of io.pressure_some_ratio", "up")
    ]


def test_a_new_group_s_memory_is_judged_against_a_share_of_host_memory():
    n = 20
    total, used = 16e9, 0.5
    grows = np.full(n, 1e9)
    grows[5:10] = 2e9
    rows = {
        "mem.available_bytes": np.full(n, total * (1 - used)),
        "mem.used_ratio": np.full(n, used),
        "cgroup.mem_bytes": grows,
    }
    assert group_records(rows) == [("10% of host memory", "up")]


def test_short_available_memory_is_seen_without_a_baseline():
    n = 20
    total = 16e9
    available = np.full(n, 8e9)
    available[5:10] = 0.7e9
    rows = {"mem.available_bytes": available, "mem.used_ratio": 1 - available / total}
    found = records(Robust(GroupsOnly(), ewma=False), context(make_frame(rows)))
    [(_, opened), (_, closed)] = found
    assert opened.records[0].direction == "down"
    assert opened.records[0].baseline["of"] == "10% of host memory"
    assert opened.started_ms == 25_000 and closed.ended_ms == 50_000


def test_host_counts_zero_at_rest_are_judged_without_a_baseline():
    n = 20
    swapping = np.zeros(n)
    swapping[5:10] = 1700.0
    rows = {"swap.out_pages_per_s": swapping, "mem.major_faults_per_s": swapping}
    book = SimpleNamespace(
        params=P, capacity={}, estimates={}, per_class=True, get=lambda series_id, cls: None
    )
    found = records(Robust(BookBaselines(book), ewma=False), context(make_frame(rows)))
    signals = {f"{e.records[0].direction}" for _, e in found if hasattr(e, "records")}
    assert len(found) == 2 and signals == {"up"}
    assert found[0][1].records[0].baseline["of"] == "spread floor"
    # Major faults also come from reading files, so they wait for a baseline.
    assert [e.records[0].series_id for _, e in found if hasattr(e, "records")] == [1]
    # Dirty pages count from the background writeback threshold.
    dirty = np.full(n, 5e6)
    dirty[5:10] = 1.3e9
    rows = {"mem.dirty_bytes": dirty, "mem.dirty_background_bytes": np.full(n, 0.93e9)}
    found = records(Robust(BookBaselines(book), ewma=False), context(make_frame(rows)))
    assert len(found) == 2
    assert found[0][1].records[0].baseline["of"] == "background writeback threshold"
    rows["mem.dirty_bytes"] = np.where(dirty > 1e9, 0.8e9, dirty)
    assert records(Robust(BookBaselines(book), ewma=False), context(make_frame(rows))) == []


def test_group_pressure_follows_the_host_s_lowest_impact_level():
    levels = pressure_levels()
    assert levels["io.pressure_some_ratio"] == 0.10
    assert levels["mem.pressure_full_ratio"] == 0.60
    assert not any(name.startswith("cgroup.") for name in levels)


def test_ewma_catches_drift_the_sample_test_misses_where_it_is_switched_on():
    x = 1e9 + np.arange(300) * 1e5  # slow growth, each sample within 3 MAD
    baselines = Fixed({("mem.available_bytes", "interactive"): (1e9, 1e7)})
    # Off by default (ADR 0058).
    assert records(Robust(baselines), context(make_frame({"mem.available_bytes": x}))) == []
    on = replace(P, ewma_signals=("mem.available_bytes",))
    found = records(Robust(baselines), with_params(context(make_frame({"mem.available_bytes": x})), on))
    assert {d for d, _ in found} == {"robust.ewma"}
    # The same creep in a control group is no drift alarm.
    baselines = Fixed({("cgroup.mem_bytes", "interactive"): (1e9, 1e7)})
    ctx = with_params(context(make_frame({"cgroup.mem_bytes": x})), replace(on, ewma_signals=("cgroup.*",)))
    assert records(Robust(baselines), ctx) == []
    s, last = ewma(np.array([1.0, np.nan, 3.0]), 0.5, None)
    assert np.isnan(s[1]) and s[2] == 2.0 and last == 2.0


def test_limits_hold_for_every_entity_and_below_works():
    f = make_frame({"cpu.idle_ratio": np.r_[np.full(5, 0.5), np.full(5, 0.05)]})
    d = LimitDetector("threshold", "anomaly", [Limit("cpu.idle_ratio", None, 0.10, "test")])
    [(_, opened)] = records(d, context(f))
    assert opened.records[0].direction == "down" and opened.started_ms == 25_000


def test_forest_names_three_signals_of_an_odd_window():
    rng = np.random.default_rng(3)
    n_train = 2000
    mean = np.column_stack([rng.normal(0.1, 0.01, n_train) for _ in forest.NAMES])
    train = forest.to_features(np.abs(mean), np.abs(mean) * 1.1)
    model = forest.train(train, "interactive", datetime(2026, 10, 29, tzinfo=UTC), P)
    assert model is not None

    n = 60
    rows = {s: np.abs(rng.normal(0.1, 0.01, n)) for s in forest.NAMES}
    # A write storm moves many signals at once; the further three go, the
    # more the records name them.
    storm = [
        "disk.write_ops_per_s",
        "disk.util_ratio",
        "io.pressure_full_ratio",
        "cpu.iowait_ratio",
        "cpu.pressure_some_ratio",
    ]
    for s in storm:
        rows[s][30:] = 5.0
    for s in ("disk.write_bytes_per_s", "disk.write_await_ms", "io.pressure_some_ratio"):
        rows[s][30:] = 500.0
    f = make_frame(rows)
    det = forest.ForestDetector(None, None, P, store=False)
    det.models = {"interactive": model}
    found = records(det, context(f))
    opened = found[0][1]
    named = {f.series[[m.id for m in f.series].index(r.series_id)].signal for r in opened.records}
    assert named == {"disk.write_bytes_per_s", "disk.write_await_ms", "io.pressure_some_ratio"}
    assert opened.started_ms >= 150_000
    assert not forest.train(train[:100], "idle", datetime(2026, 10, 29, tzinfo=UTC), P)
    assert timedelta(seconds=P.iforest_window * P.step_s) == timedelta(minutes=1)


def test_growth_needs_rising_hourly_minima_by_a_noticeable_share():
    from gungnir_server.detection.growth import Growth

    # Five hours at one sample a minute; caches swing by 200 MiB within the
    # hour, while the floor under them rises by 100 MiB an hour from 1 GiB.
    mib = 1024 * 1024
    minutes = np.arange(5 * 60)
    swing = np.where(minutes % 7 == 0, 0, 200 * mib)
    leak = 1024 * mib + (minutes // 60) * 100 * mib + swing
    flat = 1024 * mib + swing
    # One load of 300 MiB in the second hour, then a few MiB an hour: a step.
    step = 1024 * mib + np.where(minutes >= 60, 300 * mib, 0) + (minutes // 60) * 2 * mib + swing
    f = Frame(
        minutes.astype(np.int64) * 60_000,
        [
            SeriesMeta(1, "cgroup.mem_bytes", "app.slice/leaky.service"),
            SeriesMeta(2, "cgroup.mem_bytes", "app.slice/steady.service"),
            SeriesMeta(3, "cgroup.mem_bytes", "app.slice/loaded.service"),
        ],
        np.array([leak, flat, step], dtype=float),
    )
    ctx = context(f)
    found = records(Growth(), ctx)
    opened = [e for _, e in found if hasattr(e, "records")]
    # Hour 4 is the first with four completed hours, minima rising three
    # times by 300 MiB in all, over 10 % of 1 GiB.
    assert [e.records[0].series_id for e in opened] == [1]
    assert opened[0].started_ms == 4 * 3_600_000
    assert opened[0].records[0].baseline["rise"] == 300 * mib
    # State keeps a few hours per group, as JSON.
    assert set(ctx.state["minima"]) == {"1", "2", "3"}


def test_growth_is_not_judged_across_a_gap_in_the_hours():
    from gungnir_server.detection.growth import Growth

    # Two hours, a sleep of three, two more: minima rise by 150 MiB each hour
    # with data, but never for three hours in a row.
    mib = 1024 * 1024
    hours = np.r_[0, 1, 5, 6, 7]
    minutes = np.concatenate([h * 60 + np.arange(60) for h in hours])
    level = 1024 * mib + np.concatenate([np.full(60, i * 150 * mib) for i in range(len(hours))])
    f = Frame(
        minutes.astype(np.int64) * 60_000,
        [SeriesMeta(1, "cgroup.mem_bytes", "app.slice/chat.service")],
        np.array([level], dtype=float),
    )
    assert [e for _, e in records(Growth(), context(f)) if hasattr(e, "records")] == []


def test_disk_latency_is_judged_only_over_enough_requests():
    n = 30
    await_ms = np.full(n, 0.5)
    await_ms[10:20] = 12.0
    baselines = Fixed({("disk.write_await_ms", "interactive"): (0.5, 0.1)})

    def found(ops):
        f = make_frame(
            {"disk.write_await_ms": await_ms, "disk.write_ops_per_s": np.full(n, float(ops))},
            {"disk.write_await_ms": "nvme0n1", "disk.write_ops_per_s": "nvme0n1"},
        )
        return [d for d, _ in records(Robust(baselines), context(f)) if d == "robust.mad"]

    # Three writes a second: one slow flush is the whole average.
    assert found(3) == []
    assert found(200) == ["robust.mad", "robust.mad"]


def test_dirty_pages_count_from_the_background_writeback_threshold():
    n = 20
    baseline = Fixed({("mem.dirty_bytes", "interactive"): (1e6, 1e4)})

    def dirty_records(peak, **rows):
        dirty = np.full(n, 1e6)
        dirty[5:10] = peak
        f = make_frame({"mem.dirty_bytes": dirty, "mem.available_bytes": np.full(n, 9e9), **rows})
        return records(Robust(baseline, ewma=False), context(f))

    # A few megabytes come and go with every write.
    assert dirty_records(13e6) == []
    # Above the threshold the flusher threads start writing.
    [(_, opened), _] = dirty_records(1.3e9, **{"mem.dirty_background_bytes": np.full(n, 0.93e9)})
    assert opened.records[0].baseline["floor"] == "background writeback threshold"
    assert dirty_records(0.8e9, **{"mem.dirty_background_bytes": np.full(n, 0.93e9)}) == []
    # Without the agent's threshold, the kernel's default share of available memory.
    assert dirty_records(0.8e9) == []
    assert len(dirty_records(1.3e9)) == 2
    # The threshold itself is never judged.
    f = make_frame({"mem.dirty_background_bytes": np.r_[np.full(10, 1e9), np.full(10, 1e7)]})
    assert records(Robust(Fixed({}, cold={"mem.dirty_background_bytes": 1.0})), context(f)) == []


def test_preliminary_baseline_detects_a_jump_without_turning_it_into_impact():
    book = baselines.Book(None, None, P)
    book.version = datetime(2026, 12, 1, tzinfo=UTC)
    book.estimates[(1, "*")] = baselines.Baseline(0.2, 0.02, 720)
    x = np.full(40, 0.20)
    x[20:26] = 0.60
    ctx = context(make_frame({"cpu.user_ratio": x}))
    [(_, opened), (_, _closed)] = records(Robust(BookBaselines(book), ewma=False), ctx)
    assert opened.records[0].baseline["preliminary"] is True
    assert opened.kind == "anomaly"
