"""Telegram print request bot. Run with: python3 bot.py"""

import html
import json
import logging
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib import request, error
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from storage import FIELDS, Store, ticket_files


LOG = logging.getLogger("print_bot")
STEPS = ("file", "size", "paper", "copies", "due_date", "destination", "purpose")
MAX_FILES = 10
ADD_PRINTER_REQUEST = 1
ADD_REPORTER_REQUEST = 2
CANCEL_ADD_TEXT = "Cancel adding"
# Tickets go Pending -> Approved -> Ready for collection -> Collected. "Printing" and "Printed" are no
# longer steps, but tickets that were already in them can still be marked ready.
READY_FROM = ("approved", "printing", "printed")
PROMPT_TARGETS = {
    "approve": ("pending", "approved", "estimated_completion"),
    "return": ("pending", "returned", "return_reason"),
    "ready": (None, "ready", "pickup_details"),  # expected status: see finish_transition
}
STATUS = {
    "pending": "Pending approval", "returned": "Returned for changes",
    "approved": "Approved", "printing": "Printing", "printed": "Printed",  # last two: older tickets only
    "ready": "Ready for collection", "collected": "Collected", "closed": "Closed",
}
SIZE_PATTERN = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*(?:in|inches|inch|")?\s*[x×]\s*(\d+(?:\.\d+)?)\s*(?:in|inches|inch|")?\s*$', re.IGNORECASE)
OVERSIZE_MESSAGE = ("At least one side must be 24 inches or less. "
                    "For a larger print, split it into sections and submit a separate ticket for each section.")
PROMPTS = {
    "file": "Send up to 10 PDFs or images here as <b>Files/Documents</b>. PNG, JPEG, and other image files work too. When all files are listed, tap <b>Done uploading</b>. Photos sent as photos may be compressed.",
    "size": "Choose a poster size or custom size in the Mini App, or reply with width × height in inches (for example, 24 × 36 in). At least one side must be 24 inches or less; submit separate tickets for larger sections.",
    "paper": "What paper should be used? Example: Canvas Art paper, Glossy Photo Paper, Normal paper material, Adhesive (Sticker) material, or Matte Polypropylene Banner roll.",
    "copies": "How many copies do you need? Send a whole number.",
    "due_date": "What is your requested due date? Send it as <b>YYYY-MM-DD</b>.",
    "destination": "Where is this print going? Include the delivery destination or intended location.",
    "purpose": "What is it being printed for?",
}


def esc(value):
    return html.escape(str(value), quote=False)


def button(label, data):
    return {"text": label, "callback_data": data}


def app_button(label, url):
    separator = "&" if "?" in url else "?"
    return {"text": label, "web_app": {"url": f"{url}{separator}v=20260921a"}}


def print_desk_tz():
    """Timezone used for the print desk calendar and usage report windows."""
    try:
        return ZoneInfo(os.environ.get("PRINT_DESK_TIMEZONE", "America/New_York"))
    except ZoneInfoNotFoundError:
        return timezone.utc


def print_desk_today():
    """Use the print desk's calendar day on the bot and in the Mini App."""
    return datetime.now(print_desk_tz()).date()


def report_windows(today=None):
    """UTC bounds for this month, the last 30 days, and all time."""
    today = today or print_desk_today()
    tz = print_desk_tz()
    until = datetime.now(timezone.utc).isoformat(timespec="seconds")
    month_start = datetime(today.year, today.month, 1, tzinfo=tz).astimezone(timezone.utc)
    days30 = datetime.combine(today - timedelta(days=30), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    return {
        "month": (month_start.isoformat(timespec="seconds"), until),
        "days30": (days30.isoformat(timespec="seconds"), until),
        "all": (None, None),
    }


def format_usage_report(report, heading="This month"):
    lines = [
        f"<b>Usage report · {esc(heading)}</b>",
        f"Collected: <b>{report.get('collected', 0)}</b> ticket(s)",
        f"Prints: <b>{report.get('prints', 0)}</b>",
        f"Open: {report.get('open', 0)} · Closed: {report.get('closed', 0)}",
    ]
    paper = report.get("paper") or []
    if paper:
        lines.append("")
        lines.append("<b>Paper used</b>")
        for row in paper:
            lines.append(f"{esc(row['paper'])}: {row['prints']}")
    return "\n".join(lines)


def shared_person_name(person):
    name = (" ".join(part for part in (person.get("first_name"), person.get("last_name")) if part)
            or (f"@{person['username']}" if person.get("username") else f"User {person.get('user_id')}"))
    return name[:60]


def validate_print_size(value):
    """Normalize inch dimensions and enforce the 24-inch side limit."""
    match = SIZE_PATTERN.fullmatch(value)
    if not match:
        raise ValueError("Enter width x height in inches, such as 18 x 24 in.")
    width, height = (Decimal(part) for part in match.groups())
    if width <= 0 or height <= 0:
        raise ValueError("Both print dimensions must be greater than zero.")
    if width > 24 and height > 24:
        raise ValueError(OVERSIZE_MESSAGE)
    return f"{format(width.normalize(), 'f')} x {format(height.normalize(), 'f')} in"


class TelegramError(Exception):
    pass


class TelegramAPI:
    def __init__(self, token, base="https://api.telegram.org"):
        self.url = f"{base.rstrip('/')}/bot{token}/"

    def call(self, method, payload):
        data = json.dumps(payload).encode("utf-8")
        req = request.Request(self.url + method, data=data,
                              headers={"Content-Type": "application/json"})
        try:
            with request.urlopen(req, timeout=45) as response:
                result = json.load(response)
        except error.HTTPError as exc:
            try:
                detail = json.load(exc)
                message = detail.get("description", "Telegram request failed")
            except (ValueError, OSError):
                message = "Telegram request failed"
            raise TelegramError(message) from None
        except (error.URLError, TimeoutError, OSError) as exc:
            raise TelegramError("Could not reach Telegram") from exc
        if not result.get("ok"):
            raise TelegramError(result.get("description", "Telegram request failed"))
        return result["result"]


class PrintBot:
    def __init__(self, api, store, printer_id, claim_code=None, web_app_url=None):
        self.api = api
        self.store = store
        self.printer_id = int(printer_id) or int(store.get_setting("printer_id") or 0)
        self.claim_code = claim_code
        self.web_app_url = web_app_url
        self._extra_printers = None
        self._reporters = None

    def extra_printers(self):
        """Printers added by the main printer, as {user_id: display name}."""
        if self._extra_printers is None:
            self._extra_printers = self._id_name_setting("extra_printers")
        return self._extra_printers

    def save_extra_printers(self, extra):
        self.store.set_setting("extra_printers", json.dumps({str(key): name for key, name in extra.items()}))
        self._extra_printers = dict(extra)

    def printers(self):
        return ({self.printer_id} if self.printer_id else set()) | set(self.extra_printers())

    def is_printer(self, user_id):
        return bool(user_id) and user_id in self.printers()

    def _id_name_setting(self, key):
        try:
            raw = json.loads(self.store.get_setting(key) or "{}")
        except ValueError:
            raw = {}
        return {int(item): str(name) for item, name in raw.items() if str(item).isdigit()}

    def reporters(self):
        """People appointed to view usage reports, as {user_id: display name}."""
        if self._reporters is None:
            self._reporters = self._id_name_setting("reporters")
        return self._reporters

    def save_reporters(self, reporters):
        self.store.set_setting("reporters", json.dumps({str(key): name for key, name in reporters.items()}))
        self._reporters = dict(reporters)

    def is_reporter(self, user_id):
        return bool(user_id) and user_id in self.reporters()

    def can_view_reports(self, user_id):
        return self.is_printer(user_id) or self.is_reporter(user_id)

    def pending_staff_add(self):
        return self.store.get_setting("pending_staff_add") or ""

    def set_pending_staff_add(self, kind):
        self.store.set_setting("pending_staff_add", kind or "")

    def group_chat_id(self):
        value = self.store.get_setting("notify_group_id") or ""
        return int(value) if value.lstrip("-").isdigit() else None

    def group_thread_id(self):
        """The forum topic that receives new requests, or None for the whole group / General topic."""
        value = self.store.get_setting("notify_group_thread_id") or ""
        return int(value) if value.isdigit() else None

    def send(self, chat_id, text, rows=None, markup=None, thread_id=None):
        payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if thread_id:
            payload["message_thread_id"] = thread_id
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        elif markup:
            payload["reply_markup"] = markup
        return self.api.call("sendMessage", payload)

    def safe_send(self, chat_id, text, rows=None, thread_id=None):
        try:
            self.send(chat_id, text, rows, thread_id=thread_id)
        except TelegramError as exc:
            LOG.warning("Notification to %s failed: %s", chat_id, exc)

    def answer(self, callback_id, text=None, alert=False):
        # The acknowledgement is cosmetic and expires quickly (cold starts can outlast it).
        # It must never abort the button's real action.
        try:
            self.api.call("answerCallbackQuery", {"callback_query_id": callback_id,
                                                  **({"text": text, "show_alert": alert} if text else {})})
        except TelegramError as exc:
            LOG.warning("Could not answer callback query: %s", exc)

    def handle(self, update):
        if "callback_query" in update:
            self.handle_callback(update["callback_query"])
        elif "message" in update:
            self.handle_message(update["message"])

    def handle_message(self, message):
        chat = message.get("chat", {})
        sender = message.get("from", {})
        if chat.get("type") in ("group", "supergroup"):
            # Messages inside a forum topic carry its thread id; plain reply chains also carry one,
            # so only trust it when Telegram marks the message as a topic message.
            topic = message.get("message_thread_id") if message.get("is_topic_message") else None
            self.handle_group_message(chat, sender, (message.get("text") or "").strip(), topic,
                                      bool(message.get("reply_to_message")))
            return
        if chat.get("type") != "private" or not sender.get("id"):
            return  # Requests and ticket actions are private, even if a group links to the bot.
        user_id = sender["id"]
        self.store.remember_requester(sender)
        text = (message.get("text") or "").strip()
        if user_id == self.printer_id:
            shared = (message.get("users_shared") or {})
            contact = message.get("contact") or {}
            if shared.get("request_id") == ADD_PRINTER_REQUEST and shared.get("users"):
                self.add_shared_printers(user_id, shared["users"])
                return
            if shared.get("request_id") == ADD_REPORTER_REQUEST and shared.get("users"):
                self.add_shared_reporters(user_id, shared["users"])
                return
            if contact:
                if type(contact.get("user_id")) is int:
                    if self.pending_staff_add() == "reporter":
                        self.add_shared_reporters(user_id, [contact])
                    else:
                        self.add_shared_printers(user_id, [contact])
                else:
                    which = "/addreporter" if self.pending_staff_add() == "reporter" else "/addprinter"
                    self.send(user_id, f"That contact is not linked to a Telegram account I can see. Send {which} and use the button instead.")
                return
            if text == CANCEL_ADD_TEXT:
                self.set_pending_staff_add("")
                self.send(user_id, "OK, nobody was added.", markup={"remove_keyboard": True})
                return
        if text.startswith("/"):
            self.handle_command(user_id, text)
            return
        if self.is_printer(user_id):
            self.handle_staff_text(user_id, text)
            return
        draft = self.store.get_draft(user_id)
        if not draft:
            self.send(user_id, "Use /new to make a print request or /my to see your tickets.")
            return
        if draft["step"] == "file":
            document = message.get("document")
            if not document:
                self.send(user_id, "Send PDFs or images using Telegram's <b>File/Document</b> option. A photo sent as a photo may be compressed.")
                return
            file = {"file_id": document["file_id"], "file_name": document.get("file_name") or "Artwork",
                    "file_size": document.get("file_size"), "mime_type": document.get("mime_type")}
            try:
                updated = self.store.append_draft_file(user_id, file, MAX_FILES)
            except ValueError as exc:
                self.send(user_id, esc(exc))
                return
            files = ticket_files(updated["data"])
            rows = [[button("Done uploading", "files:done")], [button("Cancel", "cancel")]]
            if self.web_app_url:
                rows.insert(1, [app_button("View files in print form", self.web_app_url)])
            self.send(user_id, f"<b>{len(files)} of {MAX_FILES} files added.</b> Send another PDF or image as a File/Document, or tap Done uploading.", rows)
            return
        if not text:
            self.send(user_id, "Please send your answer as text.")
            return
        try:
            value = self.validate(draft["step"], text)
        except ValueError as exc:
            self.send(user_id, esc(exc))
            return
        data = draft["data"]
        data[draft["step"]] = value
        self.advance(user_id, draft, data)

    def handle_group_message(self, chat, sender, text, topic=None, is_reply=False):
        """Setup commands (printers only) plus, in the configured group, answers to ticket prompts.

        Sending /setgroup inside a forum topic makes that topic the only place requests are posted."""
        name = text.partition(" ")[0].split("@")[0].lower()
        sender_id = sender.get("id")
        if name == "/setgroup" and self.is_printer(sender_id):
            self.store.set_setting("notify_group_id", chat["id"])
            self.store.set_setting("notify_group_thread_id", topic or "")
            where = "This topic" if topic else "This group"
            self.safe_send(chat["id"], f"<b>{where} will now receive new print requests.</b>\n"
                                       "<b>Everyone in this group</b> can tap <b>Open ticket</b> to see the full ticket and change its status, "
                                       "so keep this group private. Send /unsetgroup here to stop.",
                           thread_id=topic)
        elif name == "/unsetgroup" and self.is_printer(sender_id):
            if self.group_chat_id() == chat["id"]:
                self.store.set_setting("notify_group_id", "")
                self.store.set_setting("notify_group_thread_id", "")
                self.safe_send(chat["id"], "New print requests will no longer be posted here.", thread_id=topic)
        elif chat["id"] == self.group_chat_id() and sender_id:
            prompt = self.store.get_staff_prompt(sender_id)
            if not prompt or not prompt["action"].endswith("@group"):
                return
            group = {"chat_id": chat["id"], "thread_id": topic, "name": sender.get("first_name") or "Someone"}
            if name == "/cancel":
                self.store.delete_staff_prompt(sender_id)
                self.send(chat["id"], "Cancelled. The ticket was not changed.", thread_id=topic)
            elif is_reply and not text.startswith("/"):
                if not 1 <= len(text) <= 500:
                    self.send(chat["id"], "Send a text answer between 1 and 500 characters.", thread_id=topic)
                    return
                expected, status, field = PROMPT_TARGETS[prompt["action"][:-len("@group")]]
                self.finish_transition(sender_id, prompt["ticket_id"], expected, status, text, field, group=group)
                self.store.delete_staff_prompt(sender_id)

    def offer_close_all(self, user_id):
        """Only the main printer can do this, and it asks first because it affects every open ticket."""
        count = self.store.count_open()
        if not count:
            self.send(user_id, "There are no open tickets to close.")
            return
        self.send(user_id, f"Close all <b>{count}</b> open ticket(s)? They will be marked <b>Closed</b> and leave the queue. "
                           "Requesters are not notified, and this cannot be undone from the bot.",
                  [[button(f"Yes, close all {count}", "closeall_yes")], [button("Cancel", "closeall_no")]])

    def close_all(self, user_id):
        closed = self.store.close_open_tickets(user_id)
        for printer in self.printers():
            self.store.delete_staff_prompt(printer)  # a pending approve/return would target a closed ticket
        self.send(user_id, f"Closed <b>{closed}</b> ticket(s)." if closed else "There were no open tickets to close.")

    def offer_add_printer(self, user_id):
        """Show Telegram's person picker so the main printer can choose who to add."""
        self.set_pending_staff_add("printer")
        picker = {"text": "Add a printer",
                  "request_users": {"request_id": ADD_PRINTER_REQUEST, "user_is_bot": False, "max_quantity": 5,
                                    "request_name": True, "request_username": True}}
        self.send(user_id, "Tap <b>Add a printer</b> below and choose the person. They need to have opened this bot "
                           "and sent /start once, so it can message them.",
                  markup={"keyboard": [[picker], [{"text": CANCEL_ADD_TEXT}]], "resize_keyboard": True, "one_time_keyboard": True})

    def add_shared_people(self, user_id, people, *, role, already, save, notify, review):
        extra = dict(already)
        added, existing, unreachable = [], [], []
        for person in people[:10]:
            person_id = person.get("user_id")
            if type(person_id) is not int or person_id <= 0:
                continue
            name = shared_person_name(person)
            if person_id in extra or (role == "printer" and self.is_printer(person_id)) or (
                    role == "reporter" and (self.is_reporter(person_id) or self.is_printer(person_id))):
                existing.append(name)
                continue
            extra[person_id] = name
            added.append((person_id, name))
        if added:
            save(extra)
            self.set_pending_staff_add("")
            for person_id, name in added:
                try:
                    self.send(person_id, notify)
                except TelegramError:
                    unreachable.append(name)
        lines = []
        if added:
            lines.append(f"Added as {role}: " + ", ".join(esc(name) for _, name in added) + ".")
        if existing:
            if role == "reporter":
                lines.append("Already able to see reports: " + ", ".join(esc(name) for name in existing) + ".")
            else:
                lines.append("Already a printer: " + ", ".join(esc(name) for name in existing) + ".")
        if unreachable:
            lines.append("I could not message " + ", ".join(esc(name) for name in unreachable) +
                         ". Ask them to open this bot and send /start once.")
        if not lines:
            lines.append(f"Nobody was added. Try again with /add{role}.")
        self.send(user_id, "\n".join(lines) + f"\nSend {review} to review the list.", markup={"remove_keyboard": True})

    def add_shared_printers(self, user_id, people):
        self.add_shared_people(
            user_id, people, role="printer", already=self.extra_printers(), save=self.save_extra_printers,
            notify="You have been added as a printer. Send /start to open the ticket desk.",
            review="/printers")

    def offer_add_reporter(self, user_id):
        """Show Telegram's person picker so the main printer can appoint a report viewer."""
        self.set_pending_staff_add("reporter")
        picker = {"text": "Add a reporter",
                  "request_users": {"request_id": ADD_REPORTER_REQUEST, "user_is_bot": False, "max_quantity": 5,
                                    "request_name": True, "request_username": True}}
        self.send(user_id, "Tap <b>Add a reporter</b> below and choose the person. They will see ticket and paper usage "
                           "charts, but cannot change tickets. They need to have opened this bot and sent /start once.",
                  markup={"keyboard": [[picker], [{"text": CANCEL_ADD_TEXT}]], "resize_keyboard": True, "one_time_keyboard": True})

    def add_shared_reporters(self, user_id, people):
        self.add_shared_people(
            user_id, people, role="reporter", already=self.reporters(), save=self.save_reporters,
            notify="You can open the print usage report. Send /start or /report to view it.",
            review="/reporters")

    def confirm_remove_printer(self, user_id, argument):
        name = self.extra_printers().get(int(argument)) if argument.isdigit() else None
        if name is None:
            self.send(user_id, "That person is no longer an added printer.")
            return
        self.send(user_id, f"Remove <b>{esc(name)}</b> as a printer? They will lose access to the queue and ticket desk.",
                  [[button("Yes, remove", f"rmprinter_yes:{argument}"), button("Keep", "printers")]])

    def remove_printer(self, user_id, argument):
        extra = dict(self.extra_printers())
        name = extra.pop(int(argument), None) if argument.isdigit() else None
        if name is None:
            self.send(user_id, "That person is no longer an added printer.")
            return
        self.save_extra_printers(extra)
        self.store.delete_staff_prompt(int(argument))
        self.send(user_id, f"Removed <b>{esc(name)}</b> as a printer.", [[button("Manage printers", "printers")]])

    def show_printers(self, user_id):
        lines = ["<b>Printers</b>", "Main printer" + (" (you)" if user_id == self.printer_id else "")]
        rows = []
        for person_id, name in sorted(self.extra_printers().items(), key=lambda item: item[1].lower()):
            lines.append(esc(name))
            if user_id == self.printer_id:
                rows.append([button(f"Remove {name[:30]}", f"rmprinter:{person_id}")])
        lines.append("Group notifications: " + (("on, in one topic" if self.group_thread_id() else "on") if self.group_chat_id() else "off. Add the bot to a group and send /setgroup in the group (or in the topic you want)."))
        if user_id == self.printer_id:
            lines.append("Send /addprinter to add someone.")
        self.send(user_id, "\n".join(lines), rows)

    def confirm_remove_reporter(self, user_id, argument):
        name = self.reporters().get(int(argument)) if argument.isdigit() else None
        if name is None:
            self.send(user_id, "That person is no longer a reporter.")
            return
        self.send(user_id, f"Remove <b>{esc(name)}</b> as a reporter? They will lose access to the usage report.",
                  [[button("Yes, remove", f"rmreporter_yes:{argument}"), button("Keep", "reporters")]])

    def remove_reporter(self, user_id, argument):
        extra = dict(self.reporters())
        name = extra.pop(int(argument), None) if argument.isdigit() else None
        if name is None:
            self.send(user_id, "That person is no longer a reporter.")
            return
        self.save_reporters(extra)
        self.send(user_id, f"Removed <b>{esc(name)}</b> as a reporter.", [[button("Manage reports", "reporters")]])

    def show_reporters(self, user_id):
        lines = ["<b>Usage report access</b>",
                 "Printers can open the usage report from the ticket desk."]
        rows = []
        names = sorted(self.reporters().items(), key=lambda item: item[1].lower())
        if names:
            lines.append("Appointed reporters:")
            for person_id, name in names:
                lines.append(esc(name))
                if user_id == self.printer_id:
                    rows.append([button(f"Remove {name[:30]}", f"rmreporter:{person_id}")])
        else:
            lines.append("No reporters are appointed yet.")
        if user_id == self.printer_id:
            lines.append("Send /addreporter to appoint someone. They can see how many tickets were collected and which papers were used.")
        self.send(user_id, "\n".join(lines), rows)

    def show_usage_report(self, user_id):
        if not self.can_view_reports(user_id):
            self.send(user_id, "Only appointed reporters and printers can view the usage report.")
            return
        windows = report_windows()
        start, end = windows["month"]
        report = self.store.usage_report(start, end, print_desk_tz())
        text = format_usage_report(report)
        rows = []
        if self.web_app_url:
            rows.append([app_button("Open usage report", self.web_app_url)])
            text += "\n\nOpen the Mini App for charts of tickets done and paper used."
        self.send(user_id, text, rows)

    def handle_command(self, user_id, text):
        name, _, argument = text.partition(" ")
        name = name.split("@")[0].lower()
        if name == "/claim":
            if self.printer_id:
                self.send(user_id, "The printer account is already connected.")
            elif self.claim_code and secrets.compare_digest(argument.strip(), self.claim_code):
                self.store.set_setting("printer_id", user_id)
                self.printer_id = user_id
                self.send(user_id, "Your account is now the printer. Use /queue to view print tickets.",
                          [[button("View ticket queue", "queue:0")]])
            else:
                self.send(user_id, "Invalid printer setup code.")
        elif name == "/id":
            self.send(user_id, f"Your Telegram user ID is <code>{user_id}</code>.")
        elif name == "/cancel":
            self.store.delete_draft(user_id)
            self.store.delete_staff_prompt(user_id)
            self.send(user_id, "Current form cancelled. Existing tickets are unchanged.")
        elif name == "/start":
            if self.is_printer(user_id):
                rows = [[app_button("Open ticket desk", self.web_app_url)]] if self.web_app_url else []
                rows.append([button("View ticket queue", "queue:0")])
                rows.append([button("Usage report", "report")])
                if user_id == self.printer_id:
                    rows.append([button("Manage printers", "printers"), button("Close all tickets", "closeall_ask")])
                    rows.append([button("Manage reports", "reporters")])
                self.send(user_id, "<b>Printer ticket desk</b>\nUse /queue to see work left, /ticket NUMBER to open a ticket, /report for tickets done and paper used, /printers to see who else can print, or /sample for a preview.",
                          rows)
            else:
                # Callback data is limited to 64 bytes; "new:" uses four of them.
                source = argument.strip()[:60] if argument.strip() else None
                if source:
                    self.store.set_requester_source(user_id, source)
                rows = [[button("New print request", f"new:{source or '-'}")], [button("My tickets", "my:0")]]
                if self.is_reporter(user_id):
                    if self.web_app_url:
                        rows.insert(0, [app_button("Open usage report", self.web_app_url)])
                    else:
                        rows.insert(0, [button("Usage report", "report")])
                draft = self.store.get_draft(user_id)
                if self.web_app_url and draft and draft["step"] != "file" and ticket_files(draft["data"]):
                    rows.insert(0 if not self.is_reporter(user_id) else 1, [app_button("Continue print form", self.web_app_url)])
                if draft and draft["step"] == "file" and ticket_files(draft["data"]):
                    rows.insert(0 if not self.is_reporter(user_id) else 1, [button("Done uploading", "files:done")])
                intro = ("<b>Usage report</b>\nOpen the report to see tickets collected and paper used. You can also create a print request.\n\n"
                         if self.is_reporter(user_id) else "")
                self.send(user_id, intro + "<b>Print requests</b>\nCreate a ticket and send PDFs or images as Files/Documents to keep their original quality.", rows)
        elif name == "/app" and self.web_app_url:
            self.send(user_id, "Open the print desk below.", [[app_button("Open print app", self.web_app_url)]])
        elif name == "/new" and not self.is_printer(user_id):
            self.start_draft(user_id)
        elif name == "/done" and not self.is_printer(user_id):
            self.complete_upload(user_id)
        elif name == "/my" and not self.is_printer(user_id):
            self.show_my_tickets(user_id, 0)
        elif name == "/queue" and self.is_printer(user_id):
            self.show_queue(user_id, 0)
        elif name == "/sample" and self.is_printer(user_id):
            sample_due = (date.today() + timedelta(days=7)).isoformat()
            self.send(user_id,
                      "<b>Sample ticket · Preview only</b>\n"
                      "File: community-event-poster.pdf (245 MB)\n"
                      "Size: 18 x 24 in\nPaper: Normal paper material\nCopies: 12\n"
                      f"Requested due: {sample_due}\n"
                      "Destination: Community centre front desk\n"
                      "Purpose: Event posters\n"
                      "<b>Status:</b> Pending approval\n\n"
                      "In a real ticket, you would choose Approve and enter when you can finish it, "
                      "or Return with a reason. This preview is not an order.")
        elif name == "/closeall" and user_id == self.printer_id:
            self.offer_close_all(user_id)
        elif name == "/addprinter" and user_id == self.printer_id:
            self.offer_add_printer(user_id)
        elif name == "/printers" and self.is_printer(user_id):
            self.show_printers(user_id)
        elif name == "/addreporter" and user_id == self.printer_id:
            self.offer_add_reporter(user_id)
        elif name == "/reporters" and (user_id == self.printer_id or self.can_view_reports(user_id)):
            if user_id == self.printer_id or self.is_printer(user_id):
                self.show_reporters(user_id)
            else:
                self.show_usage_report(user_id)
        elif name == "/report" and self.can_view_reports(user_id):
            self.show_usage_report(user_id)
        elif name == "/ticket" and argument.strip().isdigit():
            self.show_ticket(user_id, int(argument.strip()))
        else:
            self.send(user_id, "Unknown command. Use /start for the menu or /cancel to stop the current form.")

    def start_draft(self, user_id, *, ticket=None, source=None):
        if self.printer_id == 0:
            self.send(user_id, "The print desk is being set up. Please try again after the printer account is connected.")
            return
        data = {**{key: ticket[key] for key in FIELDS}, "files": ticket_files(ticket)} if ticket else {}
        if not ticket and source is None:
            source = self.store.get_requester_source(user_id)
        self.store.save_draft(user_id, "file", data, ticket_id=ticket["id"] if ticket else None,
                              source=ticket["source"] if ticket else source)
        intro = f"Updating ticket <b>#{ticket['id']}</b>. Send replacement files or keep the existing ones." if ticket else "Let's make a new print request."
        self.send(user_id, intro)
        self.prompt_step(user_id, "file", data, bool(ticket))

    def prompt_step(self, user_id, step, data, resubmitting):
        rows = []
        if resubmitting and (ticket_files(data) if step == "file" else data.get(step) is not None):
            label = "Keep existing files" if step == "file" else f"Keep current: {str(data[step])[:35]}"
            rows.append([button(label, f"keep:{step}")])
        self.send(user_id, PROMPTS[step], rows)

    def advance(self, user_id, draft, data):
        current = STEPS.index(draft["step"])
        if current + 1 < len(STEPS):
            next_step = STEPS[current + 1]
            self.store.save_draft(user_id, next_step, data, draft["ticket_id"], draft["source"])
            if draft["step"] == "file" and self.web_app_url:
                self.send(user_id, f"<b>{len(ticket_files(data))} files ready.</b> Open the print form to enter the details and review them before submitting. You can also reply here with the print size to continue in chat.",
                          [[app_button("Open print form", self.web_app_url)]])
            else:
                self.prompt_step(user_id, next_step, data, bool(draft["ticket_id"]))
        else:
            self.store.save_draft(user_id, "review", data, draft["ticket_id"], draft["source"])
            self.send(user_id, self.summary(data, draft["ticket_id"]),
                      [[button("Submit request", "submit"), button("Cancel", "cancel")]])

    def complete_upload(self, user_id):
        draft = self.store.get_draft(user_id)
        if not draft or draft["step"] != "file" or not ticket_files(draft["data"]):
            self.send(user_id, "Send at least one PDF or image as a File/Document first.")
            return False
        self.advance(user_id, draft, draft["data"])
        return True

    @staticmethod
    def validate(step, value):
        value = value.strip()
        if not value:
            raise ValueError("This answer cannot be empty.")
        if step == "size":
            if len(value) > 300:
                raise ValueError("Keep the print size under 300 characters.")
            return validate_print_size(value)
        if step == "copies":
            if not value.isdecimal() or not 1 <= int(value) <= 10000:
                raise ValueError("Send a whole number of copies between 1 and 10,000.")
            return int(value)
        if step == "due_date":
            try:
                parsed = date.fromisoformat(value)
            except ValueError:
                raise ValueError("Use a date in YYYY-MM-DD format.") from None
            if parsed < print_desk_today():
                raise ValueError("Choose today or a future date.")
            return value
        if len(value) > 300:
            raise ValueError("Keep this answer under 300 characters.")
        return value

    @staticmethod
    def summary(data, ticket_id=None):
        heading = f"<b>Ticket #{ticket_id}</b>" if ticket_id else "<b>New print request</b>"
        files = ticket_files(data)
        file_lines = "\n".join(f"{index}. {esc(file['file_name'])}" for index, file in enumerate(files, 1))
        return (f"{heading}\n"
                f"Files ({len(files)}):\n{file_lines}\n"
                f"Size: {esc(data['size'])}\nPaper: {esc(data['paper'])}\nCopies: {data['copies']}\n"
                f"Requested due: {esc(data['due_date'])}\nDestination: {esc(data['destination'])}\n"
                f"Purpose: {esc(data['purpose'])}")

    def submit(self, user_id):
        if self.printer_id == 0:
            self.send(user_id, "The print desk is being set up. No order was submitted.")
            return
        draft = self.store.get_draft(user_id)
        if not draft or draft["step"] != "review":
            self.send(user_id, "There is no completed form to submit. Use /new to start.")
            return
        data = draft["data"]
        if any(data.get(key) is None for key in FIELDS):
            self.send(user_id, "The form is incomplete. Use /new to start again.")
            return
        if not 1 <= len(ticket_files(data)) <= MAX_FILES:
            self.send(user_id, f"Add between 1 and {MAX_FILES} files before submitting.")
            return
        try:
            data["size"] = self.validate("size", str(data["size"]))
        except ValueError as exc:
            fix_hint = "Open /app to choose a new size." if self.web_app_url else "Use /new to choose a new size."
            self.send(user_id, f"Print size: {esc(exc)} {fix_hint}")
            return
        if draft["ticket_id"]:
            ticket_id = draft["ticket_id"]
            try:
                self.store.resubmit_ticket(ticket_id, user_id, data)
            except ValueError as exc:
                self.send(user_id, esc(exc))
                return
            verb = "resubmitted"
        else:
            ticket_id = self.store.create_ticket(user_id, draft["source"], data)
            verb = "submitted"
        self.safe_send(user_id, f"Ticket <b>#{ticket_id}</b> {verb}. It is waiting for the printer's approval. You can check it with /my.")
        self.notify_printers(ticket_id, verb, data)
        return ticket_id

    def notify_printers(self, ticket_id, verb, data):
        """Tell every printer privately, and post the details to the printer group if one is set."""
        for printer in sorted(self.printers()):
            self.safe_send(printer, f"<b>Ticket #{ticket_id}</b> {verb} with {len(ticket_files(data))} file(s) and is pending approval.",
                           [[button("Open ticket", f"ticket:{ticket_id}")], [button("View queue", "queue:0")]])
        group = self.group_chat_id()
        if group:
            self.safe_send(group, f"<b>New request {verb}</b> · pending approval\n" + self.summary(data, ticket_id),
                           [[button("Open ticket", f"ticket:{ticket_id}")]], thread_id=self.group_thread_id())

    def show_my_tickets(self, user_id, page):
        tickets = self.store.list_tickets(requester_id=user_id, limit=6, offset=page*6)
        if not tickets:
            self.send(user_id, "No tickets on this page. Use /new to create one.")
            return
        lines = ["<b>Your print tickets</b>"]
        rows = []
        for ticket in tickets:
            lines.append(f"#{ticket['id']} · {STATUS[ticket['status']]} · {esc(ticket['file_name'])}")
            rows.append([button(f"Open #{ticket['id']}", f"ticket:{ticket['id']}")])
        if len(tickets) == 6:
            rows.append([button("More", f"my:{page+1}")])
        self.send(user_id, "\n".join(lines), rows)

    def show_queue(self, user_id, page):
        if not self.is_printer(user_id):
            self.send(user_id, "Only the printer can view the ticket queue.")
            return
        tickets = self.store.list_tickets(open_only=True, limit=6, offset=page*6)
        lines = [f"<b>Printer queue</b> · {self.store.count_open()} open ticket(s)"]
        rows = []
        for ticket in tickets:
            lines.append(f"#{ticket['id']} · {STATUS[ticket['status']]} · due {esc(ticket['due_date'])} · {esc(ticket['file_name'])}")
            rows.append([button(f"Open #{ticket['id']}", f"ticket:{ticket['id']}")])
        if not tickets:
            lines.append("No open tickets on this page.")
        if len(tickets) == 6:
            rows.append([button("More", f"queue:{page+1}")])
        self.send(user_id, "\n".join(lines), rows)

    def show_ticket(self, user_id, ticket_id, group=None):
        """Show the full ticket. `group` (set only after the caller has checked the tap came from the
        configured group) shows it there instead of in a private chat, with status buttons for everyone in it."""
        chat, thread = (group["chat_id"], group["thread_id"]) if group else (user_id, None)
        ticket = self.store.get_ticket(ticket_id)
        if not ticket or not (group or user_id == ticket["requester_id"] or self.is_printer(user_id)):
            self.send(chat, "Ticket not found.", thread_id=thread)
            return
        text = self.summary(ticket, ticket_id) + f"\n<b>Status:</b> {STATUS[ticket['status']]}"
        if ticket["source"]:
            text += f"\nSource: {esc(ticket['source'])}"
        if ticket["return_reason"]:
            text += f"\nReturn reason: {esc(ticket['return_reason'])}"
        if ticket["estimated_completion"]:
            text += f"\nEstimated completion: {esc(ticket['estimated_completion'])}"
        if ticket["pickup_details"]:
            text += f"\nCollection: {esc(ticket['pickup_details'])}"
        rows = []
        if group or self.is_printer(user_id):
            actions = {
                "pending": [[button("Approve", f"act:approve:{ticket_id}"), button("Return with reason", f"act:return:{ticket_id}")]],
                **{status: [[button("Ready for collection", f"act:ready:{ticket_id}")]] for status in READY_FROM},
                "ready": [[button("Mark collected", f"act:collected:{ticket_id}")]],
            }
            rows = list(actions.get(ticket["status"], []))
            rows.append([button("Send files here", f"gfiles:{ticket_id}")] if group else [button("Back to queue", "queue:0")])
        elif ticket["status"] == "returned":
            rows = [[button("Fix and resubmit", f"resubmit:{ticket_id}")]]
        self.send(chat, text, rows, thread_id=thread)
        if not group and self.is_printer(user_id):
            # Reuse Telegram's stored documents. No bot-side download or recompression.
            try:
                self.send_artwork(user_id, ticket)
            except TelegramError as exc:
                self.send(user_id, f"A file could not be sent: {esc(exc)}")

    def send_artwork(self, chat_id, ticket, thread_id=None):
        files = ticket_files(ticket)
        for index, file in enumerate(files, 1):
            payload = {"chat_id": chat_id, "document": file["file_id"],
                       "caption": f"Ticket #{ticket['id']} · file {index}/{len(files)} · {file['file_name'][:120]}"}
            if thread_id:
                payload["message_thread_id"] = thread_id
            self.api.call("sendDocument", payload)

    def handle_callback(self, callback):
        sender = callback.get("from", {})
        user_id = sender.get("id")
        data = callback.get("data", "")
        if not user_id:
            return
        if callback.get("message", {}).get("chat", {}).get("type") in ("group", "supergroup"):
            self.handle_group_callback(callback, user_id, data)
            return
        self.answer(callback["id"])
        if data.startswith("new:") and not self.is_printer(user_id):
            source = data[4:]
            self.start_draft(user_id, source=None if source == "-" else source)
        elif data == "submit" and not self.is_printer(user_id):
            self.submit(user_id)
        elif data == "files:done" and not self.is_printer(user_id):
            self.complete_upload(user_id)
        elif data == "cancel":
            self.store.delete_draft(user_id)
            self.send(user_id, "Form cancelled.")
        elif data.startswith("keep:") and not self.is_printer(user_id):
            step = data[5:]
            draft = self.store.get_draft(user_id)
            if draft and draft["ticket_id"] and draft["step"] == step and (ticket_files(draft["data"]) if step == "file" else draft["data"].get(step) is not None):
                self.advance(user_id, draft, draft["data"])
            else:
                self.send(user_id, "That option is no longer available.")
        elif data.startswith("resubmit:") and not self.is_printer(user_id):
            ticket = self.ticket_from_callback(data, user_id)
            if ticket and ticket["requester_id"] == user_id and ticket["status"] == "returned":
                self.start_draft(user_id, ticket=ticket)
            else:
                self.send(user_id, "This ticket cannot be resubmitted.")
        elif data.startswith("ticket:"):
            ticket = self.ticket_from_callback(data, user_id)
            if ticket:
                self.show_ticket(user_id, ticket["id"])
        elif data.startswith("my:") and not self.is_printer(user_id):
            self.show_my_tickets(user_id, min(int(data[3:]) if data[3:].isdigit() else 0, 1000))
        elif data.startswith("queue:") and self.is_printer(user_id):
            self.show_queue(user_id, min(int(data[6:]) if data[6:].isdigit() else 0, 1000))
        elif data == "closeall_ask" and user_id == self.printer_id:
            self.offer_close_all(user_id)
        elif data == "closeall_yes" and user_id == self.printer_id:
            self.close_all(user_id)
        elif data == "closeall_no" and user_id == self.printer_id:
            self.send(user_id, "OK, nothing was closed.")
        elif data == "printers" and self.is_printer(user_id):
            self.show_printers(user_id)
        elif data == "reporters" and user_id == self.printer_id:
            self.show_reporters(user_id)
        elif data == "report" and self.can_view_reports(user_id):
            self.show_usage_report(user_id)
        elif data.startswith("rmprinter:") and user_id == self.printer_id:
            self.confirm_remove_printer(user_id, data[10:])
        elif data.startswith("rmprinter_yes:") and user_id == self.printer_id:
            self.remove_printer(user_id, data[14:])
        elif data.startswith("rmreporter:") and user_id == self.printer_id:
            self.confirm_remove_reporter(user_id, data[11:])
        elif data.startswith("rmreporter_yes:") and user_id == self.printer_id:
            self.remove_reporter(user_id, data[15:])
        elif data.startswith("act:") and self.is_printer(user_id):
            self.handle_staff_action(user_id, data)
        else:
            self.send(user_id, "That action is not available.")

    def handle_group_callback(self, callback, user_id, data):
        """Buttons in the configured group work for everyone in it; any other group is refused."""
        message = callback["message"]
        chat = message["chat"]
        if chat["id"] != self.group_chat_id():
            self.answer(callback["id"], "This group is not set up for print tickets.", alert=True)
            return
        self.answer(callback["id"])
        thread = message.get("message_thread_id") if message.get("is_topic_message") else None
        group = {"chat_id": chat["id"], "thread_id": thread,
                 "name": callback.get("from", {}).get("first_name") or "Someone"}
        kind, _, rest = data.partition(":")
        if kind == "ticket" and rest.isdigit():
            self.show_ticket(user_id, int(rest), group=group)
        elif kind == "gfiles" and rest.isdigit():
            ticket = self.store.get_ticket(int(rest))
            if ticket:
                self.send_artwork(chat["id"], ticket, thread)
            else:
                self.send(chat["id"], "Ticket not found.", thread_id=thread)
        elif kind == "act":
            self.handle_staff_action(user_id, data, group=group)

    def ticket_from_callback(self, data, user_id):
        ticket_id = data.partition(":")[2]
        ticket = self.store.get_ticket(int(ticket_id)) if ticket_id.isdigit() else None
        if not ticket or not (user_id == ticket["requester_id"] or self.is_printer(user_id)):
            self.send(user_id, "Ticket not found.")
            return None
        return ticket

    def handle_staff_action(self, user_id, data, group=None):
        chat, thread = (group["chat_id"], group["thread_id"]) if group else (user_id, None)

        def say(text, markup=None):
            self.send(chat, text, markup=markup, thread_id=thread)

        def ask(question):
            if group:
                mention = f'<a href="tg://user?id={user_id}">{esc(group["name"])}</a>'
                say(f"{mention}: {question} Reply to this message, or send /cancel to stop.",
                    markup={"force_reply": True, "selective": True})
            else:
                say(question + " Use /cancel to stop.")

        parts = data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            say("Invalid ticket action.")
            return
        action, ticket_id = parts[1], int(parts[2])
        ticket = self.store.get_ticket(ticket_id)
        if not ticket:
            say("Ticket not found.")
            return
        suffix = "@group" if group else ""
        if action in ("approve", "return"):
            if ticket["status"] != "pending":
                say("This ticket is no longer pending approval.")
                return
            self.store.set_staff_prompt(user_id, ticket_id, action + suffix)
            ask("When can you complete this ticket? Send an estimated date and time." if action == "approve"
                else "Why are you returning this request? Send a reason for the requester.")
            return
        transitions = {"collected": ("ready", "collected")}
        if action == "ready":
            if ticket["status"] not in READY_FROM:
                say("Approve the ticket first." if ticket["status"] == "pending" else "This ticket cannot be marked ready right now.")
                return
            self.store.set_staff_prompt(user_id, ticket_id, "ready" + suffix)
            ask("Where and when should the requester collect it? Send the pickup details.")
            return
        if action not in transitions:
            say("Unknown ticket action.")
            return
        expected, status = transitions[action]
        self.finish_transition(user_id, ticket_id, expected, status, group=group)

    def handle_staff_text(self, user_id, text):
        prompt = self.store.get_staff_prompt(user_id)
        if not prompt:
            self.send(user_id, "Use /queue to view tickets.")
            return
        if prompt["action"].endswith("@group"):
            self.send(user_id, "That step was started in the group. Reply to my message there, or send /cancel here to drop it.")
            return
        if not text or len(text) > 500:
            self.send(user_id, "Send a text answer between 1 and 500 characters.")
            return
        expected, status, field = PROMPT_TARGETS[prompt["action"]]
        self.finish_transition(user_id, prompt["ticket_id"], expected, status, text, field)
        self.store.delete_staff_prompt(user_id)

    def finish_transition(self, user_id, ticket_id, expected, status, detail=None, field=None, group=None):
        chat, thread = (group["chat_id"], group["thread_id"]) if group else (user_id, None)
        if expected is None:  # "ready" is allowed from Approved (or an older Printing/Printed ticket)
            current = self.store.get_ticket(ticket_id)
            expected = current["status"] if current and current["status"] in READY_FROM else "approved"
        try:
            ticket = self.store.transition(ticket_id, user_id, expected, status, detail=detail, field=field)
        except ValueError as exc:
            self.send(chat, esc(exc), thread_id=thread)
            return
        by = f" by {esc(group['name'])}" if group else ""
        self.send(chat, f"Ticket <b>#{ticket_id}</b> is now <b>{STATUS[status]}</b>{by}.",
                  [[button("Open ticket", f"ticket:{ticket_id}")]], thread_id=thread)
        self.notify_transition(ticket, status, detail)

    def notify_transition(self, ticket, status, detail=None):
        ticket_id = ticket["id"]
        message = f"Ticket <b>#{ticket_id}</b>: {STATUS[status]}."
        if status == "returned":
            message += f"\nReason: {esc(detail)}\nFix the request and resubmit the same ticket."
            rows = [[button("Fix and resubmit", f"resubmit:{ticket_id}")]]
        else:
            if status == "approved":
                message += f"\nEstimated completion: {esc(detail)}"
            elif status == "ready":
                message += f"\nCollection: {esc(detail)}"
            rows = [[button("View ticket", f"ticket:{ticket_id}")]]
        self.safe_send(ticket["requester_id"], message, rows)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("BOT_TOKEN", "").strip()
    printer_id = os.environ.get("PRINTER_USER_ID", "").strip()
    if not token or not printer_id.isdigit():
        raise SystemExit("Set BOT_TOKEN and numeric PRINTER_USER_ID. See .env.example.")
    store = Store(os.environ.get("DATABASE_PATH", "./data/print_requests.sqlite3"))
    bot = PrintBot(TelegramAPI(token, os.environ.get("BOT_API_BASE", "https://api.telegram.org")),
                   store, printer_id, os.environ.get("PRINTER_CLAIM_CODE"), os.environ.get("WEB_APP_URL"))
    while True:
        try:
            webhook = bot.api.call("getWebhookInfo", {})
            if webhook.get("url"):
                if os.environ.get("ALLOW_LOCAL_POLLING") != "1":
                    LOG.info("Telegram is using a webhook. Local polling was not started.")
                    store.close()
                    return
                bot.api.call("deleteWebhook", {"drop_pending_updates": False})
            break
        except TelegramError as exc:
            LOG.warning("Telegram startup error: %s; retrying in 5 seconds", exc)
            time.sleep(5)
    LOG.info("Print request bot started (printer user ID %s)", bot.printer_id)
    offset = None
    try:
        while True:
            try:
                payload = {"timeout": 30, "allowed_updates": ["message", "callback_query"]}
                if offset is not None:
                    payload["offset"] = offset
                updates = bot.api.call("getUpdates", payload)
                for update in updates:
                    update_id = update["update_id"]
                    if not store.has_update(update_id):
                        try:
                            bot.handle(update)
                        except Exception:
                            LOG.exception("Failed to process update %s", update_id)
                        finally:
                            store.mark_update(update_id)
                    offset = update_id + 1
            except TelegramError as exc:
                LOG.warning("Telegram polling error: %s; retrying in 5 seconds", exc)
                time.sleep(5)
    except KeyboardInterrupt:
        LOG.info("Stopping print request bot")
    finally:
        store.close()


if __name__ == "__main__":
    main()
