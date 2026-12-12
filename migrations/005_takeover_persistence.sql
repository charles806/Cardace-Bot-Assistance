BEGIN;

CREATE TABLE IF NOT EXISTS gmail_oauth_tokens (
    owner_id bigint NOT NULL,
    email text NOT NULL,
    token_json text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, email)
);

CREATE TABLE IF NOT EXISTS oauth_states (
    state text PRIMARY KEY,
    owner_id bigint NOT NULL,
    email text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS email_batches (
    id uuid PRIMARY KEY,
    owner_id bigint NOT NULL,
    source text NOT NULL DEFAULT 'telegram',
    total_submitted integer NOT NULL DEFAULT 0 CHECK (total_submitted >= 0),
    accepted_count integer NOT NULL DEFAULT 0 CHECK (accepted_count >= 0),
    invalid_count integer NOT NULL DEFAULT 0 CHECK (invalid_count >= 0),
    duplicate_count integer NOT NULL DEFAULT 0 CHECK (duplicate_count >= 0),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'completed', 'partial', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS email_batches_owner_created ON email_batches (owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS email_batch_items (
    id uuid PRIMARY KEY,
    batch_id uuid NOT NULL REFERENCES email_batches (id) ON DELETE CASCADE,
    owner_id bigint NOT NULL,
    raw_email text NOT NULL,
    normalized_email text NOT NULL,
    account_id uuid REFERENCES email_accounts (id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (
        status IN (
            'queued', 'invalid', 'duplicate', 'email_submitted',
            'awaiting_otp', 'otp_received', 'verified', 'completed', 'failed'
        )
    ),
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS email_batch_items_batch ON email_batch_items (batch_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS email_batch_items_owner_active
    ON email_batch_items (owner_id, normalized_email)
    WHERE status IN ('queued', 'email_submitted', 'awaiting_otp', 'otp_received', 'verified', 'completed');

CREATE TABLE IF NOT EXISTS registration_jobs (
    id uuid PRIMARY KEY,
    owner_id bigint NOT NULL,
    test_registration_id text NOT NULL,
    email_account_id uuid NOT NULL REFERENCES email_accounts (id) ON DELETE CASCADE,
    email_address text,
    state text NOT NULL CHECK (
        state IN (
            'pending', 'email_assigned', 'awaiting_otp', 'otp_received',
            'verification_pending', 'referral_pending', 'completed', 'failed'
        )
    ),
    referral_code text,
    device_run_id text,
    error text,
    manual_action_required boolean NOT NULL DEFAULT false,
    evidence_summary text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS registration_jobs_owner_created ON registration_jobs (owner_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS registration_jobs_active_account
    ON registration_jobs (email_account_id)
    WHERE state NOT IN ('completed', 'failed');

COMMIT;
