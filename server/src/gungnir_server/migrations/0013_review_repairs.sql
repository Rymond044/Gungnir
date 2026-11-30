-- Invalidation is shared by detection and chart readers, including rebuilt hours.
CREATE TABLE baseline_versions (
    host_id integer PRIMARY KEY REFERENCES hosts ON DELETE CASCADE,
    revision bigint NOT NULL DEFAULT 0
);
ALTER TABLE anomalies ADD COLUMN observed_until timestamptz;
UPDATE anomalies SET observed_until = coalesce(ended_at, started_at);
-- Existing incident windows that still have raw data can now survive expiry.
INSERT INTO kept_ranges (host_id, since, until, reason)
SELECT i.host_id, i.opened_at - interval '6 hours',
       coalesce(i.closed_at, i.last_harm_at) + interval '2 minutes', 'incident ' || i.id
FROM incidents i WHERE i.replay_id IS NULL
AND coalesce(i.closed_at, i.last_harm_at) >= now() - interval '90 days'
AND NOT EXISTS (SELECT 1 FROM kept_ranges k WHERE k.host_id = i.host_id AND k.reason = 'incident ' || i.id);

-- A record may support more than one incident, including causal lookback.
CREATE TABLE incident_records (
    incident_id bigint NOT NULL REFERENCES incidents ON DELETE CASCADE,
    record_id bigint NOT NULL REFERENCES anomalies ON DELETE CASCADE,
    causal boolean NOT NULL DEFAULT false,
    PRIMARY KEY (incident_id, record_id)
);
INSERT INTO incident_records (incident_id, record_id)
SELECT incident_id, id FROM anomalies WHERE incident_id IS NOT NULL;
CREATE INDEX incident_records_record ON incident_records (record_id);
-- Reuse saved explanation references, without rerunning historical diagnosis.
INSERT INTO incident_records (incident_id, record_id, causal)
SELECT DISTINCT h.incident_id, a.id, true FROM hypotheses h
JOIN incidents i ON i.id = h.incident_id
CROSS JOIN LATERAL jsonb_array_elements(
    CASE WHEN jsonb_typeof(h.tree->'symptoms') = 'array' THEN h.tree->'symptoms' ELSE '[]'::jsonb END
) symptom
JOIN anomalies a ON a.id = CASE
    WHEN symptom->'evidence'->>'id' ~ '^[0-9]+$' THEN (symptom->'evidence'->>'id')::bigint END
    AND a.host_id = i.host_id AND a.replay_id IS NOT DISTINCT FROM i.replay_id
WHERE symptom->>'status' = 'matched' AND symptom->'evidence'->>'type' = 'record'
ON CONFLICT (incident_id, record_id) DO UPDATE SET causal = true;

CREATE TABLE processes_kept (LIKE process_samples INCLUDING DEFAULTS);
ALTER TABLE processes_kept ADD PRIMARY KEY (host_id, ts, pid);
ALTER TABLE processes_kept ADD FOREIGN KEY (host_id) REFERENCES hosts ON DELETE CASCADE;
CREATE INDEX processes_kept_time ON processes_kept (host_id, ts);

ALTER TABLE actions DROP CONSTRAINT actions_outcome_check;
ALTER TABLE actions ADD CONSTRAINT actions_outcome_check
    CHECK (outcome IN ('worked', 'failed', 'nothing_to_judge', 'insufficient_data'));
ALTER TABLE actions ADD COLUMN early_outcome text
    CHECK (early_outcome IN ('worked', 'failed', 'nothing_to_judge', 'insufficient_data'));
ALTER TABLE actions ADD COLUMN early_at timestamptz;
