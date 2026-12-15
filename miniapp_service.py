"""Authenticated Telegram Mini App operations, shared by the Vercel endpoint."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from bot import MAX_FILES, PrintBot, READY_FROM, STATUS, TelegramError, button, esc, print_desk_today, print_desk_tz, report_windows
from storage import FIELDS, ticket_files


class AppError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def verify_init_data(raw, token, *, current_time=None):
    """Validate Telegram's signed launch data and return its user ID."""
    if not raw or len(raw) > 8192 or not token:
        raise AppError("Open this app from the bot in Telegram.", 401)
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
        fields = dict(pairs)
        if len(pairs) != len(fields) or not fields.get("hash"):
            raise ValueError()
        signature = fields.pop("hash")
        if len(signature) != 64:
            raise ValueError()
        check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError()
        now = int(current_time if current_time is not None else time.time())
        auth_date = int(fields["auth_date"])
        if auth_date > now + 60 or now - auth_date > 86400:
            raise ValueError()
        user = json.loads(fields["user"])
        user_id = user["id"]
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            raise ValueError()
        return user_id
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise AppError("Telegram sign-in expired or could not be verified. Reopen the app from the bot.", 401) from None


def public_ticket(ticket):
    result = {key: ticket.get(key) for key in (
        "id", "requester_id", "source", "file_name", "file_size", "size", "paper",
        "copies", "due_date", "destination", "purpose", "status", "return_reason",
        "estimated_completion", "pickup_details", "created_at", "updated_at")}
    result["files"] = [{"file_name": f["file_name"], "file_size": f.get("file_size")}
                       for f in ticket_files(ticket)]
    return result


def usage_payload(store):
    tz = print_desk_tz()
    return {key: store.usage_report(start, end, tz) for key, (start, end) in report_windows().items()}


def state(store, user_id, is_printer, is_reporter=False):
    if is_printer or is_reporter:
        report = usage_payload(store)
    if is_printer:
        tickets = store.list_tickets(open_only=True, limit=100)
        return {"role": "printer", "today": print_desk_today().isoformat(),
                "tickets": [public_ticket(t) for t in tickets],
                "open_count": store.count_open(), "statuses": STATUS, "report": report}
    if is_reporter:
        return {"role": "reporter", "today": print_desk_today().isoformat(),
                "report": report, "statuses": STATUS}
    draft = store.get_draft(user_id)
    tickets = store.list_tickets(requester_id=user_id, limit=20)
    if draft:
        files = ticket_files(draft["data"])
        safe_data = {key: value for key, value in draft["data"].items()
                     if key not in ("file_id", "files", "upload_started")}
        safe_data["files"] = [{"file_name": f["file_name"], "file_size": f.get("file_size")}
                              for f in files]
        safe_data["file_uploaded"] = bool(files)
        draft = {**draft, "data": safe_data}
    return {"role": "requester", "today": print_desk_today().isoformat(), "draft": draft,
            "tickets": [public_ticket(t) for t in tickets], "statuses": STATUS}


def validate_request(data, draft):
    if not isinstance(data, dict):
        raise AppError("Please complete the print form.")
    if not draft or not ticket_files(draft["data"]):
        raise AppError("Send at least one PDF or image as a File/Document in the bot chat first.")
    if draft["step"] == "file":
        raise AppError("Tap Done uploading before sending your request.")
    if len(ticket_files(draft["data"])) > MAX_FILES:
        raise AppError(f"A ticket can have up to {MAX_FILES} files.")
    if data.get("confirm_file") is not True or data.get("confirm_details") is not True:
        raise AppError("Confirm the original file and review your print details before submitting.")
    output = dict(draft["data"])
    for step in ("size", "paper", "copies", "due_date", "destination", "purpose"):
        value = data.get(step)
        if not isinstance(value, str):
            raise AppError(f"Check the {step.replace('_', ' ')} field.")
        try:
            output[step] = PrintBot.validate(step, value)
        except ValueError as exc:
            raise AppError(f"{step.replace('_', ' ').capitalize()}: {exc}") from None
    if any(output.get(key) is None for key in FIELDS):
        raise AppError("The print form is incomplete.")
    return output


def finish_upload(bot, store, user_id):
    if bot.is_printer(user_id):
        raise AppError("Only requesters can upload artwork.", 403)
    draft = store.get_draft(user_id)
    if not draft or draft["step"] != "file" or not ticket_files(draft["data"]):
        raise AppError("Send at least one PDF or image as a File/Document first.")
    try:
        bot.complete_upload(user_id)
    except TelegramError:
        pass  # The draft has advanced; the Mini App can continue without a chat notice.
    return state(store, user_id, bot.is_printer(user_id), bot.is_reporter(user_id))


def submit_request(bot, store, user_id, payload):
    if bot.is_printer(user_id):
        raise AppError("The printer account cannot create a request.", 403)
    draft = store.get_draft(user_id)
    if not draft:
        raise AppError("Start a request and upload a file in the bot chat first.")
    data = validate_request(payload, draft)
    if draft["ticket_id"]:
        ticket = store.get_ticket(draft["ticket_id"])
        if not ticket or ticket["requester_id"] != user_id or ticket["status"] != "returned":
            raise AppError("This ticket can no longer be resubmitted.", 409)
    store.save_draft(user_id, "review", data, draft["ticket_id"], draft["source"])
    ticket_id = bot.submit(user_id)
    if not ticket_id:
        raise AppError("Could not submit this request. Open the bot chat and try again.", 409)
    return {"ticket": public_ticket(store.get_ticket(ticket_id))}


ACTION_RULES = {
    "approve": ("pending", "approved", "estimated_completion"),
    "return": ("pending", "returned", "return_reason"),
    "ready": (None, "ready", "pickup_details"),  # from Approved, or an older Printing/Printed ticket
    "collected": ("ready", "collected", None),
}


def printer_action(bot, store, user_id, payload):
    if not bot.is_printer(user_id):
        raise AppError("Only the printer can manage tickets.", 403)
    if not isinstance(payload, dict):
        raise AppError("Invalid ticket action.")
    action = payload.get("action")
    ticket_id = payload.get("ticket_id")
    if action not in ACTION_RULES or type(ticket_id) is not int or ticket_id <= 0:
        raise AppError("Invalid ticket action.")
    expected, status, field = ACTION_RULES[action]
    if expected is None:
        current = store.get_ticket(ticket_id)
        expected = current["status"] if current and current["status"] in READY_FROM else "approved"
    detail = None
    if field:
        detail = payload.get("detail")
        if not isinstance(detail, str) or not 1 <= len(detail.strip()) <= 500:
            raise AppError("Enter a clear answer between 1 and 500 characters.")
        detail = detail.strip()
    try:
        ticket = store.transition(ticket_id, user_id, expected, status, detail=detail, field=field)
    except ValueError as exc:
        raise AppError(str(exc), 409) from None
    bot.notify_transition(ticket, status, detail)
    return {"ticket": public_ticket(ticket)}


def send_original(bot, store, user_id, ticket_id):
    if not bot.is_printer(user_id):
        raise AppError("Only the printer can receive artwork.", 403)
    if type(ticket_id) is not int or ticket_id <= 0:
        raise AppError("Invalid ticket number.")
    ticket = store.get_ticket(ticket_id)
    if not ticket:
        raise AppError("Ticket not found.", 404)
    try:
        bot.send_artwork(user_id, ticket)
    except TelegramError:
        raise AppError("Telegram could not send every file. Try again from the bot chat.", 502) from None
    return {"ok": True, "file_count": len(ticket_files(ticket))}
