"""Reading anomaly and impact records back, for the command line and the
interface."""

from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from gungnir_server.hosts import Host
from gungnir_server.pagination import Page, clamp_offset


@dataclass(frozen=True)
class RecordRow:
    id: int
    kind: str
    detector: str
    level: str | None
    signal: str
    entity: str
    started_at: datetime
    ended_at: datetime | None
    direction: str
    peak_score: float
    value: float | None
    workload_class: str | None
    power_profile: str | None
    baseline: dict
    episode: int | None
    # Medians of the entity's context signals over the interval.
    context: dict | None
    # Expected behavior explains it (ADR 0002); None before S5 judged it.
    expected: bool | None = None
    # The incident it is evidence of (ADR 0060).
    incident_id: int | None = None
    related_incidents: list[int] = field(default_factory=list)


COLUMNS = (
    "SELECT a.id, a.kind, a.detector, a.level, s.signal, s.entity, a.started_at, a.ended_at,"
    " a.direction, a.peak_score, a.value, a.workload_class, a.power_profile, a.baseline, a.episode,"
    " a.context, a.expected, a.incident_id FROM anomalies a JOIN series s ON s.id = a.series_id"
)


def records_of(
    conn: psycopg.Connection,
    host: Host,
    since: datetime,
    replay_id: int | None = None,
    open_only: bool = False,
    detector: str | None = None,
    limit: int = 50,
    until: datetime | None = None,
    kind: str | None = None,
    signal: str | None = None,
    entity: str | None = None,
    incident: int | None = None,
    offset: int = 0,
    paginated: bool = False,
    exclude: int | None = None,
) -> list[RecordRow] | Page[RecordRow]:
    """Records that overlap [since, until), newest first; live ones unless a
    replay is named."""
    where = (
        " WHERE a.host_id = %(h)s AND a.replay_id IS NOT DISTINCT FROM %(r)s"
        " AND (%(exclude)s::bigint IS NULL OR a.id != %(exclude)s)"
        " AND (a.ended_at IS NULL OR a.ended_at >= %(since)s)"
        " AND (%(until)s::timestamptz IS NULL OR a.started_at < %(until)s)"
        " AND (NOT %(open)s OR a.ended_at IS NULL)"
        " AND (%(det)s::text IS NULL OR a.detector LIKE %(det)s || '%%')"
        " AND (%(kind)s::text IS NULL OR a.kind = %(kind)s)"
        " AND (%(sig)s::text IS NULL OR s.signal = %(sig)s)"
        " AND (%(ent)s::text IS NULL OR s.entity = %(ent)s)"
        " AND (%(inc)s::bigint IS NULL OR EXISTS (SELECT 1 FROM incident_records ir WHERE"
        " ir.record_id = a.id AND ir.incident_id = %(inc)s))"
    )
    values = {
        "exclude": exclude,
        "h": host.id,
        "r": replay_id,
        "since": since,
        "until": until,
        "open": open_only,
        "det": detector,
        "kind": kind,
        "sig": signal,
        "ent": entity,
        "inc": incident,
        "limit": limit,
        "offset": offset,
    }
    total = 0
    if paginated:
        total = conn.execute(
            "SELECT count(*) FROM anomalies a JOIN series s ON s.id = a.series_id" + where, values
        ).fetchone()[0]
        values["offset"] = clamp_offset(total, offset, limit)
    rows = conn.execute(
        COLUMNS + where + " ORDER BY a.started_at DESC, a.id DESC LIMIT %(limit)s OFFSET %(offset)s",
        values,
    ).fetchall()
    found = [RecordRow(*row) for row in rows]
    return Page(found, total, values["offset"], limit) if paginated else found


def record(conn: psycopg.Connection, host: Host, record_id: int) -> RecordRow | None:
    row = conn.execute(COLUMNS + " WHERE a.host_id = %s AND a.id = %s", (host.id, record_id)).fetchone()
    if row is None:
        return None
    related = conn.execute(
        "SELECT incident_id FROM incident_records WHERE record_id = %s ORDER BY incident_id", (record_id,)
    ).fetchall()
    return RecordRow(*row, related_incidents=[i for (i,) in related])
