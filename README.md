# F1 Betting Platform

A **private Formula 1 prediction game** built with **Flask**: users place bets on race outcomes (podium + fastest lap), earn points for correct predictions, and compete on a leaderboard. Includes user authentication, race management, an admin dashboard, and **Web Push Notifications** for automatic race alerts. Mobile-first design with a bottom tab bar, installable as a PWA.

> **Vibe-coded:** This project was generated with **Mistral Vibe** (AI coding agent) as an experiment, and **reviewed, tested and approved by me**.

---

## Features

| Category | Description |
|----------|-------------|
| **User Authentication** | Login/registration with PBKDF2 password hashing, optional "Remember me" (30-day session), **invitation-only registration**, user & admin roles, self-service account deletion. |
| **Email & Invites** | Configurable SMTP mail server (admin page, env-var fallback) with a test-email card; admins generate 24-hour single-use invite links (`/invite/<token>`) that open registration — optionally emailed directly to the invitee. |
| **Race Management** | Full F1 season schedule with session timings, fetched live from the Jolpica API; race cancellation support; automatic weekly schedule/driver refresh (Mondays 00:00 server time) plus a 12h maintenance job (00:00/12:00). |
| **Betting System** | Bet on the next race's podium (top 3) + fastest lap. Bets close automatically 2 minutes before the race starts. Privacy-first: "My Bets" shows only your own bets; per-race details and full history are one click away. |
| **Scoring System** | Up to 8 points per race: +1 per correct driver, +1 per correct team (per position), +1 fastest lap, +1 perfect-podium bonus. Ties broken by who reached the score first. |
| **Leaderboard** | Ranked standings with podium highlighting (gold/silver/bronze) + latest race's bets. |
| **Admin Dashboard** | Stats overview, user management (promote/demote/delete, test notification), race cancel/reactivate, one-click API race resolution, data updates, point reset, links to app/event logs (open in a new tab) and a live "Active Events" list. |
| **Web Push Notifications** | VAPID-based alerts for qualifying, race start, 1-hour betting reminder, race-weekend overview (09:00 on FP1 day) and results availability; opt-in toggle in the profile; stale subscriptions auto-removed. Requires HTTPS (localhost works for dev). |
| **Live Countdowns** | Countdown timers for the next session and the betting deadline; session times shown in the visitor's browser timezone. |
| **Progressive Web App (PWA)** | Installable on mobile (iOS/Android) for an app-like experience. |
| **Modern UI** | Dark, mobile-first design system: bottom tab bar on mobile, SVG icon set, collapsible race/session lists, compact bet rows, toast-style flash messages. |

---

## Installation

### Prerequisites
- Docker + Docker Compose (production)
- Python 3.12+ and Git (local testing only)

### Production — Docker (recommended)

```bash
git clone https://github.com/Meith0717/f1-betting-website.git
cd f1-betting-website
docker compose up -d --build     # builds and starts on port 8080
```

- Data and runtime state are **bind mounts into the repo folder** (`./data` → `/app/src/app/data`, `./instance` → `/app/src/instance`), so the files are directly visible, editable and backable-up in your filesystem (no named volumes hidden in the Docker Desktop VM). They are gitignored and excluded from the image via `.dockerignore`, so no user data is ever committed or baked in.
- Backup = copy `./data/` and `./instance/`. To migrate an existing deployment from named volumes:
  ```bash
  docker compose down
  docker run --rm -v f1-data:/from -v "$(pwd)/data:/to" alpine sh -c 'cp -a /from/. /to/'
  docker run --rm -v f1-instance:/from -v "$(pwd)/instance:/to" alpine sh -c 'cp -a /from/. /to/'
  docker compose up -d --build
  docker volume rm f1-data f1-instance   # optional, once verified
  ```
- VAPID keys are read from `.env` at the repo root (copied into the image at build time; the `COPY .env*` wildcard keeps the build working when it's absent). Alternatively mount it at runtime via `env_file` in `docker-compose.yml`, or set `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` env vars.
- The container runs as a non-root user (`app`, uid 1000) and has a `HEALTHCHECK` hitting `/` every 30s.
- `APP_TIMEZONE` in `docker-compose.yml` sets the server timezone used for the maintenance-job schedule (00:00/12:00, Monday refresh) and the weekend-overview timing. Session times shown to users are rendered in each browser's own timezone.
- SMTP for invite/test emails can be set via `MAIL_HOST`, `MAIL_PORT`, `MAIL_USER`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_USE_TLS` env vars (the admin mail page stores settings in `mail_config.json`, which takes precedence).
- Set `PUBLIC_BASE_URL=https://your-public-host` so invite links in emails/admin UI use the public HTTPS URL instead of the container's internal one (the WSGI entry also applies `ProxyFix` for one proxy hop).
- Put the container behind a **reverse proxy with HTTPS** — required for push notifications. Then open `https://your-host/`.

### Local testing / debugging only — `src/build.sh`

Sets up a virtualenv, installs dev dependencies, generates VAPID keys, and starts the Flask dev server with debug ON:

```bash
cd src
chmod +x build.sh
./build.sh            # http://localhost:5000, debug ON
./build.sh --port X   # custom port
```

(`./build.sh --prod` just prints a reminder that production runs via Docker.)

---

## Project Structure

```
├── Dockerfile, docker-compose.yml, .dockerignore
├── .env                          # VAPID keys, SECRET_KEY, optional MAIL_* SMTP settings (gitignored)
├── src/
│   ├── wsgi.py                   # gunicorn entry point (production)
│   ├── run.py                    # dev server entry (debug mode)
│   ├── build.sh                  # local test/debug setup script
│   ├── requirements.txt          # + requirements-dev.txt (pytest)
│   ├── app/
│   │   ├── __init__.py           # app factory, blueprints, Jinja filters, static cache-busting
│   │   ├── core/                 # config (incl. APP_TIMEZONE), db.py (SQLite stores + JSON migration), logger (app.log + events.log), ScoringEngine
│   │   ├── services/             # bet_service, user_service, resolution_service, notification_service, view_models
│   │   ├── routes/               # main, auth, betting, admin, notifications, system (blueprints)
│   │   ├── race_data_manager.py  # races/drivers/cancellations + Jolpica API client
│   │   ├── push_manager.py       # Web Push subscriptions & sending
│   │   ├── event_manager.py      # background event scheduler: race notifications, resolve attempts, 12h maintenance job, weekly refresh
│   │   ├── timezone_utils.py, auth_decorators.py
│   │   ├── data/                 # dev-time JSON stores (gitignored; production uses ./data bind mount)
│   │   ├── static/               # css/ (design system), js/, icons/, sw.js, manifest.json
│   │   └── templates/            # base, welcome, overview, leaderboard, races, betting/*, admin/*, user/*, _icons.html, _page_header.html
│   └── tests/                    # pytest suite (isolated from real data via temp files)
├── data/                         # production JSON stores (bind-mounted into the container; gitignored)
└── instance/                     # production logs/ + .secret_key (bind-mounted; gitignored)
```

---

## Usage

### User Roles
- **Regular users**: see their rank/score on the home page, bet on the next race, manage notifications in the profile, delete their own account (password-confirmed, purges all their data).
- **Admins**: everything above plus the Admin Dashboard (from the profile page): user management, race cancel/reactivate, one-click API race resolution, data updates, point reset, logs (app/event, opened in a new tab) and the active-events list.

### Betting Rules
- Only the **next upcoming race** is open for betting; bets close automatically **2 minutes before** the race starts.
- Predict the **top 3** and the **fastest lap** driver.
- Scoring (max 8 pts/race): +1 correct driver per position, +1 correct team per position, +1 fastest lap, +1 perfect-podium bonus.
- Equal total scores: the player who reached the score first ranks higher.
- Race results are resolved **automatically** from the Jolpica API about 3 hours after the race (resolve-attempt event, retried by the 12h maintenance job); points and leaderboard update instantly. Admins can trigger an API resolve manually as a fallback.

---

## Data Storage

All data lives in a single **SQLite database** (`app.db`, WAL mode) in `src/app/data/` — one JSON document per named store in a `stores` table:

- `races` — season schedule + sessions (race IDs are preserved across API updates)
- `users` — accounts, scores, score history
- `bets` — all bets grouped by race
- `drivers` — drivers + teams
- `race_results` — cached API results per race
- `push_subscriptions` — push subscriptions per user
- `canceled` — canceled race IDs
- `mail_config` — SMTP settings (password stored locally, masked in the UI)
- `invites` — issued invite tokens (sha256 hashes) with used-flag

The database path defaults to `<data dir>/app.db` and can be overridden with the `DATABASE_PATH` (or `DATA_DIR`) env var. On startup (`wsgi.py`/`run.py`, or manually via `cd src && python migrate_to_db.py`) any legacy `data/*.json` files are imported once, store by store, skipping stores that already exist — the migration is idempotent.

`src/app/data/`, `data/` and `instance/` are gitignored — never commit real user data. In production the container bind-mounts `./data` and `./instance` from the repo root, so the database file is backed up together with the rest of `./data`.

---

## Development

### Running Tests
```bash
cd src
./build.sh                 # or: python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest tests/    # 52 tests; singleton stores are redirected to a temp SQLite DB, real data is never touched
```

### Code Style
- **PEP 8**, Flask blueprints per feature, service layer (`app/services/`) free of Flask imports
- Pure scoring engine in `app/core/scoring.py`; data shaping in `services/view_models.py`
- One logging pattern: module-level `get_logger(__name__)`, root logger configured once (`core/logger.py`), ANSI codes stripped from files; the event manager uses a dedicated `events` logger
- Unified logging level via `LOG_LEVEL` env var (default INFO); rotating logs at `instance/logs/app.log` and `instance/logs/events.log`

### External Data
Race schedule, drivers and results come from the free, open-source **Jolpica F1 API** (`api.jolpi.ca`, Ergast-compatible). Note: the API's `drivers.json` endpoint alone is incomplete (it omits some current drivers), so the driver list is built by merging it with the driver standings (which use the canonical driverIds from race results); cached results with legacy driverIds are normalized on read. The schedule and drivers refresh automatically once a week (Mondays 00:00 server time); admins can also trigger "Update Races" / "Update Drivers" manually, and resolve a race via API from the betting pages.

---

## API Endpoints

| Method | Endpoint | Description | Auth |
|--------|----------|-------------|------|
| GET | `/` | Home (login + welcome when logged out, dashboard when logged in) | optional |
| GET | `/races` | Race calendar (upcoming/past, collapsible sessions) | login |
| GET | `/leaderboard` | Standings + latest race bets | login |
| GET | `/betting` | My Bets (own bets only) | login |
| GET | `/betting/history` | All users' bets per race | login |
| GET | `/betting/race/<race_id>` | All bets for one race (back respects origin via `?back=`) | login |
| GET/POST | `/betting/place/<race_id>`, `/betting/edit/<race_id>`, `/betting/cancel/<race_id>` | Bet management | login |
| GET | `/profile`, `/profile/delete` | Profile, notifications toggle, account deletion | login |
| GET | `/admin/` | Admin hub (stats + sub-page menu) | admin |
| GET | `/admin/races` | Race data management, cancel/reactivate | admin |
| GET | `/admin/users` | User management & security | admin |
| GET | `/admin/system` | Logs (open in new tab) + active events | admin |
| GET | `/admin/mail` | SMTP settings + test email | admin |
| POST | `/admin/mail-settings`, `/admin/mail-test` | Save SMTP settings / send test email | admin |
| POST | `/admin/invites/new` | Create single-use invite link (optional email delivery) | admin |
| GET | `/admin/logs/<name>` | Raw log file (`app`/`events`) as text/plain, opens in a new tab | admin |
| GET | `/invite/<token>` | Invite link entry — forwards to registration | public |
| GET/POST | `/register` | Registration via `?invite=` token (invitation only; the very first user can register openly and becomes admin) | public |
| GET | `/help`, `/legal-notice` | Help & legal notice | public |
| GET | `/api/vapid-public-key` | VAPID public key | public |
| POST | `/api/save-subscription`, `/api/remove-subscription`, `/api/remove-all-subscriptions` | Push subscription management | login |
| GET | `/api/my-subscriptions` | List own subscriptions | login |
| POST | `/api/admin/send-test`, `/api/admin/send-all` | Push to one/all users | admin |
| GET | `/_debug` | Debug info | public |

---

## Push Notifications

1. VAPID keys are configured in `.env` (auto-generated by `build.sh` or `generate_vapid_keys.py`).
2. The user enables notifications via the toggle in **Profile** and approves the browser prompt.
3. The subscription is stored server-side per username; the service worker (`/sw.js`) displays alerts.
4. The in-process event manager fires notifications at the exact session times: qualifying start, race start, 1-hour betting reminder, race-weekend overview (09:00 on FP1 day) and results-available (after the automatic resolve attempt). A 12h maintenance job (00:00/12:00 server time) keeps the next 24h of events scheduled and handles bet closing/resolution; a weekly job refreshes schedule data.
5. Stale subscriptions (expired or key-mismatched, HTTP 400/404/410) are removed automatically.

**HTTPS is required** in production (localhost works for development). Supported: Chrome, Firefox, Safari (macOS 10.13+/iOS 11.3+), Edge.

---

## PWA Installation

- **Android (Chrome):** Menu → "Add to Home Screen"
- **iOS (Safari):** Share → "Add to Home Screen"

Icons: 72–512px PNGs + apple-touch-icon in `src/app/static/icons/`; manifest at `static/manifest.json`.

---

## Security
- Passwords hashed with **PBKDF2-SHA256** (100k iterations)
- Session auth with a **persistent `SECRET_KEY`** (env var or `instance/.secret_key`, 0600, gitignored)
- Admin routes protected by decorators; last admin cannot be deleted/demoted
- Self-service account deletion requires password confirmation and purges the user's bets + push subscriptions
- Registration is invitation only: signed, expiring (24-hour), single-use invite tokens (`itsdangerous`, tracked by hash in `invites.json`); the very first registered user is promoted to admin automatically
- CSRF-safe session cookies; JSON stores written atomically with backup/restore
- Production served by **gunicorn** inside Docker, behind an HTTPS reverse proxy

---

## Support
- In-app **Legal Notice** (`/legal-notice`) — terms, privacy (GDPR), scoring, AI/vibe-coding disclosure
- Logs: `instance/logs/app.log` and `instance/logs/events.log` (Admin → Logs opens each in a new tab)
- Issues: [GitHub repository](https://github.com/Meith0717/f1-betting-website)

---

*Built for Formula 1 fans — vibe-coded with Mistral Vibe, reviewed by a human.*
