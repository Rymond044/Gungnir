"""Detectors: pure functions from a frame of samples to evaluations.

A detector reads only the frame, the context of each tick (workload class,
power profile) and what it is judged against; reading the database and the
clock is the runner's job. So the live loop, a replay and the public
dataset run the same code, and a detector can be replaced behind the
`Detector` interface (NFR-3).
"""

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import NamedTuple, Protocol

import numpy as np

from gungnir_server import knowledge
from gungnir_server.baselines import Book
from gungnir_server.detection.records import Evaluation, RecordSpec
from gungnir_server.frame import REFERENCE_SIGNALS, Frame, SeriesMeta, is_group
from gungnir_server.params import Params, by_pattern

# MAD of a normal distribution times this is its standard deviation.
MAD_TO_SIGMA = 1.4826
# The request rate an average latency is taken over.
AWAIT_OPS = {"disk.read_await_ms": "disk.read_ops_per_s", "disk.write_await_ms": "disk.write_ops_per_s"}


@dataclass
class Context:
    frame: Frame
    # Ticks before this index are history (windows, EWMA); only later ticks
    # are judged.
    start: int
    classes: np.ndarray
    powers: np.ndarray
    params: Params
    # Each detector's own state between steps, kept as JSON by the runner.
    state: dict = field(default_factory=dict)

    @property
    def ticks(self) -> np.ndarray:
        return self.frame.ts[self.start :]


class Detector(Protocol):
    name: str

    def evaluate(self, ctx: Context) -> list[Evaluation]: ...


def direction(sign: float) -> str:
    return "down" if sign < 0 else "up"


# Thresholds and impact: fixed limits from knowledge files.


@dataclass(frozen=True)
class Limit:
    signal: str
    above: float | None
    below: float | None
    source: str
    level: str | None = None
    samples: int | None = None


def limits_from(items: list[dict]) -> list[Limit]:
    out = []
    for item in items:
        above, below = item.get("above"), item.get("below")
        if (above is None) == (below is None):
            raise knowledge.KnowledgeError(f"{item.get('signal')}: give exactly one of above or below")
        out.append(
            Limit(
                item["signal"],
                above,
                below,
                item["provenance"]["source"],
                item.get("level"),
                item.get("samples"),
            )
        )
    return out


def load_limits(table: str, filename: str, host: str | None = None) -> list[Limit]:
    """Limits from a knowledge file, with host-local entries replacing those
    of the same signal and level."""
    shipped = limits_from(knowledge.entries(knowledge.directory() / filename, table))
    limits = {(lim.signal, lim.level): lim for lim in shipped}
    if host:
        for lim in limits_from(knowledge.entries(knowledge.local_file(host), table, required=False)):
            limits[(lim.signal, lim.level)] = lim
    return list(limits.values())


def judge_limit(lim: Limit, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, str]:
    with np.errstate(divide="ignore", invalid="ignore"):
        if lim.above is not None:
            return x > lim.above, x / lim.above, "up"
        return x < lim.below, np.where(x > 0, lim.below / x, np.inf), "down"


class LimitDetector:
    def __init__(self, name: str, kind: str, limits: list[Limit]) -> None:
        self.name, self.kind = name, kind
        self.by_signal: dict[str, list[Limit]] = {}
        for lim in limits:
            self.by_signal.setdefault(lim.signal, []).append(lim)

    def evaluate(self, ctx: Context) -> list[Evaluation]:
        out = []
        f = ctx.frame
        for i, meta in enumerate(f.series):
            for lim in self.by_signal.get(meta.signal, ()):
                x = f.values[i, ctx.start :]
                flags, scores, d = judge_limit(lim, x)
                scores = np.where(np.isnan(x), np.nan, scores)
                basis = {"basis": "threshold", "above": lim.above, "below": lim.below, "source": lim.source}
                detector = self.name
                key = f"{detector}.{lim.level}|{meta.id}" if lim.level else f"{detector}|{meta.id}"
                out.append(
                    Evaluation(
                        key,
                        detector,
                        self.kind,
                        ctx.ticks,
                        flags & ~np.isnan(x),
                        scores,
                        lambda j, m=meta, x=x, b=basis, d=d: [RecordSpec(m.id, d, b, float(x[j]))],
                        level=lim.level,
                        open_after=lim.samples,
                    )
                )
        return out


def thresholds(host: str | None = None) -> LimitDetector:
    return LimitDetector(
        "threshold", "anomaly", load_limits("threshold", "detection/static_thresholds.toml", host)
    )


def impact(host: str | None = None) -> LimitDetector:
    return LimitDetector("impact", "impact", load_limits("impact", "detection/impact.toml", host))


# Robust statistics against a baseline.


class Cold(NamedTuple):
    """A cold-start limit for the judged ticks, where no baseline exists,
    and what to record about it. A series is unusual above the limit, or
    below it for a series whose shortage is the trouble."""

    limit: float | np.ndarray
    basis: dict
    below: bool = False


class Baselines(Protocol):
    def lookup(self, meta: SeriesMeta, cls: str, power: str) -> tuple[float, float, dict] | None:
        """Median and spread floor-applied for a series in a class and
        power profile, with what to record about them."""

    def cold(self, meta: SeriesMeta, ctx: Context) -> Cold | None:
        """A cold-start limit: from measured capacity, a share of memory or
        the spread floor of a count on the host, from noticeable levels on a
        control group."""


class BookBaselines:
    """Baselines from hourly histograms, with the power correction factor
    and spread floors applied; capacity for cold start (ADR 0022, 0024),
    noticeable levels for groups (ADR 0045), a share of memory for the
    host's available memory, the background writeback threshold for its
    dirty pages and the spread floor for its counts that are zero at rest
    (ADR 0047)."""

    def __init__(self, book: Book, pressure: dict[str, float] | None = None) -> None:
        self.book = book
        self.pressure = pressure or {}

    def prepare(self, t) -> None:
        self.book.at(t)

    def lookup(self, meta, cls, power):
        b = self.book.get(meta.id, cls)
        source_class = cls if self.book.per_class else "*"
        if b is None and self.book.per_class:
            b = self.book.get(meta.id, "*")
            source_class = "*"
        preliminary = False
        if b is None:
            b = self.book.estimates.get((meta.id, "*"))
            source_class = "*"
            preliminary = b is not None
        if b is None:
            return None
        factor = b.factor(power)
        median = b.median * factor
        mad = max(b.mad * factor, self.book.floor(meta.signal, meta.entity, median))
        return (
            median,
            mad,
            {
                "basis": "baseline",
                "preliminary": preliminary,
                "history_hours": b.samples * self.book.params.step_s / 3600,
                "median": median,
                "mad": mad,
                "class": source_class,
                "power": power,
                "factor": factor,
                "samples": b.samples,
                "version": self.book.version.isoformat(),
            },
        )

    def cold(self, meta, ctx):
        if is_group(meta.signal):
            return group_cold(meta, ctx, self.book.capacity, self.pressure)
        if meta.signal == "mem.available_bytes":
            return available_cold(ctx)
        if meta.signal == "mem.dirty_bytes":
            threshold = dirty_threshold(ctx)
            if threshold is None:
                return None
            shown = float(np.nanmedian(threshold))
            return Cold(
                threshold, {"basis": "cold start", "limit": shown, "of": "background writeback threshold"}
            )
        if meta.signal in self.book.params.cold_count_signals:
            floor = by_pattern(self.book.params.floors, meta.signal)
            if floor is not None:
                return Cold(floor, {"basis": "cold start", "limit": floor, "of": "spread floor"})
        cap = self.book.capacity.get((meta.signal, meta.entity))
        share = by_pattern(self.book.params.cold_start_share, meta.signal)
        if cap is None or share is None:
            return None
        return Cold(cap * share, {"basis": "calibration", "capacity": cap, "share": share})


def pressure_levels(host: str | None = None) -> dict[str, float]:
    """The lowest impact level of each host pressure signal: a group's
    pressure of the same resource is judged against it until the group has a
    baseline (ADR 0045)."""
    levels: dict[str, float] = {}
    for lim in load_limits("impact", "detection/impact.toml", host):
        if lim.above is not None and ".pressure_" in lim.signal and not is_group(lim.signal):
            levels[lim.signal] = min(levels.get(lim.signal, lim.above), lim.above)
    return levels


def host_memory(ctx: Context) -> np.ndarray | None:
    """Host memory at each judged tick, from the available memory and the
    used share sampled together."""
    available, used = ctx.frame.row("mem.available_bytes"), ctx.frame.row("mem.used_ratio")
    if available is None or used is None:
        return None
    with np.errstate(divide="ignore", invalid="ignore"):
        total = (available / (1 - used))[ctx.start :]
    return None if np.isnan(total).all() else total


def available_cold(ctx: Context) -> Cold | None:
    """Cold start of the host's available memory (ADR 0047): a class without
    a baseline still sees memory run short."""
    total = host_memory(ctx)
    if total is None:
        return None
    share = ctx.params.cold_available_share
    limit = share * total
    of = f"{share:.0%} of host memory"
    return Cold(limit, {"basis": "cold start", "limit": float(np.nanmedian(limit)), "of": of}, below=True)


def group_cold(
    meta: SeriesMeta, ctx: Context, capacity: dict[tuple[str, str], float], pressure: dict[str, float]
) -> Cold | None:
    """Cold start of a control group series (ADR 0045). A new group (a
    program started from a terminal, a transient unit) has no baseline for
    days; until then its activity is judged against the noticeable levels
    of the workload classifier and its pressure against the host's
    noticeable impact, so that it can be named culprit or victim. A slice
    sums its children, which are judged themselves, so it has no cold
    start."""
    p, signal = ctx.params, meta.signal
    if meta.entity.endswith(".slice"):
        return None

    def cold(limit: float | np.ndarray, shown: float, of: str) -> Cold:
        return Cold(limit, {"basis": "group cold start", "limit": shown, "of": of})

    if signal == "cgroup.cpu_cores":
        return cold(p.noticeable_cores, p.noticeable_cores, "noticeable cores")
    if signal in ("cgroup.read_bytes_per_s", "cgroup.write_bytes_per_s"):
        disk = "disk." + signal.split(".", 1)[1]
        caps = [value for (name, _), value in capacity.items() if name == disk]
        if not caps:
            return None
        limit = p.noticeable_io_share * max(caps)
        calibrated = limit
        rates = [ctx.frame.values[i] for i, s in enumerate(ctx.frame.series) if s.signal == disk]
        if rates:
            total = np.nansum(rates, axis=0)[ctx.start :]
            observed = np.isfinite(rates).any(axis=0)[ctx.start :]
            floor = p.capacity_floor_share * max(caps)
            adjusted = np.maximum(floor, p.noticeable_io_share * total)
            limit = np.where(observed, np.minimum(calibrated, adjusted), calibrated)
            return Cold(
                limit,
                {
                    "basis": "group cold start",
                    "capacity_limit": calibrated,
                    "of": "share of current device throughput, bounded by calibration",
                    "share": p.noticeable_io_share,
                    "activity_floor": floor,
                },
            )
        return cold(limit, limit, f"{p.noticeable_io_share:.0%} of measured {disk}")
    if signal == "cgroup.mem_bytes":
        total = host_memory(ctx)
        if total is None:
            return None
        limit = p.group_cold_memory_share * total
        return cold(limit, float(np.nanmedian(limit)), f"{p.group_cold_memory_share:.0%} of host memory")
    if "_pressure_" in signal:
        host = signal.removeprefix("cgroup.").replace("_", ".", 1)
        if host not in pressure:
            return None
        return cold(pressure[host], pressure[host], f"noticeable impact of {host}")
    # Counts of memory events and the share of periods throttled: zero
    # almost always, so a rise above the spread floor is unusual.
    floor = by_pattern(p.floors, signal)
    return None if floor is None else cold(floor, floor, "spread floor")


def per_tick(
    baselines: Baselines, meta: SeriesMeta, classes: np.ndarray, powers: np.ndarray
) -> tuple[np.ndarray, np.ndarray, list]:
    """Median and spread at each tick (NaN without a baseline) and the
    record basis of each tick."""
    n = classes.size
    median, mad = np.full(n, np.nan), np.full(n, np.nan)
    basis: list[dict | None] = [None] * n
    cache: dict[tuple[str, str], tuple | None] = {}
    for j in range(n):
        combo = (classes[j], powers[j])
        if combo not in cache:
            cache[combo] = baselines.lookup(meta, *combo)
        found = cache[combo]
        if found is not None:
            median[j], mad[j], basis[j] = found
    return median, mad, basis


class Robust:
    """z = (x - median) / (1.4826 * MAD') against the baseline of the tick's
    class; an EWMA of the series against the same median catches slow
    drift. Without a baseline, a series is judged against its cold-start
    limit, if it has one."""

    name = "robust"

    def __init__(self, baselines: Baselines, ewma: bool = True) -> None:
        self.baselines = baselines
        self.ewma = ewma

    def prepare(self, t) -> None:
        prepare = getattr(self.baselines, "prepare", None)
        if prepare:
            prepare(t)

    def evaluate(self, ctx: Context) -> list[Evaluation]:
        p = ctx.params
        f = ctx.frame
        classes, powers = ctx.classes[ctx.start :], ctx.powers[ctx.start :]
        ewma_state = ctx.state.setdefault("ewma", {})
        out = []
        for i, meta in enumerate(f.series):
            if meta.signal in REFERENCE_SIGNALS:
                continue
            x = few_requests_out(meta, ctx, f.values[i, ctx.start :])
            median, mad, basis = per_tick(self.baselines, meta, classes, powers)
            has_baseline = ~np.isnan(median)
            floor = dirty_floor(meta, ctx)
            if floor is not None:
                raised = has_baseline & (floor > mad)
                mad = np.where(raised, floor, mad)
                basis = [
                    {**b, "mad": float(mad[j]), "floor": "background writeback threshold"} if raised[j] else b
                    for j, b in enumerate(basis)
                ]
            cold = self.baselines.cold(meta, ctx)
            if not has_baseline.any() and cold is None:
                ewma_state.pop(str(meta.id), None)
                continue
            with np.errstate(divide="ignore", invalid="ignore"):
                z = (x - median) / (MAD_TO_SIGMA * mad)
            scores = np.abs(z)
            flags = scores > p.robust_k
            signs = np.sign(z)
            if cold is not None:
                use = ~has_baseline & ~np.isnan(x)
                with np.errstate(divide="ignore", invalid="ignore"):
                    beyond = cold.limit / x if cold.below else x / cold.limit
                scores = np.where(use, beyond, scores)
                flags = np.where(use, (x < cold.limit) if cold.below else (x > cold.limit), flags)
                signs = np.where(use, -1.0 if cold.below else 1.0, signs)
                cold_basis = [
                    {**cold.basis, "limit": float(cold.limit[j])} if np.ndim(cold.limit) else cold.basis
                    for j in range(len(basis))
                ]
                basis = [b if b is not None else cold_basis[j] for j, b in enumerate(basis)]
            scores = np.where(np.isnan(x), np.nan, scores)
            out.append(
                self._evaluation(
                    f"robust.mad|{meta.id}", "robust.mad", ctx, meta, x, flags, scores, signs, basis
                )
            )
            # A service's memory creeps up as its caches fill; on groups the
            # EWMA would report that all day, so drift is judged on the host.
            drifts = not is_group(meta.signal) and any(
                fnmatchcase(meta.signal, pat) for pat in p.ewma_signals
            )
            if self.ewma and drifts and has_baseline.any():
                e, last = ewma(x, p.ewma_lambda, ewma_state.get(str(meta.id)))
                ewma_state[str(meta.id)] = last
                width = MAD_TO_SIGMA * mad * np.sqrt(p.ewma_lambda / (2 - p.ewma_lambda))
                with np.errstate(divide="ignore", invalid="ignore"):
                    ze = (e - median) / width
                escores = np.where(has_baseline & ~np.isnan(x), np.abs(ze), np.nan)
                out.append(
                    self._evaluation(
                        f"robust.ewma|{meta.id}",
                        "robust.ewma",
                        ctx,
                        meta,
                        e,
                        escores > p.ewma_l,
                        escores,
                        np.sign(ze),
                        basis,
                    )
                )
        return out

    @staticmethod
    def _evaluation(key, detector, ctx, meta, x, flags, scores, signs, basis) -> Evaluation:
        return Evaluation(
            key,
            detector,
            "anomaly",
            ctx.ticks,
            np.nan_to_num(flags, nan=0).astype(bool),
            scores,
            lambda j: [RecordSpec(meta.id, direction(signs[j]), basis[j] or {}, float(x[j]))],
        )


def dirty_threshold(ctx: Context) -> np.ndarray | None:
    """The background writeback threshold at each judged tick, where the
    flusher threads start writing (Love pp. 331-332; ADR 0047): the agent's
    reading, else the kernel's default share of available memory."""
    f, p = ctx.frame, ctx.params
    available = f.row("mem.available_bytes")
    reported = f.row("mem.dirty_background_bytes")
    default = None if available is None else p.dirty_background_default * available
    if reported is None and default is None:
        return None
    if reported is None:
        threshold = default
    elif default is None:
        threshold = reported
    else:
        threshold = np.where(np.isnan(reported), default, reported)
    return threshold[ctx.start :]


def dirty_floor(meta: SeriesMeta, ctx: Context) -> np.ndarray | None:
    """Spread floor of the host's dirty page cache: a record needs a rise by
    the background writeback threshold. Below it dirty pages come and go with
    every write and say nothing about writeback."""
    if meta.signal != "mem.dirty_bytes":
        return None
    threshold = dirty_threshold(ctx)
    return None if threshold is None else threshold / (ctx.params.robust_k * MAD_TO_SIGMA)


def few_requests_out(meta: SeriesMeta, ctx: Context, x: np.ndarray) -> np.ndarray:
    """A device's average latency with the samples of too few requests left
    out (ADR 0058): over a few writes a second one flush sets the average."""
    if meta.signal not in AWAIT_OPS:
        return x
    ops = ctx.frame.row(AWAIT_OPS[meta.signal], meta.entity)
    if ops is None:
        return x
    return np.where(ops[ctx.start :] >= ctx.params.await_min_ops, x, np.nan)


def ewma(x: np.ndarray, lam: float, start: float | None) -> tuple[np.ndarray, float | None]:
    """Exponentially weighted moving average; gaps hold the last value."""
    out = np.full(x.shape, np.nan)
    e = start
    for j, v in enumerate(x):
        if np.isnan(v):
            continue
        e = v if e is None else lam * v + (1 - lam) * e
        out[j] = e
    return out, (None if e is None else float(e))


# Match the existing one-minute forest/runner history; no extra raw query.
PRESSURE_WINDOW_S = 60.0


def pressure_budget(values: np.ndarray, ticks: np.ndarray, p: Params) -> np.ndarray:
    """Integrate observed stalled time over a trailing minute, without filling gaps."""
    seconds = ticks / 1000.0
    duration = np.diff(seconds, prepend=seconds[0] - p.step_s)
    duration = np.where(duration <= p.stale_after * p.step_s, duration, 0.0)
    finite = np.isfinite(values)
    duration = np.where(finite, duration, 0.0)
    ratios = np.clip(np.nan_to_num(values, nan=0.0), 0.0, 1.0)
    total = np.r_[0.0, np.cumsum(ratios * duration)]
    start = seconds - PRESSURE_WINDOW_S
    left = np.searchsorted(seconds, start, side="right")
    budget = total[1:] - total[left]
    # The first retained interval can straddle the left window boundary.
    partial = np.maximum(0.0, start - (seconds[left] - duration[left]))
    return np.maximum(0.0, budget - partial * ratios[left])


class PressureBursts:
    """Short group stalls whose accumulated waiting meets the minute's impact budget."""

    name = "impact.budget"

    def __init__(self, levels: dict[str, float]) -> None:
        self.levels = levels

    def evaluate(self, ctx: Context) -> list[Evaluation]:
        f, p = ctx.frame, ctx.params
        out = []
        for i, meta in enumerate(f.series):
            if not meta.signal.startswith("cgroup.") or "_pressure_some_ratio" not in meta.signal:
                continue
            host = meta.signal.removeprefix("cgroup.").replace("_", ".", 1)
            level = self.levels.get(host)
            if level is None:
                continue
            x = f.values[i]
            budget = pressure_budget(x, f.ts, p)[ctx.start :]
            x = x[ctx.start :]
            required = level * PRESSURE_WINDOW_S
            flags = (budget >= required) & (x >= level)
            scores = np.where(np.isfinite(x), budget / required, np.nan)

            def name(j, meta=meta, x=x, budget=budget, level=level, required=required):
                return [
                    RecordSpec(
                        meta.id,
                        "up",
                        {
                            "basis": "pressure budget",
                            "window_s": PRESSURE_WINDOW_S,
                            "stall_seconds": float(budget[j]),
                            "required_stall_seconds": required,
                            "limit": level,
                            "source": "accounting/psi; ADR 0077",
                        },
                        float(x[j]),
                    )
                ]

            out.append(
                Evaluation(
                    f"{self.name}|{meta.id}",
                    self.name,
                    "impact",
                    ctx.ticks,
                    flags,
                    scores,
                    name,
                    level="noticeable",
                    open_after=1,
                )
            )
        return out
