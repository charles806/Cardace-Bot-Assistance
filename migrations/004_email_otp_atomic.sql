BEGIN;

CREATE UNIQUE INDEX otp_records_pending_unique
    ON otp_records (account_id, recipient)
    WHERE status = 'pending';

COMMIT;
