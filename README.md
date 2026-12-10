# CardAce Telegram bot

The bot currently supports `/start` (welcome) and `/help` (list commands).

## Run locally

Run the commands from the project root. Use the existing `.venv` if it is already set up.
For a fresh checkout, create the environment with Python 3.11–3.14 and install the runtime dependencies:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Set `BOT_TOKEN` in the project-root `.env` to your bot's token from Telegram's `@BotFather`.
You can instead supply `BOT_TOKEN` through the process environment, which takes precedence.
Do not commit or share the token.

```sh
.venv/bin/python -m app.main
```

Open the bot in Telegram and send `/start`. Run only one polling instance per token.
Press Ctrl+C or send SIGTERM to stop: the bot allows up to five seconds for pending replies to finish, then closes its session.
