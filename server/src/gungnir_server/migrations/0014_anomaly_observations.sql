-- Opening values remain immutable. Detection observations have their own clock.
ALTER TABLE anomalies ADD COLUMN observations_tracked boolean NOT NULL DEFAULT false;
CREATE TABLE anomaly_observations (
    anomaly_id bigint NOT NULL REFERENCES anomalies ON DELETE CASCADE,
    at timestamptz NOT NULL,
    valid_until timestamptz NOT NULL CHECK (valid_until > at),
    value double precision NOT NULL,
    PRIMARY KEY (anomaly_id, at)
);
CREATE INDEX anomaly_observations_time ON anomaly_observations (at);
