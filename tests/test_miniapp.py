import hashlib
import hmac
import json
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot
from miniapp_service import AppError, finish_upload, printer_action, send_original, state, submit_request, verify_init_data
from storage import Store


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        return {"message_id": len(self.calls)}


def signed_data(user_id=1001, auth_date=None, token="test-token"):
    fields = {"auth_date": str(auth_date or int(time.time())), "user": json.dumps({"id": user_id})}
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class MiniAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "tickets.sqlite3")
        self.api = FakeAPI()
        self.bot = PrintBot(self.api, self.store, 2002, web_app_url="https://example.com/miniapp/index.html")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_telegram_signature_and_expiry(self):
        raw = signed_data()
        self.assertEqual(verify_init_data(raw, "test-token"), 1001)
        with self.assertRaises(AppError):
            verify_init_data(raw.replace("1001", "2002"), "test-token")
        with self.assertRaises(AppError):
            verify_init_data(signed_data(auth_date=int(time.time()) - 90000), "test-token")

    def test_upload_opens_app_and_server_requires_review(self):
        self.bot.handle_message({"chat": {"type": "private"}, "from": {"id": 1001}, "text": "/new"})
        self.bot.handle_message({"chat": {"type": "private"}, "from": {"id": 1001},
                                 "document": {"file_id": "original-file", "file_name": "poster.pdf", "file_size": 250000000}})
        self.bot.handle_message({"chat": {"type": "private"}, "from": {"id": 1001},
                                 "document": {"file_id": "image-file", "file_name": "poster.png", "file_size": 5000000}})
        self.assertEqual(self.store.get_draft(1001)["step"], "file")
        requester_state = state(self.store, 1001, False)
        self.assertEqual([f["file_name"] for f in requester_state["draft"]["data"]["files"]],
                         ["poster.pdf", "poster.png"])
        self.assertNotIn("file_id", str(requester_state))
        finish_upload(self.bot, self.store, 1001)
        self.assertEqual(self.store.get_draft(1001)["step"], "size")
        self.assertTrue(any("web_app" in button for method, call in self.api.calls if method == "sendMessage"
                            for row in call.get("reply_markup", {}).get("inline_keyboard", []) for button in row))
        payload = {"size": "18 x 24 in", "paper": "Glossy Photo Paper", "copies": "3",
                   "due_date": (date.today() + timedelta(days=7)).isoformat(),
                   "destination": "Front desk", "purpose": "Poster", "confirm_file": True, "confirm_details": True}
        with self.assertRaises(AppError):
            submit_request(self.bot, self.store, 1001, {**payload, "confirm_details": False})
        with self.assertRaises(AppError):
            submit_request(self.bot, self.store, 1001, {**payload, "copies": "0"})
        with self.assertRaisesRegex(AppError, "separate ticket"):
            submit_request(self.bot, self.store, 1001, {**payload, "size": "25 x 30 in"})
        result = submit_request(self.bot, self.store, 1001, payload)
        self.assertEqual(result["ticket"]["status"], "pending")
        self.assertNotIn("file_id", result["ticket"])
        self.assertEqual(len(result["ticket"]["files"]), 2)
        self.assertIsNone(self.store.get_draft(1001))
        printer_state = state(self.store, 2002, True)
        self.assertEqual(printer_state["open_count"], 1)
        self.assertIn("paper", printer_state["report"]["month"])
        self.assertEqual(len(state(self.store, 3003, False)["tickets"]), 0)

        with self.assertRaises(AppError):
            printer_action(self.bot, self.store, 1001, {"action": "approve", "ticket_id": 1, "detail": "Friday"})
        with self.assertRaises(AppError):
            printer_action(self.bot, self.store, 2002, {"action": "approve", "ticket_id": 1, "detail": ""})
        printer_action(self.bot, self.store, 2002, {"action": "approve", "ticket_id": 1, "detail": "Friday 3 pm"})
        self.assertEqual(self.store.get_ticket(1)["estimated_completion"], "Friday 3 pm")
        with self.assertRaises(AppError):
            send_original(self.bot, self.store, 1001, 1)
        send_original(self.bot, self.store, 2002, 1)
        self.assertEqual([payload["document"] for method, payload in self.api.calls if method == "sendDocument"],
                         ["original-file", "image-file"])

        # No printing steps: an approved ticket goes straight to ready, and the old steps are gone.
        for gone in ("printing", "printed"):
            with self.assertRaises(AppError):
                printer_action(self.bot, self.store, 2002, {"action": gone, "ticket_id": 1})
        with self.assertRaises(AppError):  # only the printer, and pickup details are required
            printer_action(self.bot, self.store, 1001, {"action": "ready", "ticket_id": 1, "detail": "Desk"})
        with self.assertRaises(AppError):
            printer_action(self.bot, self.store, 2002, {"action": "ready", "ticket_id": 1, "detail": ""})
        result = printer_action(self.bot, self.store, 2002, {"action": "ready", "ticket_id": 1, "detail": "Front desk"})
        self.assertEqual((result["ticket"]["status"], result["ticket"]["pickup_details"]), ("ready", "Front desk"))
        printer_action(self.bot, self.store, 2002, {"action": "collected", "ticket_id": 1})
        self.assertEqual(self.store.get_ticket(1)["status"], "collected")

    def test_ticket_marked_printing_before_the_change_can_be_made_ready(self):
        self.store.save_draft(1001, "review", {"file_id": "f", "file_name": "a.pdf", "file_size": 1, "size": "18 x 24 in",
                                               "paper": "Normal paper material", "copies": 1,
                                               "due_date": (date.today() + timedelta(days=3)).isoformat(),
                                               "destination": "Desk", "purpose": "Test"})
        ticket_id = self.store.create_ticket(1001, None, self.store.get_draft(1001)["data"])
        self.store.db.execute("UPDATE tickets SET status='printing' WHERE id=?", (ticket_id,))
        self.store.db.commit()
        result = printer_action(self.bot, self.store, 2002, {"action": "ready", "ticket_id": ticket_id, "detail": "Desk"})
        self.assertEqual(result["ticket"]["status"], "ready")


if __name__ == "__main__":
    unittest.main()
