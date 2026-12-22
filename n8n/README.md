# n8n workflows: case notifications and follow-ups

n8n only **runs things on a schedule**. The backend stays the source of truth for cases, follow-up state and
which messages exist. Nothing is sent to WhatsApp and Kipps.AI is not connected: delivery is **simulated**.

| Workflow file | Schedule | What it does |
|---|---|---|
| `workflows/rfd-deliver-notifications.json` | every minute | `POST /api/v1/automation/notifications/claim` → one item per notification → **Deliver (SIMULATED)** (a NoOp node) → `POST /api/v1/automation/notifications/{id}/delivered` |
| `workflows/rfd-run-follow-ups.json` | every 15 minutes | `POST /api/v1/automation/followups/run-due` (the backend queues due follow-ups / the one reminder; the workflow above delivers them) |

## Setup

1. Set `AUTOMATION_API_KEY` in `.env` (generate one: `python -c "import secrets; print(secrets.token_hex(32))"`).
2. Start n8n:
   - Docker: `docker compose --profile automation up -d n8n` → http://127.0.0.1:5678
   - or without Docker, in PowerShell (tested version 1.123.110; needs **Node.js 22+**, tested with 24.14, because its
     `isolated-vm` package does not install on Node 20):
     ```powershell
     $env:N8N_LISTEN_ADDRESS="127.0.0.1"; $env:N8N_SECURE_COOKIE="false"; $env:N8N_DIAGNOSTICS_ENABLED="false"
     $env:N8N_USER_FOLDER="$PWD\data\n8n"   # n8n's own data, git-ignored
     npx --yes n8n@1.123.110
     ```
     If n8n says `Command "start" not found`, the package `@opentelemetry/instrumentation` is missing: run
     `npm install @opentelemetry/instrumentation@0.220.0` in the `npm-cache\_npx\<id>` folder that contains n8n.
3. In n8n create a credential **Header Auth** named `RFD Automation Key`:
   name `X-Automation-Key`, value = your `AUTOMATION_API_KEY`. Never put the key in the workflow files.
4. Import both files (Workflows → Import from file). In each **HTTP Request** node select the `RFD Automation Key`
   credential.
5. API address in the HTTP nodes: `http://api:8000` works inside docker compose. For an API running on your
   computer use `http://host.docker.internal:8001` (n8n in Docker) or `http://127.0.0.1:8001` (`npx n8n`).
6. Activate the workflows.

## Real WhatsApp delivery

`workflows/rfd-deliver-notifications-kipps.json` replaces the simulated delivery workflow (activate only one of
the two). Every minute it claims pending notifications and, for each one:

- **WhatsApp user** (the item has `rfd_contact`): finds the Kipps contact whose custom field `rfd_contact` equals
  it (the field's id is looked up by name) and takes its phone number. Then, by the **Settings** value `send_mode`:
  - `meta_text` (default): sends the notification as a normal WhatsApp text through Meta's Cloud API from the same
    business number (`POST https://graph.facebook.com/<version>/<phone number id>/messages`). The phone number id and
    the WhatsApp token are read at run time from Kipps (`GET /integrations/whatsapp-user/`), where they are already
    saved, so no Meta app or token setup is needed (the number is shared with Kipps, so Meta will not let it be
    added to another app). Free, no template and
    no payment method needed, but **only within 24 hours of the user's last message** (Meta refuses it otherwise).
  - `kipps_template`: sends the approved template `rfd_case_update` with `{{1}}` = `template_text` through Kipps
    (`POST /integrations/external/whatsapp/send-template/`). Works any time, needs an approved template and a
    payment method on the WhatsApp Business account.

  Sent -> `/delivered` (channel `meta_text` or `kipps`); contact not found or a send error -> `/failed` with the
  reason (retried up to 5 times).
- **Not WhatsApp** (test chat, demo cases): marked delivered with channel `simulated`, as before.

Setup (once), all secrets typed into n8n by the owner, never into code, Git or a chat:
1. The Kipps flow saves `rfd_contact` on the contact (API / Webhook box: `rfd_contact` -> `rfd_contact`;
   Update Contact box: field `rfd_contact` = `{{rfd_contact}}`).
2. n8n **Header Auth** credentials: **RFD automation key** (`X-Automation-Key` = the API's `AUTOMATION_API_KEY`),
   **Kipps API key** (`Authorization` = `Api-Key <key>`). No Meta credential is needed.
3. **Settings** node: `send_mode` and `api_url`
   (`http://127.0.0.1:8001` with `npx n8n`, `http://api:8000` in Docker Compose; set the same address in
   `rfd-run-follow-ups.json` for follow-ups).

## Testing without n8n

The test chat (`scripts/chat_web.py`, 📣 panel) calls the same backend functions: **Deliver pending** = the first
workflow, **Run now (+hours)** = the second one with the clock moved forward.
