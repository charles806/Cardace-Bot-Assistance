
BEGIN;

CREATE TABLE IF NOT EXISTS gmail_oauth_credentials (
    id UUID PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    email TEXT NOT NULL,
    encrypted_tokens TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT gmail_oauth_credentials_owner_email_unique
        UNIQUE (owner_id, email)
);

CREATE INDEX IF NOT EXISTS gmail_oauth_credentials_owner_idx
    ON gmail_oauth_credentials (owner_id);

COMMIT;
