"""Time-bounded pressure evidence, attached by detection without changing openings."""

import numpy as np

from gungnir_server import frame
from gungnir_server.detection.detectors import pressure_levels
from gungnir_server.evidence import Pressure


def write(conn, host, replay_id, f, start, step_s):
    levels = pressure_levels(host.name)
    rows = {
        s.id: i
        for i, s in enumerate(f.series)
        if (s.signal.removeprefix("cgroup.").replace("_", ".", 1) if s.entity != "host" else s.signal)
        in levels
    }
    if not rows:
        return
    records = conn.execute(
        "SELECT id, series_id, started_at, ended_at, observations_tracked FROM anomalies"
        " WHERE host_id = %s AND replay_id IS NOT DISTINCT FROM %s AND series_id = ANY(%s)"
        " AND started_at <= %s AND (ended_at IS NULL OR ended_at > %s)",
        (host.id, replay_id, list(rows), frame.from_ms(int(f.ts[-1])), frame.from_ms(int(f.ts[start]))),
    ).fetchall()
    values = []
    step_ms = round(step_s * 1000)
    for rid, sid, since, until, tracked in records:
        # Include the opening's confirmation ticks, which may precede this step.
        lo = max(frame.to_ms(since), int(f.ts[start]) if tracked else int(f.ts[0]))
        hi = frame.to_ms(until) if until else int(f.ts[-1]) + step_ms
        for i in np.flatnonzero((f.ts >= lo) & (f.ts < hi) & np.isfinite(f.values[rows[sid]])):
            at = int(f.ts[i])
            values.append(
                (rid, frame.from_ms(at), frame.from_ms(min(at + step_ms, hi)), float(f.values[rows[sid], i]))
            )
    untracked = [r[0] for r in records if not r[4]]
    if untracked:
        conn.execute("UPDATE anomalies SET observations_tracked = true WHERE id = ANY(%s)", (untracked,))
    if values:
        conn.cursor().executemany(
            "INSERT INTO anomaly_observations (anomaly_id, at, valid_until, value) VALUES (%s,%s,%s,%s)"
            " ON CONFLICT DO NOTHING",
            values,
        )


def read(conn, records, since, until, levels):
    """Only observations available at the requested clock; compact above-level spans."""
    if not records:
        return {}
    latest = {}
    spans = {rid: [] for rid in records}
    rows = conn.execute(
        "SELECT anomaly_id, at, valid_until, value FROM anomaly_observations"
        " WHERE anomaly_id = ANY(%s) AND at < %s AND valid_until > %s ORDER BY anomaly_id, at",
        (list(records), until, since),
    )
    for rid, at, end, value in rows:
        record = records[rid]
        level = levels.get(
            record.signal.removeprefix("cgroup.").replace("_", ".", 1)
            if record.entity != "host"
            else record.signal
        )
        a, b = at.timestamp(), min(end.timestamp(), until.timestamp(), record.end or float("inf"))
        if b <= a:
            continue
        latest[rid] = (value, a, b)
        if level is not None and value >= level and b > max(a, since.timestamp()):
            a = max(a, since.timestamp())
            if spans[rid] and spans[rid][-1][1] == a:
                spans[rid][-1] = (spans[rid][-1][0], b)
            else:
                spans[rid].append((a, b))
    return {rid: Pressure(*latest.get(rid, (None, None, None)), tuple(spans[rid])) for rid in records}
