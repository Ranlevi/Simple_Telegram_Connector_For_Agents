#!/usr/bin/env python3
"""Small, file-backed Telegram bridge for one standalone Codex agent copy.

The bridge deliberately has no third-party dependencies. Run it from the
agent's root directory; all configuration and state files are kept there.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MAX_TEXT_LENGTH = 4096
SCHEMA_VERSION = 1


class BridgeError(Exception):
    """An expected configuration, state, or usage error."""


class TelegramError(BridgeError):
    """An error returned by Telegram or raised while contacting it."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Store:
    """Paths for one standalone agent copy, rooted at the current directory."""

    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()
        self.config = self.root / "telegram-bridge.json"
        self.inbox = self.root / "telegram-inbox.json"


def current_store() -> Store:
    return Store(Path.cwd())


def ensure_store(store: Store) -> None:
    store.root.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        return dict(default)
    except json.JSONDecodeError as exc:
        raise BridgeError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BridgeError(f"expected a JSON object in {path}")
    return value


def write_json_atomic(path: Path, value: Any) -> None:
    """Replace a JSON file atomically, keeping a torn write from corrupting it."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_name = handle.name
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name:
            try:
                Path(temporary_name).unlink()
            except FileNotFoundError:
                pass


def load_config(store: Store) -> dict[str, Any]:
    ensure_store(store)
    if not store.config.exists():
        raise BridgeError(
            f"{store.config.name} is missing; create it in this agent's root folder first"
        )
    config = load_json(store.config, {})
    if config and config.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise BridgeError(f"unsupported config schema in {store.config}")
    last_update_id = config.get("last_update_id", 0)
    if isinstance(last_update_id, bool) or not isinstance(last_update_id, int):
        raise BridgeError(f"last_update_id in {store.config} must be an integer")
    config["schema_version"] = SCHEMA_VERSION
    config["last_update_id"] = last_update_id
    return config


def save_config(store: Store, config: dict[str, Any]) -> None:
    saved = dict(config)
    saved["schema_version"] = SCHEMA_VERSION
    saved["last_update_id"] = int(saved.get("last_update_id", 0))
    write_json_atomic(store.config, saved)


def configured_chat_id(config: dict[str, Any]) -> int:
    chat_id = config.get("chat_id")
    if isinstance(chat_id, bool) or not isinstance(chat_id, int) or chat_id == 0:
        raise BridgeError("chat_id is missing or invalid in telegram-bridge.json")
    return chat_id


def configured_token(config: dict[str, Any]) -> str:
    token = config.get("bot_token")
    if not isinstance(token, str) or not token.strip():
        raise BridgeError("bot_token is missing from telegram-bridge.json")
    token = token.strip()
    if "PASTE" in token.upper() or "REPLACE" in token.upper():
        raise BridgeError("replace the bot_token placeholder in telegram-bridge.json")
    return token


def load_inbox(store: Store) -> list[dict[str, Any]]:
    if not store.inbox.exists():
        return []
    try:
        with store.inbox.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except json.JSONDecodeError as exc:
        raise BridgeError(f"invalid JSON in {store.inbox}: {exc}") from exc
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise BridgeError(f"expected an array of message objects in {store.inbox}")
    return value


def user_summary(user: Any) -> dict[str, Any] | None:
    if not isinstance(user, dict):
        return None
    result: dict[str, Any] = {}
    for field in ("id", "username", "first_name", "last_name"):
        if field in user:
            result[field] = user[field]
    return result or None


def message_record(update: dict[str, Any], expected_chat_id: int) -> dict[str, Any] | None:
    update_id = update.get("update_id")
    message = update.get("message")
    if isinstance(update_id, bool) or not isinstance(update_id, int) or not isinstance(message, dict):
        return None
    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("id") != expected_chat_id:
        return None

    text = message.get("text")
    content_type = "text"
    if not isinstance(text, str):
        caption = message.get("caption")
        if isinstance(caption, str):
            text = caption
            content_type = "caption"
        else:
            text = None
            ignored_fields = {"message_id", "date", "chat", "from", "sender_chat"}
            content_type = next(
                (key for key in message if key not in ignored_fields),
                "unknown",
            )

    reply_to_message_id: int | None = None
    reply = message.get("reply_to_message")
    if isinstance(reply, dict) and isinstance(reply.get("message_id"), int):
        reply_to_message_id = reply["message_id"]

    return {
        "id": f"u{update_id}",
        "update_id": update_id,
        "message_id": message.get("message_id"),
        "chat_id": expected_chat_id,
        "text": text,
        "content_type": content_type,
        "date": message.get("date"),
        "from": user_summary(message.get("from")),
        "reply_to_message_id": reply_to_message_id,
        "received_at": utc_now(),
    }


class TelegramClient:
    def __init__(self, token: str) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"

    def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        http_timeout: float = 30,
    ) -> Any:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        request = Request(
            f"{self.base_url}/{method}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=http_timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            raise TelegramError(f"Telegram returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise TelegramError("could not reach Telegram", retryable=True) from exc

        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TelegramError("Telegram returned invalid JSON", retryable=True) from exc
        if not isinstance(result, dict) or result.get("ok") is not True:
            description = result.get("description", "unknown Telegram error") if isinstance(result, dict) else "invalid Telegram response"
            error_code = result.get("error_code") if isinstance(result, dict) else None
            retryable = error_code == 429 or (isinstance(error_code, int) and error_code >= 500)
            raise TelegramError(f"Telegram {method} failed: {description}", retryable=retryable)
        return result.get("result")

    def get_me(self) -> dict[str, Any]:
        result = self.call("getMe")
        if not isinstance(result, dict):
            raise TelegramError("Telegram returned an invalid getMe result")
        return result

    def get_webhook_info(self) -> dict[str, Any]:
        result = self.call("getWebhookInfo")
        if not isinstance(result, dict):
            raise TelegramError("Telegram returned an invalid getWebhookInfo result")
        return result

    def delete_webhook(self) -> None:
        self.call("deleteWebhook", {"drop_pending_updates": False})

    def get_updates(
        self,
        *,
        offset: int | None,
        limit: int = 100,
        timeout: int = 0,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "limit": limit,
            "timeout": timeout,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = self.call("getUpdates", payload, http_timeout=max(10, timeout + 10))
        if not isinstance(result, list):
            raise TelegramError("Telegram returned an invalid getUpdates result")
        return [item for item in result if isinstance(item, dict)]

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {"message_id": reply_to_message_id}
        result = self.call("sendMessage", payload)
        if not isinstance(result, dict):
            raise TelegramError("Telegram returned an invalid sendMessage result")
        return result


def sent_summary(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "message_id": result.get("message_id"),
        "chat_id": (result.get("chat") or {}).get("id") if isinstance(result.get("chat"), dict) else None,
        "date": result.get("date"),
        "text": result.get("text"),
    }


def command_discover(store: Store, client: TelegramClient) -> int:
    """Show pending private chats so the user can fill in chat_id manually."""

    load_config(store)
    webhook_info = client.get_webhook_info()
    if webhook_info.get("url"):
        client.delete_webhook()

    updates = client.get_updates(offset=None, limit=100, timeout=0)
    chats: dict[int, dict[str, Any]] = {}
    for update in updates:
        message = update.get("message")
        if not isinstance(message, dict):
            continue
        chat = message.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        if not isinstance(chat_id, int) or isinstance(chat_id, bool):
            continue
        if chat.get("type") != "private":
            continue
        chats[chat_id] = {
            "chat_id": chat_id,
            "type": "private",
            "username": chat.get("username"),
            "first_name": chat.get("first_name"),
            "last_message_text": message.get("text"),
            "update_id": update.get("update_id"),
        }
    print(json.dumps({"chats": list(chats.values())}, ensure_ascii=False, indent=2))
    return 0


def command_receive(store: Store, client: TelegramClient, *, limit: int, timeout: int) -> int:
    config = load_config(store)
    chat_id = configured_chat_id(config)
    old_last_update_id = config["last_update_id"]
    offset: int | None = old_last_update_id + 1 if old_last_update_id else None
    updates = client.get_updates(offset=offset, limit=100, timeout=timeout)

    highest_update_id = old_last_update_id
    messages: list[dict[str, Any]] = []
    for update in updates:
        update_id = update.get("update_id")
        if isinstance(update_id, int) and not isinstance(update_id, bool):
            highest_update_id = max(highest_update_id, update_id)
        record = message_record(update, chat_id)
        if record is None:
            continue
        messages.append(record)

    # The inbox is a snapshot of this receive call, not a durable queue.
    write_json_atomic(store.inbox, messages)
    if highest_update_id != old_last_update_id:
        config["last_update_id"] = highest_update_id
        save_config(store, config)

    print(json.dumps(messages[:limit], ensure_ascii=False, indent=2))
    return 0


def command_send(
    store: Store,
    client: TelegramClient,
    *,
    text: str,
    reply_to_message_id: int | None,
) -> int:
    if not text:
        raise BridgeError("--text must not be empty")
    if len(text) > MAX_TEXT_LENGTH:
        raise BridgeError(f"--text is longer than Telegram's {MAX_TEXT_LENGTH}-character limit")

    config = load_config(store)
    chat_id = configured_chat_id(config)
    result = client.send_message(
        chat_id,
        text,
        reply_to_message_id=reply_to_message_id,
    )
    print(json.dumps(sent_summary(result), ensure_ascii=False, indent=2))
    return 0


def command_status(store: Store, client: TelegramClient) -> int:
    config = load_config(store)
    inbox = load_inbox(store)
    bot = client.get_me()
    print(
        json.dumps(
            {
                "configured": isinstance(config.get("chat_id"), int) and not isinstance(config.get("chat_id"), bool),
                "chat_id": config.get("chat_id"),
                "agent_root": str(store.root),
                "last_update_id": config["last_update_id"],
                "inbox_messages": len(inbox),
                "bot": {
                    "id": bot.get("id"),
                    "username": bot.get("username"),
                    "first_name": bot.get("first_name"),
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tg-bridge",
        description="File-backed Telegram bridge for one agent and one fixed chat.",
    )
    parser.add_argument("--version", action="version", version="tg-bridge 0.2.0")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("discover", help="list pending private chat ids for manual config entry")

    receive = commands.add_parser("receive", help="fetch messages and replace the inbox JSON snapshot")
    receive.add_argument("--limit", type=int, default=100, help="maximum pending messages to print")
    receive.add_argument("--timeout", type=int, default=0, help="Telegram long-poll timeout in seconds")

    send = commands.add_parser("send", help="send text to this agent's fixed chat")
    send.add_argument("--text", required=True, help="message text")
    send.add_argument("--reply-to", type=int, help="Telegram message id to reply to")

    commands.add_parser("status", help="show bot, cursor, and inbox status")
    return parser


def validate_args(args: argparse.Namespace) -> None:
    if args.command in {"receive"}:
        if not 0 <= args.timeout <= 50:
            raise BridgeError("--timeout must be between 0 and 50 seconds")
        if not 1 <= args.limit <= 100:
            raise BridgeError("--limit must be between 1 and 100")
def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        validate_args(args)
        store = current_store()
        config = load_config(store)
        client = TelegramClient(configured_token(config))
        if args.command == "discover":
            return command_discover(store, client)
        if args.command == "receive":
            return command_receive(store, client, limit=args.limit, timeout=args.timeout)
        if args.command == "send":
            return command_send(
                store,
                client,
                text=args.text,
                reply_to_message_id=args.reply_to,
            )
        if args.command == "status":
            return command_status(store, client)
        parser.error(f"unknown command: {args.command}")
    except TelegramError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except BridgeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
