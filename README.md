# Telegram bridge for Codex agents

This is a small, dependency-free CLI. Each agent gets its own standalone copy
of the program and a root-level configuration and inbox snapshot:

```text
agent-x/
  telegram_bridge.py
  telegram-bridge.json   # bot token, fixed chat id, update cursor
  telegram-inbox.json    # messages fetched by the last receive call
```

The current working directory is the agent identity. There is no shared state,
database, acknowledgement protocol, lock, or central poller. The caller must
ensure that only one bridge process runs for an agent at a time. Use one
Telegram bot and one private chat per agent.

A copy-ready standalone bundle is in `agent-template/`.

## Configuration

Copy the bundle into the agent's root and edit `telegram-bridge.json`:

```json
{
  "bot_token": "PASTE_BOTFATHER_TOKEN_HERE",
  "chat_id": null,
  "last_update_id": 0
}
```

Fill in `bot_token` and `chat_id`. Leave `last_update_id` at `0`; the program
updates it automatically. The chat ID must be a JSON number, not a quoted
string.

For a private chat, send any message to the bot first, then run:

```powershell
python .\telegram_bridge.py discover
```

Copy the returned `chat_id` into `telegram-bridge.json`. `discover` does not
advance the local update cursor.

For simplicity, the config contains the bot token in plaintext. Keep the
standalone agent folder private, do not commit or sync its config, and do not
initialize a token inside this source repository or a shared Google Drive
folder. The included `.gitignore` excludes runtime files.

## Telegram setup

1. Open Telegram and start a conversation with `@BotFather`.
2. Send `/newbot` and follow the prompts. Choose a unique bot username ending
   in `bot`.
3. Copy the token into `telegram-bridge.json`.
4. Open the new bot and send it a message.
5. Run `discover`, fill in the returned `chat_id`, and start using the agent.

Repeat with a different bot and a different agent root for every other agent.

## Agent commands

Run these from the relevant agent root:

```powershell
# Fetch updates and replace telegram-inbox.json with this batch.
python .\telegram_bridge.py receive

# Send to this agent's fixed chat.
python .\telegram_bridge.py send --text 'The scheduled task completed.'

# Inspect connectivity, cursor, and inbox status.
python .\telegram_bridge.py status
```

`receive` always replaces the inbox after a successful Telegram response. An
empty response writes `[]`. The agent is responsible for reading the snapshot
before the next `receive` call. A scheduler can use `receive --timeout 10` for
a bounded long poll.

## Codex approval rules

The bridge itself does not change Codex's approval policy. Add narrowly scoped
Codex `allow` rules for the exact `receive`, `send`, and `status` commands that
scheduled agents may use. Do not globally allow arbitrary network commands.
