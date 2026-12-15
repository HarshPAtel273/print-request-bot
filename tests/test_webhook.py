import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import webhook


class FakeStore:
    seen = set()
    initialized = 0
    closed = 0

    def __init__(self, url):
        self.url = url

    def initialize(self):
        type(self).initialized += 1

    def has_update(self, update_id):
        return update_id in type(self).seen

    def mark_update(self, update_id):
        type(self).seen.add(update_id)

    def get_setting(self, key):
        return None

    def close(self):
        type(self).closed += 1


class FakeBot:
    handled = []

    def __init__(self, api, store, printer_id, **kwargs):
        pass

    def handle(self, update):
        type(self).handled.append(update)


class WebhookTests(unittest.TestCase):
    def setUp(self):
        FakeStore.seen = set()
        FakeStore.initialized = 0
        FakeStore.closed = 0
        FakeBot.handled = []
        webhook._schema_ready = False
        self.env = mock.patch.dict(os.environ, {
            "TELEGRAM_WEBHOOK_SECRET": "secret-token",
            "DATABASE_URL": "postgresql://example.invalid/printbot",
            "BOT_TOKEN": "test-token",
            "PRINTER_USER_ID": "2002",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def invoke(self, data, secret):
        endpoint = webhook.handler.__new__(webhook.handler)
        body = json.dumps(data).encode()
        endpoint.headers = {"X-Telegram-Bot-Api-Secret-Token": secret,
                            "Content-Length": str(len(body))}
        endpoint.rfile = io.BytesIO(body)
        endpoint.wfile = io.BytesIO()
        status = []
        endpoint.send_response = lambda code: status.append(code)
        endpoint.send_header = lambda *_: None
        endpoint.end_headers = lambda: None
        endpoint.do_POST()
        return status[0], json.loads(endpoint.wfile.getvalue())

    def test_rejects_wrong_secret_without_touching_database(self):
        with mock.patch.object(webhook, "PostgresStore", FakeStore):
            status, body = self.invoke({"update_id": 1}, "wrong")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "forbidden")
        self.assertEqual(FakeStore.initialized, 0)

    def test_processes_once_and_acknowledges_duplicate(self):
        update = {"update_id": 123, "message": {"text": "/start"}}
        with mock.patch.object(webhook, "PostgresStore", FakeStore), \
             mock.patch.object(webhook, "PrintBot", FakeBot):
            first, _ = self.invoke(update, "secret-token")
            second, _ = self.invoke(update, "secret-token")
        self.assertEqual((first, second), (200, 200))
        self.assertEqual(FakeBot.handled, [update])
        self.assertEqual(FakeStore.initialized, 1)
        self.assertEqual(FakeStore.closed, 2)

    def test_telegram_error_is_acknowledged_not_retried(self):
        class BlockedBot(FakeBot):
            def handle(self, update):
                raise webhook.TelegramError("Forbidden: bot was blocked by the user")

        update = {"update_id": 456, "message": {"text": "/start"}}
        with mock.patch.object(webhook, "PostgresStore", FakeStore), \
             mock.patch.object(webhook, "PrintBot", BlockedBot):
            status, _ = self.invoke(update, "secret-token")
        self.assertEqual(status, 200)
        self.assertIn(456, FakeStore.seen)

    def test_unexpected_error_still_asks_telegram_to_retry(self):
        class BrokenBot(FakeBot):
            def handle(self, update):
                raise RuntimeError("database went away")

        update = {"update_id": 789, "message": {"text": "/start"}}
        with mock.patch.object(webhook, "PostgresStore", FakeStore), \
             mock.patch.object(webhook, "PrintBot", BrokenBot):
            status, _ = self.invoke(update, "secret-token")
        self.assertEqual(status, 500)
        self.assertNotIn(789, FakeStore.seen)


if __name__ == "__main__":
    unittest.main()
