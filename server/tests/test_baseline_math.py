import numpy as np
import pytest

from gungnir_server import baselines, frame
from gungnir_server.params import Params, by_pattern


def test_buckets_keep_one_percent_relative_accuracy():
    values = np.array([1e-6, 0.003, 0.5, 1.0, 7.3, 1234.5, 3.2e9, -42.0])
    back = baselines.values_of(baselines.keys_of(values))
    assert np.all(np.abs(back - values) <= 0.0101 * np.abs(values))


def test_zero_has_its_own_bucket():
    keys = baselines.keys_of(np.array([0.0, 1e-12, 1e-6]))
    assert keys[0] == keys[1] == 0 and keys[2] != 0
    assert baselines.values_of(np.array([0]))[0] == 0.0


def test_summed_histograms_give_the_median_and_mad_of_all_samples():
    rng = np.random.default_rng(1)
    hours = [rng.lognormal(3, 0.5, 720) for _ in range(5)]
    merged = baselines.merge([baselines.histogram(h) for h in hours])
    median, mad = baselines.median_mad(*merged)
    allv = np.concatenate(hours)
    true_median = np.median(allv)
    assert median == pytest.approx(true_median, rel=0.02)
    assert mad == pytest.approx(np.median(np.abs(allv - true_median)), rel=0.03)


def hist_row(sid, cls, power, values):
    keys, counts = baselines.histogram(np.asarray(values, dtype=float))
    return (sid, cls, power, keys, counts)


def test_a_class_needs_a_day_of_history():
    p = Params(baseline_min_hours=1)
    short = [hist_row(1, "idle", "eco/ac", [0.1] * 700)]
    assert baselines.compute(short, p) == {}
    enough = [hist_row(1, "idle", "eco/ac", [0.1] * 720)]
    assert (1, "idle") in baselines.compute(enough, p)


def test_collected_hours_count_every_power_profile_of_a_class():
    p = Params()
    rows = [
        hist_row(1, "idle", "eco/ac", [0.1] * 720),
        hist_row(1, "idle", "eco/battery", [0.1] * 360),
        hist_row(2, "idle", "eco/ac", [0.1] * 100),
        hist_row(1, "build", "eco/ac", [0.9] * 72),
    ]
    assert baselines.collected(rows, p) == {"idle": 1.5, "build": 0.1}
    assert baselines.collected(rows, p, per_class=False) == {baselines.ALL_CLASSES: 1.6}


def test_power_factor_is_the_ratio_of_medians_and_is_clamped():
    p = Params(baseline_min_hours=1, power_min_hours=1)
    rows = [
        hist_row(1, "interactive", "eco/battery", [0.1] * 720),
        hist_row(1, "interactive", "performance/ac", [0.2] * 1440),
        hist_row(1, "interactive", "balanced/ac", [10.0] * 720),
        hist_row(1, "interactive", "eco/ac", [0.2] * 100),
    ]
    b = baselines.compute(rows, p)[(1, "interactive")]
    assert b.factor("eco/battery") == pytest.approx(0.5, rel=0.02)
    assert b.factor("balanced/ac") == 2.0
    # Too little data in the profile: no correction.
    assert b.factor("eco/ac") == 1.0


def test_one_baseline_for_the_host_sums_the_classes():
    p = Params(baseline_min_hours=1)
    rows = [hist_row(1, "idle", "eco/ac", [0.1] * 400), hist_row(1, "build", "eco/ac", [0.9] * 400)]
    assert baselines.compute(rows, p) == {}
    assert (1, baselines.ALL_CLASSES) in baselines.compute(rows, p, per_class=False)


def test_book_falls_back_to_pooled_history_without_borrowing_other_series(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from gungnir_server.charts import MAD_TO_SIGMA, Norms, Span
    from gungnir_server.detection.detectors import BookBaselines

    p = Params(baseline_min_hours=1, power_min_hours=1)
    now = datetime(2026, 11, 24, 10, tzinfo=UTC)
    rows = [
        hist_row(1, "idle", "eco/ac", [0.1] * 400),
        hist_row(1, "build", "eco/ac", [0.9] * 400),
        hist_row(2, "idle", "eco/ac", [100] * 720),
    ]
    monkeypatch.setattr(baselines, "load_hists", lambda *a: [(*r[:3], now, *r[3:]) for r in rows])
    monkeypatch.setattr(baselines, "capacities", lambda *a: {})
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (0,)))
    book = baselines.Book(conn, SimpleNamespace(id=1), p).at(now)
    meta = frame.SeriesMeta(1, "cpu.user_ratio", "host")
    lookup = BookBaselines(book)
    median, mad, basis = lookup.lookup(meta, "backup", "eco/ac")
    assert basis["class"] == "*" and basis["samples"] == 800
    assert median < 1
    assert lookup.lookup(frame.SeriesMeta(3, meta.signal, "other"), "backup", "eco/ac") is None
    norms = Norms(p)
    monkeypatch.setattr(norms, "book", lambda *a: book)
    norm = norms._norm(
        None, SimpleNamespace(name="laptop"), meta, [Span(now, now, "backup", "eco/ac")], [], now
    )
    [band] = norm.bands
    assert band.source_class == "*" and band.workload_class == "backup"
    assert band.high == median + p.robust_k * MAD_TO_SIGMA * mad
    # A learned class takes precedence, including its own power correction.
    own = baselines.Baseline(2.0, 0.2, 720, {"eco/ac": 0.5})
    book.baselines[(1, "backup")] = own
    median, mad, basis = lookup.lookup(meta, "backup", "eco/ac")
    assert median == 1 and mad == 0.1
    assert basis["class"] == "backup" and basis["factor"] == 0.5


def test_pooled_history_still_needs_the_minimum_observation_time():
    from gungnir_server.detection.detectors import BookBaselines

    book = baselines.Book(None, None, Params(baseline_min_hours=1))
    rows = [hist_row(1, "idle", "eco/ac", [0.1] * 300), hist_row(1, "build", "eco/ac", [0.9] * 300)]
    book.baselines = baselines.compute(rows, book.params, per_class=False)
    assert (
        BookBaselines(book).lookup(frame.SeriesMeta(1, "cpu.user_ratio", "host"), "build", "eco/ac") is None
    )


def test_sparse_group_series_expand_to_zero_rates_and_unchanged_memory():
    grid = np.arange(0, 60_000, 5_000, dtype=np.int64)
    ts = np.array([10_000, 30_000], dtype=np.int64)
    v = np.array([2.0, 3.0])
    rates = frame.expand_sparse(ts, v, grid, carried=False, alive_ms=300_000)
    assert np.isnan(rates[:2]).all()
    assert rates[2:].tolist() == [2.0, 0, 0, 0, 3.0, 0, 0, 0, 0, 0]
    memory = frame.expand_sparse(ts, v, grid, carried=True, alive_ms=300_000)
    assert memory[2:].tolist() == [2.0] * 4 + [3.0] * 6
    # Past a full snapshot period without samples the group has ended.
    late = frame.expand_sparse(ts, v, grid, carried=False, alive_ms=10_000)
    assert np.isnan(late[-1])


def test_floors_take_the_most_specific_pattern():
    floors = Params().floors
    assert by_pattern(floors, "cpu.user_ratio") == 0.01
    assert by_pattern(floors, "disk.read_ops_per_s") == 5.0
    assert by_pattern(floors, "mem.major_faults_per_s") == 1.0
    assert by_pattern(floors, "unknown.thing") is None
    assert by_pattern(floors, "cgroup.cpu_cores") == 0.25
    assert by_pattern(floors, "disk.queue_depth") == 1.0


def test_group_memory_gets_a_wider_floor_than_host_memory():
    book = baselines.Book(None, None, Params())
    assert book.floor("cgroup.mem_bytes", "docker.service", 1e9) == pytest.approx(100e6)
    assert book.floor("mem.anon_bytes", "host", 1e9) == pytest.approx(50e6)


def test_a_level_zero_at_rest_has_an_absolute_floor():
    book = baselines.Book(None, None, Params())
    # A share of a zero median would be no spread at all.
    assert book.floor("mem.writeback_bytes", "host", 0.0) == 8 * 2**20
    # A small group's memory moves by megabytes.
    assert book.floor("cgroup.mem_bytes", "windscribe-helper.service", 1e6) == 32 * 2**20


def test_request_sizes_and_group_operations_are_context_only():
    assert frame.is_checked_kind("disk.read_ops_per_s")
    assert not frame.is_checked_kind("disk.read_request_bytes")
    assert not frame.is_checked_kind("cgroup.write_ops_per_s")
    assert frame.is_checked_kind("cgroup.write_bytes_per_s")


def test_preliminary_baseline_uses_only_earlier_own_history_and_yields_to_learned(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from gungnir_server.charts import Norms, Span
    from gungnir_server.detection.detectors import BookBaselines

    p = Params()
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    rows = [hist_row(1, "idle", "eco/ac", [0.1] * 720)]

    def load(_conn, _host, since, until):
        return (
            [(*r[:3], now - timedelta(hours=1), *r[3:]) for r in rows]
            if since <= now - timedelta(hours=1) < until
            else []
        )

    monkeypatch.setattr(baselines, "load_hists", load)
    monkeypatch.setattr(baselines, "capacities", lambda *a: {})
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (0,)))
    book = baselines.Book(conn, SimpleNamespace(id=1), p).at(now)
    meta = frame.SeriesMeta(1, "cpu.user_ratio", "host")
    lookup = BookBaselines(book)
    _, _, basis = lookup.lookup(meta, "build", "eco/ac")
    assert basis["preliminary"] and basis["history_hours"] == 1
    assert lookup.lookup(frame.SeriesMeta(2, meta.signal, "other"), "build", "eco/ac") is None
    norms = Norms(p)
    monkeypatch.setattr(norms, "book", lambda *a: book)
    [band] = norms._norm(
        None, SimpleNamespace(name="laptop"), meta, [Span(now, now, "build", "eco/ac")], [], now
    ).bands
    assert band.preliminary and band.history_hours == 1
    learned = baselines.Baseline(0.3, 0.02, 4320)
    book.baselines[(1, "*")] = learned
    assert lookup.lookup(meta, "build", "eco/ac")[2]["preliminary"] is False
    book.baselines[(1, "build")] = baselines.Baseline(0.6, 0.02, 4320)
    assert lookup.lookup(meta, "build", "eco/ac")[0] == 0.6
    # Moving backwards cannot use the hour that has not finished yet.
    book.at(now - timedelta(hours=1))
    assert lookup.lookup(meta, "build", "eco/ac") is None
