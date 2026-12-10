-- Preserve the advice actually given, including its provenance. Existing
-- incidents have no saved advisory; do not reinterpret historical evidence.
ALTER TABLE incidents ADD COLUMN advisories jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(advisories) = 'array');
