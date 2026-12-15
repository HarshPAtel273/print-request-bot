# Print request Telegram bot

This bot handles print requests in private Telegram chats. Requesters can send up to 10 PDFs or image files as **Files/Documents** on one ticket, then complete a guided Telegram Mini App form with a final review. The printer has a private Mini App ticket desk to approve requests, return them with a reason, give a completion estimate, and update collection status. A returned ticket can be corrected and resubmitted under the same ticket number. The original chat form remains available.

## Set it up

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. In this folder, copy `.env.example` to `.env`. Fill in `BOT_TOKEN`, leave `PRINTER_USER_ID=0`, and set a long random `PRINTER_CLAIM_CODE`. Keep `.env` private. If you already know the printer's numeric Telegram ID, you can set `PRINTER_USER_ID` directly instead.
3. Run `sh start.sh` from this folder. There are no third-party Python dependencies; Python 3.9 or later is sufficient.
4. From the printer's Telegram account, send `/claim YOUR_CODE` to the bot, then `/start`. The bot remembers this account as the printer, including after restarts. The code works only once. Telegram does not allow a bot to start a private conversation with them.
5. Keep the bot running on a computer or server that stays online. Put its link in each requester channel: `https://t.me/YOUR_BOT_USERNAME?start=CHANNEL_NAME`. Use a short channel name with letters, numbers, underscores, or hyphens. The printer need not be in those channels. The request itself happens in the requester's private chat with the bot.

The local bot uses long polling and SQLite. Only run one copy against the same token and database. When a Telegram webhook is active, local polling refuses to start unless `ALLOW_LOCAL_POLLING=1` is explicitly set; that override switches Telegram away from the hosted webhook.

## Vercel deployment

Vercel runs `api/webhook.py` when Telegram sends an update. Tickets, drafts, printer identity, and processed update IDs are stored in a separate Neon PostgreSQL database. Telegram verifies each webhook call using `TELEGRAM_WEBHOOK_SECRET`. Keep the bot token, printer ID, webhook secret, database URL, deployment origin, and bot username in private environment configuration rather than repository documentation.

Set Telegram's webhook to `https://YOUR_DEPLOYMENT_ORIGIN/api/webhook` and set `WEB_APP_URL` to `https://YOUR_DEPLOYMENT_ORIGIN/miniapp/index.html`. The Mini App must be opened from a bot button inside Telegram. A real end-to-end Mini App request from another Telegram account remains the final operational check.

### Using the Mini App

1. The requester sends `/start`, taps **New print request**, and sends each PDF, PNG, JPEG, or other image using Telegram's **File/Document** option. After all files appear in the list, they tap **Done uploading** in the bot chat or Mini App. A ticket can contain up to 10 files; size, paper, and copies apply to every file. `/app` opens an existing upload or form.
2. The form lists every file, asks the requester to confirm them, then collects print size, paper, copies, requested due date, destination, and purpose. Print size offers 18 × 24 and 24 × 36 inch poster presets plus custom width and height. At least one side must be 24 inches or less; artwork larger than 24 inches on both sides must be split into sections with a separate ticket for each section. Paper is chosen from a dropdown with Canvas Art paper, Glossy Photo Paper, Normal paper material, Adhesive (Sticker) material, Matte Polypropylene Banner roll, and an Other option for a specific stock. The due date is chosen from a calendar with past days disabled. Examples and hints use lighter text, invalid answers are shown inline, and a final review requires confirmation before submission. The server validates the answers again.
3. The printer sends `/start` and taps **Open ticket desk**. The desk lists open tickets, shows all order details and files, and can send all original files to the printer's Telegram chat. Approving requires an estimated completion time; returning requires a reason; marking ready requires collection details. Status changes notify the requester in Telegram.
4. The printer can tap **Preview requester side** at the bottom of the desk. This walks through the requester start screen, sample file upload, questions, and final review. The sample stays in the browser and cannot create a ticket.

The Mini App uses Telegram's signed launch data for authentication. The server verifies its signature and freshness, and checks that only the configured printer can manage tickets. Artwork is never uploaded through Vercel: the Mini App uses documents already stored by Telegram, avoiding web request size limits and image recompression.

### Desktop dashboard

Open `/dashboard/` on the deployment in a desktop browser. Sign in with the separate dashboard password; Telegram is not needed to sign in. The initial password is in the private, ignored `.dashboard-login.txt` file on the setup computer. Change it from the dashboard sidebar when needed. Sessions use a Secure, HttpOnly cookie that expires after seven days. Changing the password invalidates other sessions. The login endpoint limits attempts, and edits require the same browser origin.

- **All tickets** loads every submitted request, including returned, collected, and closed tickets, in pages of 200 with no silent overall limit. Search covers requester, ticket, filenames, purpose, destination, material, printer, and private notes. Filters and sorting help find overdue requests and material batches. Export CSV follows the current filters.
- **Open / edit** changes size, material, copies, due date, destination, purpose, status, estimate, collection instructions, and return reason. A revision check prevents overwriting a simultaneous bot or dashboard edit. Status changes send the existing requester notification. Ticket history records edits.
- **Your print plan** stores a separate planned print date, priority, assigned printer / print type, on-hold setting, and private notes. These fields do not change the requester's due date and are not exposed in the requester Mini App. The print planner groups outstanding print work by date and excludes work on hold or already ready for collection.
- **Files** lists every original on each ticket. PDFs and common images can be previewed; originals can be downloaded. PDFs use a self-hosted PDF.js renderer with pages rendered as they enter view, so the dashboard works in browsers without a built-in PDF viewer. Opening an exportable Telegram file first copies its exact bytes to the connected private Vercel Blob store. Browser copies use short-lived signed access links; the Telegram bot token is never sent to the browser. Telegram's hosted `getFile` API cannot export files above 20 MB. For those originals, the printer must use **Add browser copy** once and select the original from their computer. Direct uploads go to private Blob storage, preserving bytes and avoiding Vercel function upload limits. The copy must match the original's recorded file size; this is not a content identity check. TIFF and other unsupported preview types remain downloadable.

The Python dashboard endpoint uses `DASHBOARD_PASSWORD_HASH` (PBKDF2 SHA256, 600,000 iterations) and `DASHBOARD_SESSION_SECRET` environment variables. It stores a changed password hash in the database. `api/files.mjs` uses `@vercel/blob` and the connected private store's credentials. Install its dependency with `npm install` before local file-service tests. Both storage implementations add the dashboard tables without rewriting existing tickets. Requester display names are remembered from subsequent bot messages; the authenticated `refresh_requesters` action can backfill names from Telegram for older tickets without sending messages.

Validation includes 51 Python tests covering authentication, cross-origin rejection, complete ticket pagination, edit validation, legacy ticket sizes, status notifications, conflicts, and private file grants, plus the existing bot workflows. A local browser walkthrough verified sign-in, search, saving a hold/print plan, persistence after reload, planning views, and image preview. The private Blob service was checked with a disposable upload/download whose bytes matched exactly.

## Commands

| Requester | Printer |
| --- | --- |
| `/start` — menu | `/start` — printer desk |
| `/new` — new request | `/queue` — open tickets |
| `/done` — finish adding files |  |
| `/app` — continue the Mini App form | `/app` — open the Mini App desk |
| `/my` — ticket history | `/ticket 12` — open ticket 12 |
| `/ticket 12` — view own ticket | `/id` — see own Telegram ID |
| `/cancel` — stop current form | `/cancel` — stop current action |
| `/report` — usage charts, if appointed | `/report` — tickets done and paper used |
|  | `/sample` — preview a sample ticket |
|  | `/claim CODE` — one-time printer setup |
|  | `/addreporter` — appoint a report viewer |
|  | `/reporters` — list appointed reporters |

The requester is asked for artwork, size, paper, copies, requested due date, destination, and purpose. The Mini App uses a calendar for dates; the older chat form accepts `YYYY-MM-DD`. To revise a returned request, the requester can keep current values or replace them, then submit the same ticket again.

## More printers and a printer group

- **Add a printer:** in your private chat with the bot, the main printer (the account in `PRINTER_USER_ID`) sends `/addprinter` and taps **Add a printer**. Telegram's person picker opens; choose the person (sharing a contact also works). To remove someone, send `/printers` and tap **Remove NAME**, then confirm. `/start` also has a **Manage printers** button. The person must open the bot and send `/start` once so it can message them; the bot tells you if it could not. Added printers get every new-ticket notification, the same queue and Mini App desk, and can approve, return, and update tickets. They cannot add or remove printers, and they cannot submit requests. The list, with names, is stored in the database's `settings` table, so no redeploy is needed to change it.
- **Appoint a reporter:** the main printer sends `/addreporter` (or taps **Manage reports** on `/start`) and picks the person the same way. That person can open `/report` and the Mini App **Usage report** to see collected tickets, prints (copies × files), paper used, sizes, and status mix. They cannot approve, return, or collect tickets, and they can still submit their own print requests. Printers open the same charts from the ticket desk. Collected tickets count as done; bulk-closed tickets are counted separately. The Mini App can show this month, the last 30 days, or all time.
- **Group notifications and control:** add the bot to a group, then a printer sends `/setgroup@YOUR_BOT_USERNAME` in that group. In a group with topics, send it **inside the topic you want**: requests are then posted only in that topic (send it in the General topic to use General). Run it again in another topic to move them. Each new or resubmitted ticket is posted with its details (never the file IDs) and an **Open ticket** button. **Everyone in that group** can tap it to see the full ticket in the group, tap **Send files here** to post the original files in the group, and change the status with the buttons (Approve, Return, Ready for collection, Mark collected). Steps that need text (estimate, return reason, pickup details) ask the person to reply to the bot's message in the group; `/cancel` in the group drops it. Requesters are notified as usual, and each change is recorded under the person who made it. Because membership is the only check, keep this group private. Buttons in any other group are refused. `/unsetgroup` in the group turns it off. Group members are not printers: they cannot use the queue, the Mini App desk, `/closeall`, or the printer list.
- Status changes (approved, ready for collection, and so on) are still sent only to the requester.
- **Close all tickets:** only the main printer can send `/closeall` (or tap **Close all tickets** on `/start`). The bot shows how many tickets are open and asks for confirmation. On **Yes**, every open ticket becomes **Closed** and leaves the queue, and any half-finished approve/return prompt is cleared. Requesters are not notified. Tickets already collected or returned for changes are left as they are, and closed tickets cannot be reopened from the bot.

## Ticket states

`Pending approval` → `Approved` → `Ready for collection` → `Collected`

There are no separate printing steps. Tickets that were already marked Printing or Printed before this change can still be marked ready.

From `Pending approval`, the printer can instead return the request with a mandatory reason. The requester then corrects and resubmits it for approval.

## Original files and large uploads

Ask requesters to choose Telegram's **File/Document** upload option, even for images. The bot rejects photo messages because Telegram may compress them. It saves each file reference and sends those existing documents to the printer; it does not download or recompress the artwork. This also avoids the standard Bot API's 20 MB download limit for the current workflow. If you later need automated file inspection, conversion, or archiving, plan a locally hosted Bot API server and suitable storage.

## Security and operations

- Only printers can see the printer queue or change ticket status. Appointed reporters can open the usage report but cannot change tickets. Requesters can see only their own tickets.
- If `PRINTER_USER_ID=0`, the printer can claim the role with `PRINTER_CLAIM_CODE`. While no printer is connected, the bot blocks new orders.
- Anyone who finds the bot can currently submit a request. The channel link records a source label, but is not an access control. Add an allowlist or channel membership check if requests must be restricted.
- The bot token and database stay on the machine where this runs. Do not commit `.env` or the `data/` directory.
- A ticket remains saved if Telegram cannot deliver a notification. The printer can still find it with `/queue`, and the requester can find it with `/my`.
- Do not enable Telegram's content protection on files the printer must download.

## Verify locally

Run `python3 -m unittest discover -s tests -v` in this folder. These tests exercise the request, return, resubmit, approval, collection, Mini App authentication, review requirements, reporter appointment, usage totals, and role checks without needing a Telegram token. The deployed assets and signed, read-only printer API have also been checked; a human test inside Telegram remains useful to confirm the in-app launch experience.

## Configuration

| Variable | Meaning |
| --- | --- |
| `BOT_TOKEN` | Token from @BotFather; required |
| `PRINTER_USER_ID` | Numeric ID of the printer's Telegram account, or `0` to use the claim code |
| `PRINTER_CLAIM_CODE` | One-time code for the printer to claim the role when `PRINTER_USER_ID=0` |
| `DATABASE_PATH` | SQLite file path; defaults to `./data/print_requests.sqlite3` |
| `BOT_API_BASE` | Optional local Bot API server URL; defaults to `https://api.telegram.org` |
| `WEB_APP_URL` | Private HTTPS Mini App URL, e.g. `https://YOUR_DEPLOYMENT_ORIGIN/miniapp/index.html`; enables bot buttons |
| `PRINT_DESK_TIMEZONE` | Calendar timezone for deciding which day is “today”; defaults to `America/New_York` |
