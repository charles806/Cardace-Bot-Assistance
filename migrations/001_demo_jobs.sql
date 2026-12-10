BEGIN;

CREATE TABLE jobs (
    id uuid PRIMARY KEY,
    telegram_update_id bigint NOT NULL UNIQUE,
    owner_id bigint NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    ready_at timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    outcome text,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CHECK ((status = 'running') = (lease_until IS NOT NULL)),
    CHECK ((status IN ('completed', 'failed')) = (finished_at IS NOT NULL)),
    CHECK ((status IN ('completed', 'failed')) = (outcome IS NOT NULL))
);

CREATE UNIQUE INDEX jobs_one_running ON jobs ((true)) WHERE status = 'running';
CREATE INDEX jobs_ready ON jobs (ready_at) WHERE status = 'pending';

CREATE TABLE job_notifications (
    job_id uuid PRIMARY KEY REFERENCES jobs (id),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sent', 'undeliverable')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    due_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX job_notifications_due ON job_notifications (due_at) WHERE state = 'pending';

COMMIT;
