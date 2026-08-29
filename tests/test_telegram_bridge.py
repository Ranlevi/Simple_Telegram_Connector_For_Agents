import tempfile
import unittest
from pathlib import Path

import telegram_bridge as bridge


class FileStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = bridge.Store(Path(self.temp_dir.name))
        bridge.ensure_store(self.store)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_atomic_json_round_trip(self) -> None:
        bridge.save_config(
            self.store,
            {"bot_token": "123:token", "chat_id": None, "last_update_id": 42},
        )
        self.assertEqual(bridge.load_config(self.store)["last_update_id"], 42)
        self.assertFalse(list(self.store.root.glob("telegram-bridge.json.*.tmp")))

    def test_inbox_snapshot_round_trip_and_clear(self) -> None:
        messages = [
            {
                "id": "u10",
                "update_id": 10,
                "chat_id": 123,
                "text": "hello",
            }
        ]
        bridge.write_json_atomic(self.store.inbox, messages)
        self.assertEqual(bridge.load_inbox(self.store), messages)

        bridge.write_json_atomic(self.store.inbox, [])
        self.assertEqual(bridge.load_inbox(self.store), [])

    def test_message_record_filters_chat_and_preserves_safe_fields(self) -> None:
        update = {
            "update_id": 7,
            "message": {
                "message_id": 9,
                "date": 100,
                "chat": {"id": 123, "type": "private", "title": "not copied"},
                "from": {"id": 55, "username": "alice", "phone_number": "not copied"},
                "text": "hello",
            },
        }
        record = bridge.message_record(update, 123)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["text"], "hello")
        self.assertEqual(record["from"], {"id": 55, "username": "alice"})
        self.assertNotIn("phone_number", record["from"])
        self.assertIsNone(bridge.message_record(update, 999))


if __name__ == "__main__":
    unittest.main()
