CardAce Telegram bot
The owner can use `/start` (welcome), `/help` (list commands), `/run demo` (submit a harmless job), `/status <id>` (check a job), `/jobs` (list jobs), `/email` (list email accounts), `/email_add <provider> <address>`, `/email_del <address>`, `/alias_add <account|address> <alias>`, `/alias_del <account|address> <alias>`, `/email_status`, `/email_connect <address>`, and `/otp <address>` in their private Telegram chat. The demo does not access CardAce.

Run locally
Run the commands from the project root. Use the existing .venv if it is already set up. For a fresh checkout, create the environment with Python 3.13 and install the runtime dependencies:

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -e .
```

Keep the BotFather `BOT_TOKEN` in the project-root `.env`, set `OWNER_TELEGRAM_ID` to your numeric Telegram user ID, and keep **one** `DATABASE_URL`: your existing Neon PostgreSQL connection string with TLS. The bot and manual schema migrations use that same URL. Environment variables take precedence. Do not commit or share credentials.

Webhook mode also requires these variables:

| Variable | Purpose |
| --- | --- |
| `WEBHOOK_SECRET` | Telegram `secret_token`; 16-256 characters, `A-Z a-z 0-9 _ -` |
| `GMAIL_CLIENT_ID` | Google OAuth client ID |
| `GMAIL_CLIENT_SECRET` | Google OAuth client secret |
| `GMAIL_REDIRECT_URI` | Exact public callback, e.g. `https://cardace-bot-assistance.vercel.app/gmail/oauth/callback` |
| `GMAIL_TOKEN_ENCRYPTION_KEY` | Fernet key used to encrypt stored Gmail tokens |

Generate the encryption key once and use the same value everywhere:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Database setup

Stop old public bot instances and queue consumers before upgrading. Migrations are manual and never run at bot startup. With `DATABASE_URL` exported in the shell, run the applicable commands once against the intended Neon branch. The database role in that URL must be allowed to change the schema.

- **Existing database with `001_demo_jobs.sql` already applied:** run only `PGDATABASE="${DATABASE_URL:?export DATABASE_URL first}" psql -X -v ON_ERROR_STOP=1 -f migrations/002_owner_engine.sql`.
- **Empty database:** run the same command with `migrations/001_demo_jobs.sql` first, then with `migrations/002_owner_engine.sql`.
- **Email/network schema:** after the job migrations, run `PGDATABASE="${DATABASE_URL:?export DATABASE_URL first}" psql -X -v ON_ERROR_STOP=1 -f migrations/003_email_network.sql`.
- **OTP atomicity:** then run the same command with `migrations/004_email_otp_atomic.sql`.
- **Gmail credentials:** then run the same command with `migrations/005_gmail_credentials.sql`. This creates `gmail_oauth_credentials`; it is safe to re-run.

To see which migrations are already applied, inspect the tables with `psql "$DATABASE_URL" -c '\dt'`. Never drop or reset an existing table to "fix" a deployment.

The upgrade retains both existing tables, job IDs, statuses, and notification receipts. It replaces the one-running-job index with an owner-scoped transactional concurrency limit; jobs belonging to anyone else are not processed or exposed.
Email/network schema also adds migration `004_email_otp_atomic.sql`, which enforces at most one pending OTP per account and recipient, and `email_messages.claim` makes OTP processing atomic across concurrent workers.

## Start the bot

Use `.venv/bin/python -m app.main poll` for polling, with only one instance per token. Open the bot in Telegram and send `/start`. Polling never removes an active webhook automatically. For webhook mode, set `WEBHOOK_SECRET` and use `.venv/bin/python -m app.main` behind HTTPS; `/telegram/webhook`, `/healthz` and `/readyz` are available.

One long-lived process runs the bot and its background workers. `JOB_CONCURRENCY` defaults to 1; `JOB_MAX_ATTEMPTS` defaults to 3. Jobs and notification retries persist in Neon across restarts. While idle, workers wait for a submission or the next database deadline instead of querying Neon every second. Final messages are at least once: a crash after Telegram accepts one can cause a duplicate, but does not rerun a completed job. Press Ctrl+C or send SIGTERM for a graceful stop.

## Deploy to Vercel

Deployment uses the normal Git flow; the Vercel project is already linked to `charles806/Cardace-Bot-Assistance`.

1. Commit your changes.
2. `git push` a branch to get a preview deployment, or push to `main` for production.
3. Vercel installs dependencies from `pyproject.toml`, loads the ASGI app from `api.index:app` (declared in `[tool.vercel]`), and routes every request to it.
4. Add every variable from the table above to the Vercel project (Production and Preview), then redeploy so the running function picks them up.

Serverless functions cannot keep background worker loops alive, so `app/runtime.py` detects `VERCEL=1` and drains a bounded amount of queued work inside each webhook request instead. A local process still runs the normal loops.

After a deployment, check `GET /healthz` (liveness) and `GET /readyz` (database connectivity). Do not treat a successful build as proof that the bot works; send `/start` and check `/email_status` as well.

## Gmail OAuth setup (required for real Gmail access)

Real Gmail access is not enabled without these Google Cloud credentials. Configure:

1. Create a Google Cloud project and enable the Gmail API (console.cloud.google.com/apis/library/gmail.googleapis.com).
2. Configure the OAuth consent screen (External; add the scope `https://www.googleapis.com/auth/gmail.readonly`). Add the Google account you will connect as a test user while the app is unverified.
3. Create an OAuth 2.0 Client ID of type **Web application** and register the exact redirect URI from `GMAIL_REDIRECT_URI`.
4. Set `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REDIRECT_URI` and `GMAIL_TOKEN_ENCRYPTION_KEY` locally and in Vercel.
5. Add the address with `/email_add gmail <address>`, then run `/email_connect <address>` and open the returned link in a browser. Sign in with that same Google account.

The callback verifies the signed state (owner, email, expiry) and Google's userinfo response before writing anything. Tokens are encrypted with Fernet and stored only in the PostgreSQL `gmail_oauth_credentials` table; refresh tokens are preserved across access-token refreshes, and the local JSON token file is no longer used. Credentials are never logged (redaction covers `secret`/`token`/`access_token`/`otp`/`password`/`credentials`).
