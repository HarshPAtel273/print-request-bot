import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot, print_desk_tz, report_windows
from miniapp_service import AppError, printer_action, state
from storage import Store, build_usage_report, ticket_prints


REQUESTER = 1001
PRINTER = 2002
REPORTER = 5005
STRANGER = 3003


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        return {"message_id": len(self.calls)}

    def sent_to(self, chat_id, method="sendMessage"):
        return [payload for name, payload in self.calls if name == method and payload.get("chat_id") == chat_id]


def ticket_data(**overrides):
    data = {
        "file_id": "f1", "file_name": "a.pdf", "file_size": 10,
        "size": "18 x 24 in", "paper": "Normal paper material", "copies": 2,
        "due_date": "2026-10-01", "destination": "Desk", "purpose": "Test",
        "files": [
            {"file_id": "f1", "file_name": "a.pdf", "file_size": 10},
            {"file_id": "f2", "file_name": "b.pdf", "file_size": 10},
        ],
    }
    data.update(overrides)
    return data


class UsageReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "requests.sqlite3")
        self.api = FakeAPI()
        self.bot = PrintBot(self.api, self.store, PRINTER)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def stamp(self, ticket_id, status, created, updated=None):
        updated = updated or created
        self.store.db.execute(
            "UPDATE tickets SET status=?, created_at=?, updated_at=? WHERE id=?",
            (status, created, updated, ticket_id))
        self.store.db.commit()

    def test_prints_multiply_copies_by_file_count(self):
        self.assertEqual(ticket_prints(ticket_data(copies=3)), 6)
        self.assertEqual(ticket_prints(ticket_data(copies=3, files=[])), 3)

    def test_collected_paper_and_closed_are_separate(self):
        collected = self.store.create_ticket(REQUESTER, None, ticket_data(paper="Canvas Art paper (art painting canvas type material)"))
        pending = self.store.create_ticket(REQUESTER, None, ticket_data(paper="Glossy Photo Paper", copies=1, files=[
            {"file_id": "g1", "file_name": "g.pdf", "file_size": 1}]))
        closed = self.store.create_ticket(REQUESTER, None, ticket_data(paper="Normal paper material"))
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.stamp(collected, "collected", now)
        self.stamp(pending, "pending", now)
        self.stamp(closed, "closed", now)
        report = self.store.usage_report(None, None, timezone.utc)
        self.assertEqual(report["collected"], 1)
        self.assertEqual(report["prints"], 4)
        self.assertEqual(report["closed"], 1)
        self.assertEqual(report["open"], 1)
        self.assertEqual(report["paper"], [{"paper": "Canvas Art paper (art painting canvas type material)", "prints": 4}])
        self.assertEqual(report["sizes"], [{"size": "18 x 24 in", "prints": 4}])
        statuses = {row["status"]: row["count"] for row in report["statuses"]}
        self.assertEqual(statuses["collected"], 1)
        self.assertEqual(statuses["pending"], 1)
        self.assertEqual(statuses["closed"], 1)

    def test_date_window_uses_created_for_submitted_and_updated_for_collected(self):
        tz = ZoneInfo("America/New_York")
        august = datetime(2026, 8, 10, 15, tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")
        september = datetime(2026, 9, 8, 12, tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")
        old = self.store.create_ticket(REQUESTER, None, ticket_data())
        recent = self.store.create_ticket(REQUESTER, None, ticket_data(paper="Glossy Photo Paper"))
        self.stamp(old, "collected", august, september)
        self.stamp(recent, "pending", september, september)
        start = datetime(2026, 9, 1, tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")
        end = datetime(2026, 10, 1, tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")
        report = build_usage_report(
            [self.store.get_ticket(old), self.store.get_ticket(recent)], start, end, desk_tz=tz)
        self.assertEqual(report["submitted"], 1)
        self.assertEqual(report["collected"], 1)
        self.assertEqual(report["prints"], 4)
        self.assertEqual(report["paper"][0]["paper"], "Normal paper material")

    def test_printer_start_menu_opens_usage_report(self):
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER}, "text": "/start"}})
        start = self.api.sent_to(PRINTER)[-1]
        self.assertIn("/report", start["text"])
        buttons = [b for row in start["reply_markup"]["inline_keyboard"] for b in row]
        self.assertIn("report", [b.get("callback_data") for b in buttons])
        self.bot.handle({"callback_query": {"id": "r", "from": {"id": PRINTER}, "data": "report"}})
        self.assertIn("Usage report", self.api.sent_to(PRINTER)[-1]["text"])

    def test_main_printer_appoints_and_removes_a_reporter(self):
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "text": "/addreporter"}})
        picker = self.api.sent_to(PRINTER)[-1]["reply_markup"]["keyboard"][0][0]
        self.assertEqual(picker["request_users"]["request_id"], 2)

        self.bot.handle({"message": {"chat": {"id": STRANGER, "type": "private"}, "from": {"id": STRANGER},
                                     "users_shared": {"request_id": 2, "users": [{"user_id": REPORTER, "first_name": "Alex"}]}}})
        self.assertFalse(self.bot.is_reporter(REPORTER))

        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "users_shared": {"request_id": 2, "users": [{"user_id": REPORTER, "first_name": "Alex"}]}}})
        self.assertTrue(self.bot.is_reporter(REPORTER))
        self.assertFalse(self.bot.is_printer(REPORTER))
        self.assertTrue(PrintBot(self.api, self.store, PRINTER).is_reporter(REPORTER))
        self.assertIn("/report", self.api.sent_to(REPORTER)[-1]["text"])

        self.bot.handle({"message": {"chat": {"id": REPORTER, "type": "private"}, "from": {"id": REPORTER}, "text": "/addreporter"}})
        self.assertNotIn("Add a reporter", self.api.sent_to(REPORTER)[-1]["text"])

        extra = 4004
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "users_shared": {"request_id": 1, "users": [{"user_id": extra, "first_name": "Sam"}]}}})
        self.bot.handle({"message": {"chat": {"id": extra, "type": "private"}, "from": {"id": extra}, "text": "/addreporter"}})
        self.assertNotIn("Add a reporter", self.api.sent_to(extra)[-1]["text"])

        self.bot.handle({"callback_query": {"id": "rm", "from": {"id": PRINTER}, "data": f"rmreporter:{REPORTER}"}})
        self.bot.handle({"callback_query": {"id": "yes", "from": {"id": PRINTER}, "data": f"rmreporter_yes:{REPORTER}"}})
        self.assertFalse(self.bot.is_reporter(REPORTER))

    def test_contact_after_addreporter_appoints_a_reporter(self):
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "text": "/addreporter"}})
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "contact": {"first_name": "Alex", "phone_number": "1", "user_id": REPORTER}}})
        self.assertTrue(self.bot.is_reporter(REPORTER))
        self.assertFalse(self.bot.is_printer(REPORTER))

    def test_reporter_can_open_report_but_not_the_queue(self):
        self.bot.save_reporters({REPORTER: "Alex"})
        self.bot.handle({"message": {"chat": {"id": REPORTER, "type": "private"}, "from": {"id": REPORTER}, "text": "/queue"}})
        self.assertNotIn("Printer queue", self.api.sent_to(REPORTER)[-1]["text"])
        self.bot.handle({"message": {"chat": {"id": REPORTER, "type": "private"}, "from": {"id": REPORTER}, "text": "/report"}})
        self.assertIn("Usage report", self.api.sent_to(REPORTER)[-1]["text"])
        self.bot.handle({"message": {"chat": {"id": STRANGER, "type": "private"}, "from": {"id": STRANGER}, "text": "/report"}})
        self.assertNotIn("Usage report ·", self.api.sent_to(STRANGER)[-1]["text"])

    def test_reporter_keeps_requester_access_and_cannot_change_tickets(self):
        self.bot.save_reporters({REPORTER: "Alex"})
        self.store.create_ticket(REQUESTER, None, ticket_data())
        with self.assertRaises(AppError):
            printer_action(self.bot, self.store, REPORTER, {"action": "approve", "ticket_id": 1, "detail": "Friday"})
        reporter_state = state(self.store, REPORTER, self.bot.is_printer(REPORTER), self.bot.is_reporter(REPORTER))
        self.assertEqual(reporter_state["role"], "reporter")
        self.assertIn("month", reporter_state["report"])
        self.assertIn("paper", reporter_state["report"]["month"])
        printer_state = state(self.store, PRINTER, True, False)
        self.assertEqual(printer_state["role"], "printer")
        self.assertIn("report", printer_state)
        self.bot.handle({"message": {"chat": {"id": REPORTER, "type": "private"}, "from": {"id": REPORTER}, "text": "/new"}})
        self.assertIsNotNone(self.store.get_draft(REPORTER))

    def test_report_windows_cover_this_month(self):
        windows = report_windows()
        self.assertEqual(windows["all"], (None, None))
        self.assertTrue(windows["month"][0] < windows["month"][1])
        self.assertTrue(windows["days30"][0] < windows["days30"][1])
        self.assertEqual(print_desk_tz().key, "America/New_York")


if __name__ == "__main__":
    unittest.main()
