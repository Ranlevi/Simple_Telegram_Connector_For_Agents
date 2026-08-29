# Telegram bridge operating instructions

Use the CLI from this folder when communicating through the agent's fixed Telegram chat.

## Receive messages

Run:

```powershell
python .\telegram_bridge.py receive
```

The command fetches messages that arrived since the previous receive and
replaces `telegram-inbox.json` with that batch. It also prints the same JSON to
standard output. An empty successful receive writes:

```json
[]
```

You may use a bounded long poll when appropriate:

```powershell
python .\telegram_bridge.py receive --timeout 10
```

Read `telegram-inbox.json` before the next `receive` call. The inbox is a
temporary snapshot, not a history or queue. There is no acknowledgement
command. If information must be retained, copy it into the agent's normal
workspace or notes before receiving again.

## Send messages

Send text to the configured Telegram chat with:

```powershell
python .\telegram_bridge.py send --text 'Your message here'
```

To reply to a specific Telegram message, provide its message ID:

```powershell
python .\telegram_bridge.py send --reply-to 42 --text 'Reply text'
```

The chat destination is fixed by the configuration. Do not attempt to provide
another chat ID on the command line.

## Check status

Run:

```powershell
python .\telegram_bridge.py status
```

This reports the bot identity, configured chat ID, update cursor, and number of
messages in the current inbox snapshot.

## Normal communication loop

1. Run `receive`.
2. Read and interpret `telegram-inbox.json`.
3. Perform the requested work.
4. Use `send` when a Telegram response or progress update is needed.
5. Preserve any information needed beyond the next receive in the agent's
   normal workspace.

The configuration file and its `last_update_id` field are managed by the
bridge. Do not edit them during normal operation. Only one bridge process is
expected to run for this agent at a time.
