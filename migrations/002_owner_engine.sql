BEGIN;

ALTER TABLE jobs ADD COLUMN kind text NOT NULL DEFAULT 'demo' CHECK (kind = 'demo');

CREATE INDEX jobs_owner_ready ON jobs (owner_id, ready_at) WHERE status = 'pending';
CREATE INDEX jobs_owner_leased ON jobs (owner_id, lease_until) WHERE status = 'running';
DROP INDEX jobs_one_running;

COMMIT;
