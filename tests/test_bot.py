import sys
import tempfile
import unittest
from unittest import mock
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot, TelegramAPI, TelegramError
from miniapp_service import state
from storage import Store, ticket_files


REQUESTER = 1001
PRINTER = 2002
STRANGER = 3003


class FakeAPI:
    def __init__(self):
        self.calls = []

    def call(self, method, payload):
        self.calls.append((method, payload))
        return {"message_id": len(self.calls)}

    def sent_to(self, chat_id, method="sendMessage"):
        return [payload for name, payload in self.calls if name == method and payload.get("chat_id") == chat_id]


class BotFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "requests.sqlite3")
        self.api = FakeAPI()
        self.bot = PrintBot(self.api, self.store, PRINTER)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def message(self, user_id, text=None, document=None):
        msg = {"chat": {"id": user_id, "type": "private"}, "from": {"id": user_id}}
        if text is not None:
            msg["text"] = text
        if document is not None:
            msg["document"] = document
        self.bot.handle({"message": msg})

    def callback(self, user_id, data):
        self.bot.handle({"callback_query": {"id": f"cb-{len(self.api.calls)}", "from": {"id": user_id}, "data": data}})

    def create_ticket(self):
        self.message(REQUESTER, "/start art_dept")
        self.callback(REQUESTER, "new:art_dept")
        self.message(REQUESTER, document={"file_id": "telegram-original-id", "file_name": "poster.pdf", "file_size": 300000000})
        self.callback(REQUESTER, "files:done")
        for value in ("18 x 24 in", "Cardstock", "4", (date.today() + timedelta(days=7)).isoformat(), "Main office", "Conference display"):
            self.message(REQUESTER, value)
        self.callback(REQUESTER, "submit")
        return self.store.get_ticket(1)

    def share_people(self, sender, *people, request_id=1):
        users = [{"user_id": uid, "first_name": name} for uid, name in people]
        self.bot.handle({"message": {"chat": {"id": sender, "type": "private"}, "from": {"id": sender},
                                     "users_shared": {"request_id": request_id, "users": users}}})

    def test_main_printer_adds_and_removes_people_with_the_picker(self):
        second = 4004
        self.message(PRINTER, "/addprinter")
        picker = self.api.sent_to(PRINTER)[-1]["reply_markup"]["keyboard"][0][0]
        self.assertEqual(picker["request_users"]["request_id"], 1)
        self.assertFalse(picker["request_users"]["user_is_bot"])

        self.share_people(STRANGER, (second, "Sam"))  # only the main printer can add people
        self.assertFalse(self.bot.is_printer(second))
        self.share_people(PRINTER, (second, "Sam"), request_id=99)  # not our picker
        self.assertFalse(self.bot.is_printer(second))

        self.share_people(PRINTER, (second, "Sam"))
        self.assertTrue(self.bot.is_printer(second))
        self.assertTrue(self.api.sent_to(second))  # told they were added
        self.assertEqual(self.api.sent_to(PRINTER)[-1]["reply_markup"], {"remove_keyboard": True})
        # A fresh bot instance (each webhook request builds one) still sees the saved printer.
        self.assertTrue(PrintBot(self.api, self.store, PRINTER).is_printer(second))

        self.message(second, "/addprinter")  # added printers cannot manage the list
        self.assertNotIn("reply_markup", self.api.sent_to(second)[-1])
        self.message(PRINTER, "/printers")
        remove = self.api.sent_to(PRINTER)[-1]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual((remove["text"], remove["callback_data"]), ("Remove Sam", f"rmprinter:{second}"))
        self.callback(second, f"rmprinter_yes:{second}")  # not allowed for an added printer
        self.assertTrue(self.bot.is_printer(second))
        self.callback(PRINTER, f"rmprinter:{second}")  # asks first
        self.assertTrue(self.bot.is_printer(second))
        self.callback(PRINTER, f"rmprinter_yes:{second}")
        self.assertFalse(self.bot.is_printer(second))
        self.assertTrue(self.bot.is_printer(PRINTER))

    def test_shared_contact_can_add_a_printer_and_unreachable_people_are_reported(self):
        real_call = self.api.call

        def call(method, payload):
            if method == "sendMessage" and payload.get("chat_id") == 4004:
                raise TelegramError("Forbidden: bot can't initiate conversation with a user")
            return real_call(method, payload)
        self.api.call = call
        self.message(PRINTER)  # no-op text path stays quiet
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "contact": {"first_name": "Sam", "phone_number": "1", "user_id": 4004}}})
        self.assertTrue(self.bot.is_printer(4004))
        self.assertIn("/start", self.api.sent_to(PRINTER)[-1]["text"])
        self.bot.handle({"message": {"chat": {"id": PRINTER, "type": "private"}, "from": {"id": PRINTER},
                                     "contact": {"first_name": "No Account", "phone_number": "2"}}})
        self.assertIn("not linked", self.api.sent_to(PRINTER)[-1]["text"])

    def test_new_ticket_notifies_every_printer_and_both_can_work_it(self):
        second = 4004
        self.share_people(PRINTER, (second, "Sam"))
        self.api.calls.clear()
        self.create_ticket()
        for printer in (PRINTER, second):
            self.assertTrue(any("Ticket #1" in m["text"] for m in self.api.sent_to(printer)))
        self.message(second, "/queue")
        self.assertIn("#1", self.api.sent_to(second)[-1]["text"])
        self.callback(second, "act:approve:1")
        self.message(second, "Friday 3 pm")
        self.assertEqual(self.store.get_ticket(1)["status"], "approved")
        self.assertEqual(self.store.get_ticket(1)["estimated_completion"], "Friday 3 pm")
        self.assertTrue(state(self.store, second, self.bot.is_printer(second))["role"] == "printer")

    def test_added_printer_cannot_submit_requests(self):
        self.share_people(PRINTER, (4004, "Sam"))
        self.message(4004, "/new")
        self.assertIsNone(self.store.get_draft(4004))

    GROUP = {"id": -100200, "type": "supergroup"}
    MEMBER = 6006  # in the group but not a printer

    def set_group(self, thread=None):
        msg = {"chat": self.GROUP, "from": {"id": PRINTER}, "text": "/setgroup"}
        if thread:
            msg.update(message_thread_id=thread, is_topic_message=True)
        self.bot.handle({"message": msg})

    def group_tap(self, user_id, data, chat=None, thread=None):
        message = {"chat": chat or self.GROUP}
        if thread:
            message.update(message_thread_id=thread, is_topic_message=True)
        self.bot.handle({"callback_query": {"id": "g", "from": {"id": user_id, "first_name": "Riley"},
                                            "data": data, "message": message}})

    def group_say(self, user_id, text, thread=None, reply=True):
        msg = {"chat": self.GROUP, "from": {"id": user_id, "first_name": "Riley"}, "text": text}
        if reply:
            msg["reply_to_message"] = {"from": {"is_bot": True}}
        if thread:
            msg.update(message_thread_id=thread, is_topic_message=True)
        self.bot.handle({"message": msg})

    def test_group_receives_new_tickets_and_only_printers_can_choose_the_group(self):
        self.bot.handle({"message": {"chat": self.GROUP, "from": {"id": STRANGER}, "text": "/setgroup"}})
        self.assertIsNone(self.bot.group_chat_id())  # a non-printer cannot choose the group
        self.set_group()
        self.assertEqual(self.bot.group_chat_id(), -100200)
        self.assertIn("Everyone in this group", self.api.sent_to(-100200)[-1]["text"])

        self.api.calls.clear()
        self.create_ticket()
        posted = self.api.sent_to(-100200)[-1]
        self.assertIn("poster.pdf", posted["text"])
        self.assertIn("Conference display", posted["text"])
        self.assertNotIn("telegram-original-id", str(posted))  # file IDs never go in a post
        self.assertEqual(posted["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "ticket:1")

        self.bot.handle({"message": {"chat": self.GROUP, "from": {"id": STRANGER}, "text": "/unsetgroup"}})
        self.assertEqual(self.bot.group_chat_id(), -100200)
        self.bot.handle({"message": {"chat": self.GROUP, "from": {"id": PRINTER}, "text": "/unsetgroup"}})
        self.assertIsNone(self.bot.group_chat_id())

    def test_anyone_in_the_group_sees_the_full_ticket_there(self):
        self.set_group(thread=77)
        self.create_ticket()
        self.api.calls.clear()
        self.group_tap(self.MEMBER, "ticket:1", thread=77)
        view = self.api.sent_to(-100200)[-1]
        self.assertEqual(view["message_thread_id"], 77)
        for detail in ("poster.pdf", "18 x 24 in", "Cardstock", "Copies: 4", "Main office", "Conference display", "Pending approval"):
            self.assertIn(detail, view["text"])
        labels = [b["text"] for row in view["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(labels, ["Approve", "Return with reason", "Send files here"])
        self.assertFalse(self.api.sent_to(-100200, "sendDocument"))  # files only on request
        self.assertFalse(self.api.sent_to(self.MEMBER))  # nothing goes to their private chat

        self.group_tap(self.MEMBER, "gfiles:1", thread=77)
        doc = self.api.sent_to(-100200, "sendDocument")[-1]
        self.assertEqual((doc["document"], doc["message_thread_id"]), ("telegram-original-id", 77))

    def test_group_members_change_status_and_typed_answers_come_from_replies(self):
        self.set_group()
        self.create_ticket()
        self.api.calls.clear()
        self.group_tap(self.MEMBER, "act:approve:1")
        prompt = self.api.sent_to(-100200)[-1]
        self.assertEqual(prompt["reply_markup"], {"force_reply": True, "selective": True})
        self.assertIn(f"tg://user?id={self.MEMBER}", prompt["text"])
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")

        self.group_say(self.MEMBER, "just chatting", reply=False)  # ordinary chat is not an answer
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")
        self.group_say(STRANGER, "Friday 3 pm")  # someone else's reply does not count
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")

        self.api.calls.clear()
        self.group_say(self.MEMBER, "Friday 3 pm")
        ticket = self.store.get_ticket(1)
        self.assertEqual((ticket["status"], ticket["estimated_completion"]), ("approved", "Friday 3 pm"))
        self.assertIn("is now <b>Approved</b> by Riley", self.api.sent_to(-100200)[-1]["text"])
        self.assertIn("Estimated completion: Friday 3 pm", self.api.sent_to(REQUESTER)[-1]["text"])  # requester told
        events = self.store.db.execute("SELECT actor_id FROM ticket_events WHERE event='approved'").fetchall()
        self.assertEqual([row[0] for row in events], [self.MEMBER])  # recorded under who did it

        self.group_tap(self.MEMBER, "act:ready:1")
        self.group_say(self.MEMBER, "Front desk after 4")
        self.assertEqual(self.store.get_ticket(1)["pickup_details"], "Front desk after 4")
        self.group_tap(self.MEMBER, "act:collected:1")
        self.assertEqual(self.store.get_ticket(1)["status"], "collected")

    def test_group_can_return_a_ticket_and_cancel_a_prompt(self):
        self.set_group()
        self.create_ticket()
        self.group_tap(self.MEMBER, "act:return:1")
        self.group_say(self.MEMBER, "/cancel")
        self.assertIsNone(self.store.get_staff_prompt(self.MEMBER))
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")
        self.group_tap(self.MEMBER, "act:return:1")
        self.group_say(self.MEMBER, "Please send a sharper file")
        self.assertEqual(self.store.get_ticket(1)["status"], "returned")
        self.assertEqual(self.store.get_ticket(1)["return_reason"], "Please send a sharper file")

    def test_a_second_person_tapping_the_same_button_is_told_the_status_changed(self):
        self.set_group()
        self.create_ticket()
        self.group_tap(self.MEMBER, "act:approve:1")
        self.group_say(self.MEMBER, "Friday")
        self.api.calls.clear()
        self.group_tap(7007, "act:approve:1")  # stale button from the original post
        self.assertIn("no longer pending", self.api.sent_to(-100200)[-1]["text"])

    def test_other_groups_and_unset_groups_cannot_use_ticket_buttons(self):
        self.create_ticket()
        other = {"id": -999, "type": "supergroup"}
        for chat in (self.GROUP, other):  # no group configured yet
            self.group_tap(self.MEMBER, "ticket:1", chat=chat)
        self.set_group()
        self.api.calls.clear()
        self.group_tap(self.MEMBER, "act:approve:1", chat=other)
        self.group_tap(self.MEMBER, "gfiles:1", chat=other)
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")
        self.assertFalse(self.api.sent_to(-999))
        self.assertFalse(self.api.sent_to(-999, "sendDocument"))
        self.assertTrue(all(p.get("show_alert") for m, p in self.api.calls if m == "answerCallbackQuery"))

    def test_group_started_prompt_is_not_answered_from_a_private_chat(self):
        self.set_group()
        self.share_people(PRINTER, (4004, "Sam"))
        self.create_ticket()
        self.group_tap(4004, "act:approve:1")
        self.message(4004, "Friday")  # typed in the private chat instead of replying in the group
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")
        self.assertIn("Reply to my message there", self.api.sent_to(4004)[-1]["text"])

    def test_requests_post_only_to_the_topic_where_setgroup_was_sent(self):
        group = {"id": -100200, "type": "supergroup"}
        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/setgroup",
                                     "message_thread_id": 77, "is_topic_message": True}})
        self.assertEqual((self.bot.group_chat_id(), self.bot.group_thread_id()), (-100200, 77))
        self.assertEqual(self.api.sent_to(-100200)[-1]["message_thread_id"], 77)  # confirmation stays in the topic
        self.assertIn("This topic", self.api.sent_to(-100200)[-1]["text"])

        self.api.calls.clear()
        self.create_ticket()
        posts = self.api.sent_to(-100200)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["message_thread_id"], 77)

        # A reply chain in an ordinary group has a thread id too but is not a topic.
        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/setgroup",
                                     "message_thread_id": 5}})
        self.assertIsNone(self.bot.group_thread_id())
        # Running it in the General topic (no thread id) moves requests back there.
        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/setgroup",
                                     "message_thread_id": 9, "is_topic_message": True}})
        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/setgroup"}})
        self.assertIsNone(self.bot.group_thread_id())
        self.api.calls.clear()
        self.bot.notify_printers(1, "submitted", self.store.get_ticket(1))
        self.assertNotIn("message_thread_id", self.api.sent_to(-100200)[-1])

        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/setgroup",
                                     "message_thread_id": 77, "is_topic_message": True}})
        self.bot.handle({"message": {"chat": group, "from": {"id": PRINTER}, "text": "/unsetgroup",
                                     "message_thread_id": 77, "is_topic_message": True}})
        self.assertIsNone(self.bot.group_chat_id())
        self.assertIsNone(self.bot.group_thread_id())

    def test_expired_button_acknowledgement_does_not_block_the_action(self):
        real_call = self.api.call

        def call(method, payload):
            if method == "answerCallbackQuery":
                raise TelegramError("query is too old and response timeout expired")
            return real_call(method, payload)

        self.api.call = call
        self.callback(REQUESTER, "new:-")
        self.assertEqual(self.store.get_draft(REQUESTER)["step"], "file")

    def test_submit_and_original_file_delivery(self):
        ticket = self.create_ticket()
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(ticket["source"], "art_dept")
        self.assertEqual(ticket["file_size"], 300000000)
        self.assertIn("pending approval", self.api.sent_to(PRINTER)[-1]["text"])
        self.callback(PRINTER, "ticket:1")
        docs = self.api.sent_to(PRINTER, "sendDocument")
        self.assertEqual(docs[-1]["document"], "telegram-original-id")
        self.assertFalse(any(method == "getFile" for method, _ in self.api.calls))

    def test_group_ticket_keeps_pdf_and_images_together(self):
        self.callback(REQUESTER, "new:-")
        documents = [
            ("pdf-id", "page-1.pdf", "application/pdf"),
            ("png-id", "artwork.png", "image/png"),
            ("jpeg-id", "photo.jpeg", "image/jpeg"),
        ]
        for file_id, file_name, mime_type in documents:
            self.message(REQUESTER, document={"file_id": file_id, "file_name": file_name,
                                              "file_size": 2000, "mime_type": mime_type})
        draft = self.store.get_draft(REQUESTER)
        self.assertEqual(draft["step"], "file")
        self.assertEqual(len(ticket_files(draft["data"])), 3)
        self.callback(REQUESTER, "files:done")
        for value in ("18 x 24 in", "Normal paper material", "1",
                      (date.today() + timedelta(days=7)).isoformat(), "Front desk", "Group prints"):
            self.message(REQUESTER, value)
        self.callback(REQUESTER, "submit")
        ticket = self.store.get_ticket(1)
        self.assertEqual([f["file_name"] for f in ticket_files(ticket)],
                         ["page-1.pdf", "artwork.png", "photo.jpeg"])
        self.callback(PRINTER, "ticket:1")
        self.assertEqual([payload["document"] for payload in self.api.sent_to(PRINTER, "sendDocument")],
                         ["pdf-id", "png-id", "jpeg-id"])
        self.callback(PRINTER, "act:return:1")
        self.message(PRINTER, "Check the image resolution")
        self.callback(REQUESTER, "resubmit:1")
        for step in ("file", "size", "paper", "copies", "due_date", "destination", "purpose"):
            self.callback(REQUESTER, f"keep:{step}")
        self.callback(REQUESTER, "submit")
        self.assertEqual(len(ticket_files(self.store.get_ticket(1))), 3)

    def test_return_reason_and_resubmit_same_ticket(self):
        self.create_ticket()
        self.callback(PRINTER, "act:return:1")
        self.message(PRINTER, "Please upload a higher resolution file")
        self.assertEqual(self.store.get_ticket(1)["status"], "returned")
        self.assertIn("higher resolution", self.api.sent_to(REQUESTER)[-1]["text"])
        self.callback(REQUESTER, "resubmit:1")
        self.message(REQUESTER, document={"file_id": "new-original-id", "file_name": "poster-high-res.pdf", "file_size": 900000000})
        self.callback(REQUESTER, "files:done")
        for step in ("size", "paper", "copies", "due_date", "destination", "purpose"):
            self.callback(REQUESTER, f"keep:{step}")
        self.callback(REQUESTER, "submit")
        ticket = self.store.get_ticket(1)
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(ticket["file_id"], "new-original-id")
        self.assertIsNone(ticket["return_reason"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 1)
        self.assertEqual([row[0] for row in self.store.db.execute("SELECT event FROM ticket_events ORDER BY id")],
                         ["submitted", "returned", "resubmitted"])

    def test_approval_to_collection_and_access_control(self):
        self.create_ticket()
        self.callback(STRANGER, "ticket:1")
        self.assertIn("Ticket not found", self.api.sent_to(STRANGER)[-1]["text"])
        self.callback(REQUESTER, "act:approve:1")
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")
        self.callback(PRINTER, "act:approve:1")
        self.message(PRINTER, "Next Tuesday at 3 pm")
        self.assertEqual(self.store.get_ticket(1)["estimated_completion"], "Next Tuesday at 3 pm")
        self.callback(PRINTER, "act:ready:1")
        self.message(PRINTER, "Front desk after 4 pm")
        self.callback(PRINTER, "act:collected:1")
        self.assertEqual(self.store.get_ticket(1)["status"], "collected")
        self.assertEqual(self.store.count_open(), 0)
        self.assertIn("Front desk after 4 pm", " ".join(x["text"] for x in self.api.sent_to(REQUESTER)))

    def test_pipeline_has_no_printing_steps(self):
        self.create_ticket()
        self.callback(PRINTER, "act:approve:1")
        self.message(PRINTER, "Friday")
        self.api.calls.clear()
        self.callback(PRINTER, "ticket:1")
        view = [p for p in self.api.sent_to(PRINTER) if "Approved" in p["text"]][-1]
        labels = [b["text"] for row in view["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(labels, ["Ready for collection", "Back to queue"])
        for stale in ("act:printing:1", "act:printed:1"):  # buttons from old messages do nothing
            self.callback(PRINTER, stale)
            self.assertEqual(self.store.get_ticket(1)["status"], "approved")
        self.callback(PRINTER, "act:ready:1")
        self.message(PRINTER, "Front desk")
        self.assertEqual(self.store.get_ticket(1)["status"], "ready")

    def test_ready_before_approval_is_refused(self):
        self.create_ticket()
        self.callback(PRINTER, "act:ready:1")
        self.assertIn("Approve the ticket first", self.api.sent_to(PRINTER)[-1]["text"])
        self.assertIsNone(self.store.get_staff_prompt(PRINTER))
        self.assertEqual(self.store.get_ticket(1)["status"], "pending")

    def finish_older_ticket(self, old_status):
        self.create_ticket()
        self.store.db.execute("UPDATE tickets SET status=? WHERE id=1", (old_status,))
        self.store.db.commit()
        self.callback(PRINTER, "act:ready:1")
        self.message(PRINTER, "Front desk")
        self.assertEqual(self.store.get_ticket(1)["status"], "ready")

    def test_tickets_already_marked_printing_can_still_be_finished(self):
        self.finish_older_ticket("printing")

    def test_tickets_already_marked_printed_can_still_be_finished(self):
        self.finish_older_ticket("printed")

    def test_rejects_photo_and_invalid_inputs(self):
        self.callback(REQUESTER, "new:-")
        self.bot.handle({"message": {"chat": {"id": REQUESTER, "type": "private"}, "from": {"id": REQUESTER}, "photo": [{"file_id": "compressed"}]}})
        self.assertEqual(self.store.get_draft(REQUESTER)["step"], "file")
        self.message(REQUESTER, document={"file_id": "original", "file_name": "art.png"})
        self.callback(REQUESTER, "files:done")
        self.message(REQUESTER, "18 x 24 in")
        self.message(REQUESTER, "Normal paper material")
        self.message(REQUESTER, "0")
        self.assertEqual(self.store.get_draft(REQUESTER)["step"], "copies")
        self.message(REQUESTER, "2")
        self.message(REQUESTER, "yesterday")
        self.assertEqual(self.store.get_draft(REQUESTER)["step"], "due_date")

    def test_print_size_requires_one_side_within_24_inches(self):
        with self.assertRaisesRegex(ValueError, "width x height"):
            PrintBot.validate("size", "A3")
        self.assertEqual(PrintBot.validate("size", "24 × 36 in"), "24 x 36 in")
        self.assertEqual(PrintBot.validate("size", "36 x 24 in"), "36 x 24 in")
        with self.assertRaisesRegex(ValueError, "separate ticket"):
            PrintBot.validate("size", "24.01 x 25 in")
        with self.assertRaisesRegex(ValueError, "greater than zero"):
            PrintBot.validate("size", "0 x 24 in")
        self.store.save_draft(REQUESTER, "review", {
            "file_id": "original", "file_name": "poster.pdf", "file_size": 1000,
            "size": "30 x 40 in", "paper": "plain", "copies": 1,
            "due_date": (date.today() + timedelta(days=7)).isoformat(),
            "destination": "Front desk", "purpose": "Poster"})
        self.bot.submit(REQUESTER)
        self.assertIsNone(self.store.get_ticket(1))
        self.assertIn("separate ticket", self.api.sent_to(REQUESTER)[-1]["text"])

    def test_channel_source_survives_new_command(self):
        self.message(REQUESTER, "/start art_dept")
        self.message(REQUESTER, "/new")
        self.assertEqual(self.store.get_draft(REQUESTER)["source"], "art_dept")

    def test_setup_mode_blocks_orders_until_printer_is_configured(self):
        setup_bot = PrintBot(self.api, self.store, 0)
        setup_bot.handle({"message": {"chat": {"id": REQUESTER, "type": "private"},
                                      "from": {"id": REQUESTER}, "text": "/new"}})
        self.assertIsNone(self.store.get_draft(REQUESTER))
        self.assertIn("being set up", self.api.sent_to(REQUESTER)[-1]["text"])

    def test_printer_claim_is_one_time_and_survives_restart(self):
        setup_bot = PrintBot(self.api, self.store, 0, claim_code="single-use-code")
        def command(user_id, text):
            setup_bot.handle({"message": {"chat": {"id": user_id, "type": "private"},
                                          "from": {"id": user_id}, "text": text}})
        command(STRANGER, "/claim wrong-code")
        self.assertEqual(setup_bot.printer_id, 0)
        command(PRINTER, "/claim single-use-code")
        self.assertEqual(setup_bot.printer_id, PRINTER)
        self.assertEqual(self.store.get_setting("printer_id"), str(PRINTER))
        command(STRANGER, "/claim single-use-code")
        self.assertEqual(setup_bot.printer_id, PRINTER)
        self.assertEqual(PrintBot(self.api, self.store, 0).printer_id, PRINTER)

    def test_sample_is_printer_only_and_not_a_real_ticket(self):
        self.message(STRANGER, "/sample")
        self.assertNotIn("Sample ticket", self.api.sent_to(STRANGER)[-1]["text"])
        self.message(PRINTER, "/sample")
        self.assertIn("Sample ticket", self.api.sent_to(PRINTER)[-1]["text"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 0)

    def test_connection_reset_becomes_retryable_api_error(self):
        with mock.patch("bot.request.urlopen", side_effect=ConnectionResetError("connection reset")):
            with self.assertRaises(TelegramError):
                TelegramAPI("test-token").call("getUpdates", {"timeout": 30})


if __name__ == "__main__":
    unittest.main()
