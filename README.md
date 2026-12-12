CardAce Telegram bot
The owner can use `/start`, `/help`, `/run demo`, `/status <id>`, `/jobs`, `/email`, `/email_add <provider> <address>`, `/email_del <address>`, `/alias_add <account|address> <alias>`, `/alias_del <account|address> <alias>`, `/email_status`, `/email_connect <address> [code]`, `/otp <address>`, `/batch_add <emails...>`, `/batch_status <batch_id>`, `/batches`, `/device_status`, `/register_test <email>`, `/registration_status <job_id>`, and `/registration_cancel <job_id>` in their private Telegram chat. The demo does not access CardAce.

Run locally
Run the commands from the project root. Use the existing .venv if it is already set up. For a fresh checkout, create the environment with Python 3.14 and install the runtime dependencies:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Keep the BotFather `BOT_TOKEN` in the project-root `.env`, set `OWNER_TELEGRAM_ID` to your numeric Telegram user ID, and keep **one** `DATABASE_URL`: your existing Neon PostgreSQL connection string with TLS. The bot and manual schema migrations use that same URL. Environment variables take precedence. Do not commit or share credentials.

## Database setup

Stop old public bot instances and queue consumers before upgrading. Migrations are manual and never run at bot startup. With `DATABASE_URL` exported in the shell, run the applicable commands once against the intended Neon branch. The database role in that URL must be allowed to change the schema.

- **Existing database with `001_demo_jobs.sql` already applied:** run only `PGDATABASE="${DATABASE_URL:?export DATABASE_URL first}" psql -X -v ON_ERROR_STOP=1 -f migrations/002_owner_engine.sql`.
- **Empty database:** run the same command with `migrations/001_demo_jobs.sql` first, then with `migrations/002_owner_engine.sql`.
- **Email/network schema:** after the job migrations, run `PGDATABASE="${DATABASE_URL:?export DATABASE_URL first}" psql -X -v ON_ERROR_STOP=1 -f migrations/003_email_network.sql`.
- **OTP atomicity:** then run the same command with `migrations/004_email_otp_atomic.sql`.
- **Takeover persistence (OAuth tokens, batch intake, registration jobs):** then run the same command with `migrations/005_takeover_persistence.sql`.

The upgrade retains both existing tables, job IDs, statuses, and notification receipts. It replaces the one-running-job index with an owner-scoped transactional concurrency limit; jobs belonging to anyone else are not processed or exposed.
Email/network schema also adds migration `004_email_otp_atomic.sql`, which enforces at most one pending OTP per account and recipient, and `email_messages.claim` makes OTP processing atomic across concurrent workers.

## Start the bot

Use `.venv/bin/python -m app.main poll` for polling, with only one instance per token. Open the bot in Telegram and send `/start`. Polling never removes an active webhook automatically. For webhook mode, set `WEBHOOK_SECRET` and use `.venv/bin/python -m app.main` behind HTTPS; the existing `/telegram/webhook` and `/healthz` paths are retained.

One long-lived process runs the bot and its background workers. `JOB_CONCURRENCY` defaults to 1; `JOB_MAX_ATTEMPTS` defaults to 3. Jobs and notification retries persist in Neon across restarts. While idle, workers wait for a submission or the next database deadline instead of querying Neon every second. Final messages are at least once: a crash after Telegram accepts one can cause a duplicate, but does not rerun a completed job. Press Ctrl+C or send SIGTERM for a graceful stop.

## Gmail OAuth setup (required for real Gmail access)

Real Gmail access is not enabled without these Google Cloud credentials. Configure:

1. Create a Google Cloud project and enable the Gmail API (console.cloud.google.com/apis/library/gmail.googleapis.com).
2. Configure the OAuth consent screen (External; add the scope `https://www.googleapis.com/auth/gmail.readonly`).
3. Create an OAuth 2.0 Client ID of type **Desktop app**. Note the client id and client secret.
4. Set `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET` and `GMAIL_REDIRECT_URI` in `.env`. The redirect URI only has to match the one used for the authorization code exchange.
5. Obtain initial tokens once via the authorization code flow (`build_authorization_url` + `exchange_code_for_tokens` in `app/email/oauth.py`), then store them with `CredentialStore` (file mode 0600, path from `GMAIL_TOKEN_FILE`).

Access tokens are refreshed from the stored refresh token via `refresh_access_token` (grant `refresh_token`); expired tokens are never used. Credentials are never logged (redaction covers `secret`/`token`/`access_token`/`refresh_token`/`otp`/`password`/`credentials`/`authorization`).

## Environment variables reference

See `.env.example` for the complete list:
- **Required for webhook/production:** `BOT_TOKEN`, `OWNER_TELEGRAM_ID`, `DATABASE_URL`, `WEBHOOK_SECRET`
- **Optional runtime/limits:** `APP_MODE` (`auto` | `serverless` | `worker`), `JOB_CONCURRENCY`, `JOB_MAX_ATTEMPTS`, `MAX_EMAILS_PER_IP`, `OTP_EXPIRY_MINUTES`, `NETWORK_ALLOCATION_ENABLED`
- **Optional Gmail OAuth:** `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REDIRECT_URI`, `GMAIL_TOKEN_FILE`
- **Optional IMAP:** `IMAP_HOST`, `IMAP_PORT`, `IMAP_USERNAME`, `IMAP_PASSWORD`
- **Optional iPhone device host:** `DEVICE_HOST_URL`, `DEVICE_HOST_TOKEN`, `CARDACE_BUNDLE_ID`, `CARDACE_REFERRAL_CODE` (see `docs/IPHONE_DEVICE_HOST.md`)
