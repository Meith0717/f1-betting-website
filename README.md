# F1 Betting Platform

A **private Formula 1 prediction game** built with **Flask**: users place bets on race outcomes (podium + fastest lap), earn points for correct predictions, and compete on a leaderboard. Includes user authentication, race management, an admin dashboard, and **Web Push Notifications** for automatic race alerts. Mobile-first design with a bottom tab bar, installable as a PWA.

> **Vibe-coded:** This project was generated with **Mistral Vibe** (AI coding agent) as an experiment, and **reviewed, tested and approved by me**.

---

## Features

| Category | Description |
|----------|-------------|
| **User Authentication** | Login/registration with PBKDF2 password hashing, optional "Remember me" (30-day session), **invitation-only registration**, user & admin roles, self-service username/email/password change, self-service account deletion (anonymized — bets stay as "Deleted User"). Every account gets a stable UUID used everywhere instead of the username. |
| **Email & Invites** | Configurable SMTP mail server (admin page, settings stored in the `settings` store, env-var fallback) with a test-email card; admins generate 24-hour single-use invite links (`/invite/<token>`) and admin-sent password-reset links, both tracked by hash in the unified `links` store — optionally emailed directly. |
| **Race Management** | The app is **pinned to one season** (stored in the `settings` store); all API calls use that season, never `current`. One admin action ("Archive season & pull new data") archives the season and moves to the next. Race cancellation support; weekly refresh (Maintenance Job, Mondays) + 12h Race Push Job. |
| **Betting System** | Bet on the next race's podium (top 3) + fastest lap. Bets close automatically 2 minutes before the race starts. Privacy-first: "My Bets" shows only your own bets; per-race details and full history are one click away. |
| **Scoring System** | Up to 8 points per race: +1 per correct driver, +1 per correct team (per position), +1 fastest lap, +1 perfect-podium bonus. Ties broken by who reached the score first. Scores are **derived from resolved bets**, never stored on the user. |
| **Leaderboard & Archive** | Ranked standings with podium highlighting + season dropdown: "Current" plus every archived season (final standings + per-round charts). Deleted users show as "Deleted User". Purging season data creates the archive. |
| **Admin Dashboard** | Stats overview, user management (promote/demote/delete, send reset link, test notification, invite links with purge), race cancel/reactivate, one-click API race resolution, data updates, season switch, mail settings, links to app/event logs (open in a new tab) and a live "Active Events" list. |
| **Web Push Notifications** | VAPID-based alerts for qualifying, race start, 1-hour betting reminder, race-weekend overview (09:00 on FP1 day) and results availability; opt-in per device ("Add this device") with a device list in the profile; stale subscriptions auto-removed. Requires HTTPS (localhost works for dev). |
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
- `APP_TIMEZONE` in `docker-compose.yml` sets the server timezone used for the Race Push Job schedule (00:00/12:00) and the Maintenance Job (Monday refresh), plus the weekend-overview timing. Session times shown to users are rendered in each browser's own timezone.
- SMTP for invite/test emails can be set via `MAIL_HOST`, `MAIL_PORT`, `MAIL_USER`, `MAIL_PASSWORD`, `MAIL_FROM`, `MAIL_USE_TLS` env vars (the admin mail page stores settings in the `settings` store, which takes precedence).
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
│   │   ├── core/                 # config (incl. APP_TIMEZONE), db.py (SQLite stores), logger (app.log + events.log), ScoringEngine
│   │   ├── services/             # bet, user, resolution, notification, invite, password_reset, mail, archive, settings, view_models
│   │   ├── routes/               # main, auth, betting, admin, notifications, system (blueprints)
│   │   ├── race_data_manager.py  # races/drivers/cancellations + Jolpica API client (pinned season)
│   │   ├── push_manager.py       # Web Push subscriptions & sending
│   │   ├── event_manager.py      # background scheduler: Race Push Job (12h) + Maintenance Job (weekly Monday refresh)
│   │   ├── timezone_utils.py, auth_decorators.py
│   │   ├── data/                 # dev-time app.db (gitignored; production uses ./data bind mount)
│   │   ├── static/               # css/ (design system), js/, icons/, sw.js, manifest.json
│   │   └── templates/            # base, welcome, overview, leaderboard, races, betting/*, admin/*, user/*, _icons.html, _page_header.html
│   └── tests/                    # pytest suite (isolated from real data via temp files)
├── data/                         # production JSON stores (bind-mounted into the container; gitignored)
└── instance/                     # production logs/ + .secret_key (bind-mounted; gitignored)
```

---

## Usage

### User Roles
- **Regular users**: see their rank/score on the home page, bet on the next race, manage notifications/devices in the profile, change username/email/password, delete their own account (password-confirmed; data is anonymized, shown as "Deleted User").
- **Admins**: everything above plus the Admin Dashboard: user management, invites/reset links, race cancel/reactivate, one-click API race resolution, data updates, the season switch (archive + pull new data), mail settings, logs (app/event, opened in a new tab) and the active-events list.

### Betting Rules
- Only the **next upcoming race** is open for betting; bets close automatically **2 minutes before** the race starts.
- Predict the **top 3** and the **fastest lap** driver.
- Scoring (max 8 pts/race): +1 correct driver per position, +1 correct team per position, +1 fastest lap, +1 perfect-podium bonus.
- Equal total scores: the player who reached the score first ranks higher.
- Race results are resolved **automatically** from the Jolpica API about 3 hours after the race (resolve-attempt event, retried by the Race Push Job); points and leaderboard update instantly. Admins can trigger an API resolve manually as a fallback.
- **Seasons**: each season starts at 0 points. The admin closes a season with one action ("Archive season & pull new data" on /admin/races): the old bets are archived per weekend (UUID + points), the live bets are cleared, and the pin moves to the next season.

---

## Data Storage

All data lives in a single **SQLite database** (`app.db`, WAL mode) in `src/app/data/` — one JSON document per named store in a `stores` table:

- `races` — pinned season's schedule + sessions
- `drivers` — drivers + teams
- `canceled` — canceled race IDs
- `users` — accounts + settings only (hashed password, optional email, last login, admin/anonymous flags, stable UUID) **plus push subscriptions** (endpoint, keys, device name); scores are derived from bets, never stored
- `bets` — flat pools keyed `<race_id>:<session>`; resolved pools carry the official results and per-user points
- `archive` — archived seasons: weekend data + per-user total points keyed by UUID (immutable)
- `settings` — season pin + mail config (SMTP password stored locally, masked in the UI)
- `links` — unified store for invite and password-reset tokens (sha256 hashes, 24h expiry, single-use)

The database path defaults to `<data dir>/app.db` and can be overridden with the `DATABASE_PATH` (or `DATA_DIR`) env var.

`src/app/data/`, `data/` and `instance/` are gitignored — never commit real user data. In production the container bind-mounts `./data` and `./instance` from the repo root, so the database file is backed up together with the rest of `./data`.

---

## Development

### Running Tests
```bash
cd src
./build.sh                 # or: python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest tests/    # 117 passed, 1 skipped; singleton stores are redirected to a temp SQLite DB, real data is never touched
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
| GET | `/leaderboard` | Standings + season dropdown (current + archives) with charts | login |
| GET | `/history`, `/betting/history` | Redirect to `/leaderboard` (archive merged there) | login |
| GET | `/betting` | My Bets (own bets only) | login |
| GET/POST | `/betting/place/<race_id>`, `/betting/edit/<race_id>`, `/betting/cancel/<race_id>` | Bet management | login |
| GET | `/profile`, `/profile/delete` | Profile, device list & notifications, account deletion | login |
| GET/POST | `/change_username`, `/change_password`, `/profile/email` | Self-service account changes (password-confirmed) | login |
| GET | `/admin/` | Admin hub (stats + sub-page menu) | admin |
| GET | `/admin/races` | Season control (archive & switch), race data management, cancel/reactivate | admin |
| POST | `/admin/season/switch` | Archive current season + pull next season's data (blocked while a race is upcoming) | admin |
| POST | `/admin/update-races`, `/admin/update-drivers` | Manual data refresh | admin |
| POST | `/admin/cancel-race`, `/admin/uncancel-race/<race_id>` | Cancel/reactivate a race | admin |
| GET | `/admin/users` | User management, invites & reset links | admin |
| POST | `/admin/invites/new`, `/admin/links/purge` | Create invite link / purge all links | admin |
| POST | `/admin/users/<username>/promote`, `/demote`, `/delete`, `/send-reset-link`, `/send-test-notification` | Per-user admin actions | admin |
| GET | `/admin/system` | Logs (open in new tab) + active events | admin |
| GET | `/admin/mail` | SMTP settings + test email | admin |
| POST | `/admin/mail-settings`, `/admin/mail-test` | Save SMTP settings / send test email | admin |
| GET | `/admin/logs/<name>` | Raw log file (`app`/`events`) as text/plain, opens in a new tab | admin |
| GET | `/invite/<token>` | Invite link entry — forwards to registration | public |
| GET/POST | `/register` | Registration via `?invite=` token (invitation only; the very first user can register openly and becomes admin) | public |
| GET | `/help`, `/legal-notice` | Help & legal notice (linked in the burger menu) | public |
| GET | `/api/vapid-public-key` | VAPID public key | public |
| POST | `/api/save-subscription`, `/api/remove-subscription`, `/api/remove-all-subscriptions` | Push subscription management (with device name) | login |
| GET | `/api/my-subscriptions` | List own subscriptions | login |
| GET | `/api/admin/subscriptions/count` | Subscription stats | admin |
| POST | `/api/admin/send-test`, `/api/admin/send-all` | Push to one/all users | admin |
| GET | `/_debug` | Debug info | admin |

---

## Push Notifications

1. VAPID keys are configured in `.env` (auto-generated by `build.sh` or `generate_vapid_keys.py`).
2. The user adds the current device via **"Add this device"** in **Profile** and approves the browser prompt; devices are listed with their name and can be removed individually.
3. The subscription is stored server-side on the user document (keyed by UUID); the service worker (`/sw.js`) displays alerts.
4. The in-process event manager fires notifications at the exact session times: qualifying start, race start, 1-hour betting reminder, race-weekend overview (09:00 on FP1 day) and results-available (after the automatic resolve attempt). The **Race Push Job** (every 12h, 00:00/12:00 server time) keeps the next 24h of events scheduled and handles bet closing/resolution; the **Maintenance Job** (weekly, Mondays) refreshes schedule/driver data for the pinned season and alerts admins when a new season's calendar first arrives.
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
- Self-service account deletion requires password confirmation; the profile, email and push subscriptions are erased and bets are anonymized ("Deleted User" via stable UUID)
- Registration is invitation only: signed, expiring (24-hour), single-use tokens (`itsdangerous`, sha256-tracked in the `links` store); the very first registered user is promoted to admin automatically
- CSRF tokens on all state-changing requests; SQLite/WAL storage with a fresh connection per operation (safe across threads and the event manager)
- Production served by **gunicorn** inside Docker, behind an HTTPS reverse proxy

---

## Support
- In-app **Legal Notice** (`/legal-notice`) — terms, privacy (GDPR), scoring, AI/vibe-coding disclosure
- Logs: `instance/logs/app.log` and `instance/logs/events.log` (Admin → Logs opens each in a new tab)
- Issues: [GitHub repository](https://github.com/Meith0717/f1-betting-website)

---

*Built for Formula 1 fans — vibe-coded with Mistral Vibe, reviewed by a human.*
