# MailMind AI

**Your Inbox, Understood.** MailMind is a Gmail-focused productivity assistant built as one modular Flask application. It connects to Gmail with read-only OAuth, synchronizes and normalizes recent messages, provides inbox search and unread/attachment views, includes recent-message analytics, and offers Gemini briefings and inbox Q&A when configured.

## App overview and data flow

Flask serves the Jinja2 interface and JSON-friendly health endpoint. Blueprints own the dashboard and Google OAuth routes. Services handle OAuth credential refresh, encrypted token storage, and read-only Gmail API calls. SQLAlchemy stores the Google identity and encrypted credentials in PostgreSQL; Flask-Migrate manages schema changes. The browser receives a signed session cookie containing only the connected Google account ID. Gmail access is limited to `gmail.readonly` plus OpenID email identity scopes.

```mermaid
flowchart LR
    Browser[Browser / Jinja2] --> Flask[Flask app factory]
    Flask --> Auth[Auth blueprint]
    Flask --> Dashboard[Dashboard blueprint]
    Auth --> GoogleOAuth[Google OAuth 2.0]
    Dashboard --> Gmail[Gmail API · read only]
    Auth --> TokenService[Credential encryption service]
    TokenService --> DB[(PostgreSQL / Neon)]
    Dashboard --> DB
```

The dashboard fetches up to 20 recent Gmail messages in full format. The processing service decodes MIME parts, stores plain text and sanitized HTML, and records attachment metadata without downloading attachment bytes. Records are scoped to the connected Google account and deduplicated by Gmail message ID. OAuth credentials are encrypted with Fernet before they are stored; email content is stored in the configured database. Keep database access and the encryption key private. Losing the encryption key means users must reconnect Gmail.

Gemini is called server-side using `GEMINI_API_KEY`; no key is sent to the browser. AI currently analyzes the latest synced sample (up to `MAILMIND_MAX_EMAILS`) for on-demand summaries and Q&A. Email content is sent to Google's Gemini API when an AI action is used. Do not enable AI for a mailbox unless that data sharing is acceptable to its owner.

The Telegram bot sends a time-aware greeting, the selected local date, the exact Inbox total for that date, the number Gemini reviewed, Gemini-selected important messages, and up to five other recent subjects. It also accepts private-chat requests for historical digests: `/today`, `/yesterday`, `/digest 2026-12-03`, and `/last`; plain-language date requests and follow-ups such as “the day before that” are interpreted with Gemini. Use `/email <subject>` or ask “show email about induction” to receive a matching synced email's sender, date, text, and Gmail link. Create one-time meeting reminders in **Reminders** with an event time, timezone, and joining link; the Telegram worker sends the reminder in the five-minute window before the event. `/help` lists the bot instructions. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and `GEMINI_API_KEY` in `.env`, apply database migrations, connect exactly one Gmail account in MailMind, then choose Daily, Weekdays, or a one-time date and an IANA timezone in **AI mail digest**. Gemini receives each candidate's sender, subject, snippet, and a bounded plain-text body for analysis. Telegram polling only handles messages from the configured chat ID. AI selection can be imperfect; users should review linked mail before acting.

## Windows setup in VS Code

Open this folder in VS Code, then run the following in a PowerShell terminal:

```powershell
py -3.13 --version
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

If PowerShell blocks virtual-environment activation, run this once for your Windows user, then activate again:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

Open `.env` and replace `SECRET_KEY` and `TOKEN_ENCRYPTION_KEY` with locally generated values. These commands print random values; paste them into your local `.env` file and do not share or commit them:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Add your Gemini API key to `GEMINI_API_KEY` in `.env` when you are ready to enable AI. The default model is configurable with `GEMINI_MODEL` (default `gemini-3.8-flash`). Without a key, Gmail, search, and analytics remain available and AI actions explain how to configure it.

### Configure PostgreSQL

Create a PostgreSQL database with Neon or a local PostgreSQL installation. In Neon, copy the connection string from the project dashboard and set it as `DATABASE_URL` in `.env`. Keep the URI scheme as provided; MailMind selects the Psycopg 3 SQLAlchemy driver automatically. For a local database, use a URL such as:

```text
postgresql+psycopg://mailmind:your-password@localhost:5432/mailmind
```

The app can use SQLite when `DATABASE_URL` is omitted, which is useful for a quick local smoke check. PostgreSQL is the intended development and production database.

### Configure Google OAuth

1. Create or select a project in Google Cloud Console.
2. Enable the **Gmail API** for that project.
3. Configure the OAuth consent screen. While it is in testing mode, add the Google account you will use as a test user.
4. Create an OAuth client ID for a **Web application**.
5. Add `http://127.0.0.1:5000/auth/google/callback` as an authorized redirect URI.
6. Download the client JSON and place it at the project root as `credentials.json`. Keep it private; it is ignored by Git.
7. Confirm `GOOGLE_REDIRECT_URI` in `.env` matches the authorized redirect URI exactly.

The app requests `openid`, `https://www.googleapis.com/auth/userinfo.email`, and `https://www.googleapis.com/auth/gmail.readonly`. The email scope uses Google's canonical URI so OAuthLib sees the same scope in the authorization request and token response. The app never asks for a Gmail password and cannot send or delete email.

### Create the database schema and start the app

Run once after setting `.env` and installing requirements. The initial schema migration is included in `migrations/`:

```powershell
flask --app wsgi:app db upgrade
python run_dev.py
```

`python run_dev.py` starts the timed digest worker automatically with the local web server. If you start Flask by another method, run the dedicated worker in a second terminal and keep it running:

```powershell
.\.venv\Scripts\python.exe -m app.telegram_scheduler
```

The worker long-polls the configured Telegram chat for digest requests and checks due schedules every 30 seconds. It stores Telegram's update offset and the last requested date in PostgreSQL so “the day before that” works across restarts. Failed scheduled deliveries retry at most three times per local day with a five-minute then ten-minute backoff; a worker attempt left in `sending` for more than 20 minutes is treated as stale. For deployment, run only one worker process alongside the Flask web service, with the same database and environment secrets.

### Deploying this personal app to Vercel

The repository includes Vercel configuration for the Flask web function and a digest worker daemon. Vercel Functions have temporary filesystems, so **do not use SQLite in production**. Create a persistent PostgreSQL database (for example, Neon) and copy its connection URL from the Neon dashboard's **Connect** panel into the Vercel `DATABASE_URL` environment variable. Use Neon’s actual remote hostname and database name; `localhost` only points to the machine running the app. MailMind uses synchronous SQLAlchemy with Psycopg, so the config converts a `postgresql+asyncpg://` URL to the installed synchronous driver automatically. The local `instance/mailmind.db` file is ignored by Git and is not uploaded; the deployed app starts with an empty database, so connect Gmail again after deployment unless you separately migrate your local data.

Set these Vercel Production environment variables: `DATABASE_URL`, `SECRET_KEY`, `TOKEN_ENCRYPTION_KEY`, `GOOGLE_CLIENT_CONFIG_JSON`, `GOOGLE_REDIRECT_URI`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and `FLASK_INSTANCE_PATH=/tmp/mailmind`. `GOOGLE_CLIENT_CONFIG_JSON` is the full OAuth client JSON object from `credentials.json`; store it as a protected environment variable and do not commit it. `GOOGLE_REDIRECT_URI` must be `https://YOUR-DEPLOYMENT-DOMAIN/auth/google/callback`; add that exact URL to the Google OAuth client's authorized redirect URIs. Keep `FLASK_DEBUG` disabled in production. Set `MAILMIND_DAILY_DIGEST_MAX` to a modest value such as 30 to keep Gmail analysis within function time limits.

After configuring the production database, run `flask --app wsgi:app db upgrade` once with `DATABASE_URL` set to that database. Import the GitHub repository into Vercel and deploy it. This repository declares a Flask web service and a `digest-worker` daemon; select the **Services** framework preset if Vercel asks for one. Services and Daemons availability is in beta and may require enabling the features in your Vercel account. The daemon is configured as one instance and requires the same database and secrets as the web app. Vercel functions/daemons do not persist local files, so all lasting app data must stay in PostgreSQL.

Open <http://127.0.0.1:5000>, choose **Connect Gmail**, and approve the read-only scope. The app redirects to Google and then displays the latest inbox messages. The **Sync inbox** button reloads the dashboard and fetches the current inbox view. `/health` returns a small health response.

For the local `http://127.0.0.1` callback, the app enables OAuthLib's insecure-transport exception only when `DEBUG` is enabled and the configured callback host is loopback. It is cleared for non-debug or non-loopback configurations. Production must use an HTTPS callback. The local server also removes OAuth callback query parameters from access logs because those parameters contain one-time authorization codes.

For schema changes, create a new revision with `flask --app wsgi:app db migrate -m "describe the change"`, review it, and apply it with `flask --app wsgi:app db upgrade`. Only run `flask db init` if no `migrations` directory exists.

## Validation

The included pytest checks cover credential encryption/decryption, Gmail metadata normalization, and OAuth state/cancellation handling. They use local SQLite and mocked Google boundaries; they do **not** prove access to a live Google account. Run them with:

```powershell
python -m pytest
```

The existing pytest suite covers mocked OAuth behavior, MIME parsing, HTML cleaning, attachment metadata, bounded body decoding, duplicate handling, email persistence, token encryption, and message normalization. Live Google and Gemini integrations require credentials and have not been verified from this workspace.

Before public use, review Google's Gmail restricted-scope verification requirements and configure HTTPS, a production session secret, and `SESSION_COOKIE_SECURE=1`.

## Project layout

```text
app/
  blueprints/
    auth/                 Google OAuth and disconnect routes
  dashboard/            Inbox, smart lists, AI assistant, and analytics screens
  services/
    gmail_service.py      Read-only Gmail API and message normalization
    email_processing.py   MIME decoding, HTML cleaning, normalization
    email_sync.py         Account-scoped email persistence and deduplication
    google_oauth.py       OAuth flow, token refresh, account persistence
    token_store.py        Fernet encryption at rest
public/static/css/app.css Responsive interface served locally and from Vercel's CDN
  templates/              Jinja2 templates
  extensions.py            SQLAlchemy, migration, and CSRF extensions
  models.py                Connected Google account model
config.py                  Environment-backed configuration
wsgi.py                     Flask entry point for CLI and Gunicorn
```

## Current capabilities and production deployment

- [x] Flask app factory, blueprints, SQLAlchemy model, and migration integration
- [x] Google OAuth authorization-code flow with state validation
- [x] Gmail read-only scopes and verified Google account identity
- [x] Encrypted credential persistence and refresh handling
- [x] Latest inbox metadata retrieval and responsive overview
- [x] Focused mocked test cases written for Phase 1 behavior
- [x] Gmail OAuth, encrypted token storage, read-only inbox sync
- [x] MIME extraction, sanitization, normalized account-scoped persistence
- [x] Recent inbox search, unread and attachment filters, analytics
- [x] Gemini on-demand briefing and inbox Q&A
- [x] Separate Overview, Smart inbox, Important, Follow-ups, Deadlines, AI assistant, and Analytics screens
- [x] Responsive white and green interface with working account navigation
- [x] Opt-in Gemini-selected Telegram digest with daily, weekday, and one-time date schedules, timezone support, and delivery history

Before public deployment, configure a production PostgreSQL database, HTTPS OAuth callback and `SESSION_COOKIE_SECURE=1`; use private random session/encryption keys and a secret manager for all provider credentials. Configure Google OAuth consent, allowed domains and Gmail API in Cloud Console. Gmail `gmail.readonly` is a restricted scope and public use may require Google's verification and security assessment. Set up database backups, error monitoring, rate limiting, retention/deletion policy, and privacy disclosures. The daily digest worker is a single-process scheduler; operate one instance or migrate scheduling to a managed queue before horizontally scaling. Live provider verification still requires real credentials and an always-on deployment.

