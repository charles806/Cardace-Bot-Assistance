BEGIN;

CREATE TABLE email_accounts (
    id uuid PRIMARY KEY,
    owner_id bigint NOT NULL,
    provider text NOT NULL CHECK (provider IN ('gmail', 'outlook', 'imap')),
    email text NOT NULL,
    credentials_ref text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, email)
);

CREATE TABLE email_aliases (
    id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES email_accounts (id) ON DELETE CASCADE,
    alias text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (account_id, alias)
);

CREATE TABLE email_messages (
    id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES email_accounts (id) ON DELETE CASCADE,
    provider_message_id text NOT NULL,
    folder text,
    sender text,
    subject text,
    recipient text,
    received_at timestamptz,
    processed boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (account_id, provider_message_id)
);

CREATE INDEX email_messages_account_received ON email_messages (account_id, received_at);

CREATE TABLE otp_records (
    id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES email_accounts (id) ON DELETE CASCADE,
    message_id uuid REFERENCES email_messages (id) ON DELETE SET NULL,
    otp_hash text NOT NULL,
    expires_at timestamptz,
    sender text,
    subject text,
    recipient text,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'used', 'expired')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX otp_records_account_recipient ON otp_records (account_id, recipient);

CREATE TABLE network_allocations (
    id uuid PRIMARY KEY,
    job_id uuid UNIQUE REFERENCES jobs (id) ON DELETE SET NULL,
    public_ip text NOT NULL,
    connection_id text,
    batch_size integer NOT NULL DEFAULT 3 CHECK (batch_size > 0),
    allocated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE email_ip_assignments (
    id uuid PRIMARY KEY,
    allocation_id uuid NOT NULL REFERENCES network_allocations (id) ON DELETE CASCADE,
    email_id uuid NOT NULL REFERENCES email_accounts (id) ON DELETE CASCADE,
    assigned_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (allocation_id, email_id)
);

CREATE INDEX email_ip_assignments_ip ON email_ip_assignments (allocation_id);

CREATE OR REPLACE FUNCTION cardace_check_max_emails_per_ip() RETURNS trigger AS $$
DECLARE
    target_ip text;
    target_max integer;
    current_count integer;
BEGIN
    SELECT na.public_ip, na.batch_size INTO target_ip, target_max
    FROM network_allocations na WHERE na.id = NEW.allocation_id;
    IF target_ip IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT count(DISTINCT email_id) INTO current_count
    FROM email_ip_assignments
    WHERE allocation_id IN (SELECT id FROM network_allocations WHERE public_ip = target_ip);
    IF current_count >= target_max THEN
        RAISE EXCEPTION 'maximum % email addresses per IP allocation', target_max;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER email_ip_assignments_max_per_ip
BEFORE INSERT ON email_ip_assignments
FOR EACH ROW EXECUTE FUNCTION cardace_check_max_emails_per_ip();

COMMIT;
