# CardAce demo jobs

Any Telegram user can message the bot privately and submit `/run demo`. The bot returns a job ID and sends a final message. Only the user who submitted the job can see its status and result with `/status <id>`. `/start` and `/help` remain available. The demo does not access CardAce or perform external automation.

## Setup

Use Python 3.14. The FastAPI webhook and private Vercel Queues subscribers share one Python project; Neon PostgreSQL owns all persistent state. No polling process, Redis, or paid worker is required for the low-volume personal prototype.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Set the following in Vercel's **Production** environment and in a local `.env` when needed. Use `.env.example` as a checklist; do not overwrite an existing token. Process environment variables take precedence.

| Setting | Value |
| --- | --- |
| `BOT_TOKEN` | Token from BotFather. Use a different bot and database for development or previews. |
| `DATABASE_URL` | Neon pooled PostgreSQL URL with TLS enabled. The runtime needs `SELECT`, `INSERT`, and `UPDATE` on the two application tables, not schema ownership. |
| `WEBHOOK_SECRET` | Random Telegram-compatible secret: 16–256 letters, digits, `_` or `-`. |
| `CRON_SECRET` | Separate random secret, at least 16 characters, used by Vercel Cron. |

Generate each secret independently with `python3.14 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Do not put secrets in source control, webhook URLs, or logs.

For migrations only, set `MIGRATION_DATABASE_URL` in the ignored local `.env` to the **direct** Neon connection string for the intended branch and database, using a role that can create tables. This credential is not needed by the deployed bot.

## Deploy and verify

1. Apply `migrations/001_demo_jobs.sql` **once** to the target Neon database, using Neon's SQL Editor or `psql "$MIGRATION_DATABASE_URL" -v ON_ERROR_STOP=1 -f migrations/001_demo_jobs.sql` with a direct migration connection. Grant table access if using a separate runtime role. Migrations never run on a web request or cold start.
2. Deploy the repository root to Vercel with Python 3.14 and Vercel Queues available. `pyproject.toml` declares the FastAPI entrypoint and both private subscribers. Check the build finds `demo-runner` and `demo-notifier`; `GET /healthz` checks the web app only.
3. Stop the old polling bot. With the matching production bot credentials in your local environment, run `.venv/bin/python -m app.bot.webhook https://YOUR-PROJECT.vercel.app`. This registers the secret and preserves pending Telegram updates. Do not register the production token on preview URLs.
4. Message the bot privately with `/run demo`, then `/status <id>`. Expect `completed` and a final Telegram message. Another user looking up that ID must see `Job not found.`

For local HTTP development run `.venv/bin/python -m app.main` and open `http://127.0.0.1:8000/healthz`. This now runs a webhook server, **not** Telegram polling or an in-process worker. Full delivery requires a configured queue transport and PostgreSQL; a localhost health check alone does not exercise either.

## Execution and recovery

- The webhook validates Telegram's secret, commits the job, then publishes its ID. If publishing fails, HTTP 503 lets Telegram retry; the unique update ID returns the original job rather than creating another.
- A job moves `pending → running → completed/failed`. Both the queue and a PostgreSQL constraint limit execution to one demo at a time. A claim lasts 90 seconds; the task deadline is 30 seconds. Transient failures retry after 15 and 30 seconds, up to three actual attempts. A stale attempt cannot overwrite a newer result.
- Finishing a job creates its notification in the **same transaction**. Network failures and Telegram rate limits retry delivery without rerunning the job; blocked chats are marked undeliverable. Delivery is at least once: a crash after Telegram accepts a message but before the receipt is recorded can result in a duplicate final message with the same job ID.
- Vercel Hobby cron calls `GET /internal/recover` daily (04:00 UTC scheduling hour). It republishes up to 25 overdue jobs and 25 unsent notifications per call, prioritizing expired running jobs. For earlier recovery, call the same route with `Authorization: Bearer <CRON_SECRET>`. The daily scan is a fallback, not the normal dispatch path.
- Search function logs by `job_id` for attempts, outcomes and notification retries. If work stalls, inspect overdue `jobs`, pending `job_notifications`, and Neon/Vercel quotas. Free tiers and the Queues beta provide no latency guarantee. No real CardAce tasks are registered.
