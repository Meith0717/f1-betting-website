# AGENTS.md — F1 Betting Website (project handbook)

Read this first in any new session. It captures the architecture, rules and
decisions for this repo so work stays consistent. Repo: `f1-betting-website`,
Flask app, branch `main`, remote `git@github.com:Meith0717/f1-betting-website.git`.

## What this app is
Private F1 prediction game (podium top-3 + fastest lap, max 8 pts/race, leaderboard,
Web Push notifications, PWA, mobile-first dark UI). Invitation-only registration.
Vibe-coded with Mistral Vibe, human-reviewed (disclosed in the legal notice).

## Stack & how to run
- Python 3.12, Flask blueprints, no frontend framework (plain HTML/CSS/JS), Jinja templates.
- Dev: `cd src && ./build.sh` (venv `src/.venv`, dev server :5000). Tests: `cd src && .venv/bin/python -m pytest tests/ -q` — expect **52 passed**; conftest redirects all singleton stores to a temp SQLite DB, real data is never touched.
- Prod: Docker — `docker compose up -d --build`, gunicorn `--workers 1 wsgi:app` on :8080 behind an HTTPS reverse proxy (push needs HTTPS). **Single worker is mandatory** (in-process event manager must not duplicate).
- `src/wsgi.py` wraps the app in `ProxyFix` (1 hop). Set `PUBLIC_BASE_URL` for correct invite links.

## Code structure
```
src/app/
├── __init__.py            # create_app(); logging into <src>/instance/logs
├── auth_decorators.py     # login_required, admin_required
├── core/                  # config.py (ALL env access), db.py (SQLite: Database/SqliteStore),
│                          # logger.py (app.log + events.log), scoring.py (pure engine)
├── services/              # user, bet, resolution, notification, invite, mail (+mail_templates), view_models
├── routes/                # main, auth, betting, admin, notifications, system (blueprints)
├── race_data_manager.py   # races/drivers/canceled + Jolpica API client
├── push_manager.py        # Web Push
├── event_manager.py       # background scheduler
├── timezone_utils.py      # APP_TIMEZONE display tz; browser-local rendering via data-utc-iso + local-times.js
├── data/                  # app.db lives here (dev; gitignored, never commit)
├── instance/              # logs + .secret_key (gitignored)
├── static/                # css/mobile-styles.css (design system), js/, icons/, sw.js, manifest.json
└── templates/             # base.html, welcome, auth/, admin/, betting/, mail/, ...
```
Root: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `data/` + `instance/` (prod bind-mount targets).

## Persistence rules
- Everything goes through `SqliteStore` (`core/db.py`): one JSON document per named store in a single SQLite file (`app.db`, WAL mode, fresh connection per operation → safe across request threads, the event-manager threads, and multiple workers). Default path `src/app/data/app.db` (= `/app/src/app/data/app.db` in Docker, inside the `./data` bind mount — backup = copy `./data` as before). Override with `DATABASE_PATH` / `DATA_DIR` env vars (`core/config.py`). Services are singletons holding one `_store`; tests swap `_store` to a temp DB.
- Legacy JSON import is done (prod data already migrated); no migration code remains in the app.
- Store shapes: `users` holds only account+settings (`password, email, last_login, is_admin, anonymous`) — `anonymous` (default false) will hide the user on all-user pages (leaderboard, race details) plus `push_subscriptions: [{endpoint, p256dh, auth, created_at, updated_at}]` (Web Push lives on the user doc — no separate store) — scores are **derived from bets** (sum of `points_awarded` over resolved pools; tie-break = first `resolved_at` reaching the total). `bets` is flat: `race_bets["<race_id>:<session>"]` (key ALWAYS suffixed; `race_id` = weekend) → `{status, resolved_at?, results?, user_bets: {username: {drivers: [{driver, team, points}×3], fastest_lap: {driver, points}, perfect_podium, points_awarded, created_at}}} — `team` is snapshotted at bet time (mid-season team changes can't corrupt scoring); scoring compares it to the race-time constructor from the results API`. `results` (only on resolved pools) = `{top3: [{driver, team}×3], fastest_lap: {driver}}` — `team` here is the race-time constructor straight from the results API — the official outcome lives beside the user bets; there is no separate results cache. Points are 0 until the pool resolves; results push notifications fire once at the `resolved` transition (no flag stored). Planned: add `Sprint`/`Qualifying` pools as new `:<session>` keys.
- **Never commit data**: `src/app/data/`, `data/`, `instance/`, `.env`, `vapid_keys.json` are gitignored; `.dockerignore` excludes them from the image. History was purged of old data files (git-filter-repo) — keep it that way; do not re-add.
- `config.py` paths: `_PROJECT_ROOT` (3× `..`) = repo/image root → `.env` lives there; `_INSTANCE_DIR` (2× `..` + `instance`) = `src/instance` → `.secret_key` lives there. In Docker: `/app/.env` and `/app/src/instance/.secret_key` (the bind mount). Do not "fix" one by breaking the other (incident 2026-12-08).

## Docker / deploy
- compose bind-mounts `./data:/app/src/app/data` and `./instance:/app/src/instance` (visible files in the host repo — backup = copy those two dirs). Container runs as non-root `app` (uid 1000); `.env` is baked with `--chown=app:app --chmod=644` (wildcard tolerates absence; runtime `env_file:` is the alternative). HEALTHCHECK on `/`.
- Deploy on server: `git pull --ff-only`, `chown -R 1000:1000 data instance`, `docker compose down && docker compose up -d --build`, verify `curl localhost:8080` = 200 and health status, then `docker volume rm` any old named volumes.
- Env vars: `SECRET_KEY`, `VAPID_*`, `APP_TIMEZONE`, `LOG_LEVEL`, `MAIL_*` (host/port/user/password/from/use_tls), `PUBLIC_BASE_URL`.

## Season lifecycle & deployment plan (decided 2026-12)
- The F1 season has finished. The data in the currently deployed app will **NOT** be migrated.
- Production stays online pinned at commit `5079a527f5b9ad4f4d7c6278b0966b504d2da149` (JSON-store version) until the next release.
- The SQLite-based version is online with the prod data already migrated (legacy JSON import removed from the codebase).
- **Season switch is ONE action** — `bet_service.switch_season()`: it first pulls `current.json` and only archives when ALL conditions hold: no race upcoming in the old schedule AND the pulled year differs and is not archived. Only then are the old bets archived (immutable, under the old year with old-schedule headers) and the live `bets` doc deleted. Returns `opened` / `no-new-data` / `blocked` — without new data nothing is archived. The same action runs on the weekly refresh (safe to automate — the archive preserves everything for review) and via the single "Archive season & pull new data" button on /admin/ (disabled while a race is upcoming). Two UI states only: `active` iff the current schedule year is not in the archive, else `closed` (`season_view_state()`). Accounts/invites/subscriptions persist forever; each season starts at 0 points; back up `./data/app.db` before a switch if you want the raw old data.
- **Never commit data**: `src/app/data/`, `data/`, `instance/`, `.env`, `vapid_keys.json` are gitignored; `.dockerignore` excludes them from the image. History was purged of old data files (git-filter-repo) — keep it that way; do not re-add.
- `config.py` paths: `_PROJECT_ROOT` (3× `..`) = repo/image root → `.env` lives there; `_INSTANCE_DIR` (2× `..` + `instance`) = `src/instance` → `.secret_key` lives there. In Docker: `/app/.env` and `/app/src/instance/.secret_key` (the bind mount). Do not "fix" one by breaking the other (incident 2026-12-08).

## Docker / deploy
- compose bind-mounts `./data:/app/src/app/data` and `./instance:/app/src/instance` (visible files in the host repo — backup = copy those two dirs). Container runs as non-root `app` (uid 1000); `.env` is baked with `--chown=app:app --chmod=644` (wildcard tolerates absence; runtime `env_file:` is the alternative). HEALTHCHECK on `/`.
- Deploy on server: `git pull --ff-only`, `chown -R 1000:1000 data instance`, `docker compose down && docker compose up -d --build`, verify `curl localhost:8080` = 200 and health status, then `docker volume rm` any old named volumes.
- Env vars: `SECRET_KEY`, `VAPID_*`, `APP_TIMEZONE`, `LOG_LEVEL`, `MAIL_*` (host/port/user/password/from/use_tls), `PUBLIC_BASE_URL`.

## Season lifecycle & deployment plan (decided 2026-12)
- The F1 season has finished. The data in the currently deployed app will **NOT** be migrated.
- Production stays online pinned at commit `5079a527f5b9ad4f4d7c6278b0966b504d2da149` (JSON-store version) until the next release.
- The SQLite-based version is online with the prod data already migrated (legacy JSON import removed from the codebase).
- **Season switch is MANUAL** (admin reviews scores first): two states only — `active` iff the current schedule year is not in the archive, else `closed` (`season_view_state()` in `view_models.py`). On /admin/races the admin uses **Close Season** (enabled only when no race is upcoming and the season isn't archived yet: archives all bets via `bet_service.reset_for_new_season()` — immutable per season in the `archive` store — and deletes the live `bets` doc; the calendar is NOT cleared, the weekly refresh re-pulls it) and **Open Season** (pulls the calendar and reports whether a new, unarchived season was found; without new data it stays closed). The weekly refresh never archives/resets automatically. Accounts/invites/subscriptions persist forever; each season starts at 0 points; back up `./data/app.db` before closing a season if you want the raw old data.

## Auth & invites
- Registration is **invitation-only** (registration password feature was removed). `GET /invite/<token>` → `/register?invite=...`; token = itsdangerous signed (`INVITE_SALT`), **24h expiry** (`INVITE_MAX_AGE`), single-use via sha256 hash in the unified `links` SQLite store (grouped by `purpose`); consumed on successful registration. First user on a fresh install may register openly and is auto-promoted admin (`ensure_first_admin`).
- Admin creates invites at `/admin/users` (`POST /admin/invites/new`, optional email → sent via mail service from `no-reply@…`).
- Mail: `services/mail_service.py` (SMTP, STARTTLS/SSL), settings in the `mail_config` SQLite store + `MAIL_*` env fallback, templates in `templates/mail/` via `mail_templates.py`.

## Time & events (important, was buggy before)
- All stored times are UTC ISO. **Display times are rendered in the browser's timezone** (`data-utc-iso` attrs + `local-times.js`); server-side scheduling/display uses `APP_TIMEZONE`. Never mix.
- `event_manager.py`: 12h maintenance job (00:00/12:00 server time) schedules the next 24h of events (qualifying/race start, 1h-before-race bet reminder, weekend overview 09:00 on FP1 day, resolve attempt race+3h, results notification once per race with 24h recency guard) + weekly Monday refresh. Only the maintenance job schedules events — no duplicates. When `is_season_over()` is true the maintenance job idles (no race notifications/resolve attempts); the weekly refresh keeps running and logs 'New season detected' when the calendar gains upcoming races, at which point scheduling resumes automatically. Events log: `instance/logs/events.log`.
- Season state is **derived, never stored**: `race_data_manager.is_season_over()` = schedule exists but no upcoming non-canceled race (empty schedule on a fresh install is NOT season over); `get_season_year()` reads the year from race ids. The overview page shows a 'Season Complete' card (champion = leaderboard[0]) when true.
- Jolpica API quirk: the `drivers.json` endpoint omits some drivers — always merged with driver standings (`_merge_driver_lists`). See "Jolpica F1 API" below for the full reference.

## Jolpica F1 API (api.jolpi.ca)
Open-source successor of the Ergast F1 API (volunteer-run). Ergast-compatible JSON API at **`https://api.jolpi.ca/ergast/f1/`**; docs: `github.com/jolpica/jolpica-f1` (`docs/README.md`). A new native (non-Ergast) API is planned and unauthenticated limits will decrease over time — keep all API calls isolated in `race_data_manager.py` / `resolution_service.py` so they can be swapped.

**Response envelope**: every response is `{ "MRData": { series: "f1", url, limit, offset, total, <table>: ... } }`. Pagination: `limit` (default 30, **max 100**) + `offset`. Always pass `?limit=100` for full lists. Endpoints must end with `/` or `.json`.

**Headers & limits**: a custom `User-Agent` (`AppName/x.y.z`) is required by their ToS (they block misbehaving versions, not whole apps). Unauthenticated limits: **4 req/s burst, 500 req/hour sustained** → HTTP 429 when exceeded; API tokens with higher limits are coming. Cache responses where useful (resolved races keep only top-3 + fastest lap in the bet pool) and prefer filtered queries (e.g. `/2024/drivers/hamilton/results.json`) over many small calls.

**Route patterns**: `/{season}/` (year or `current`; must be the first segment after `/ergast/f1/`), `/{season}/{round}/` (round `1..n`, `last`, `next`), plus filters `/drivers/{driverId}/`, `/circuits/{circuitId}/`, `/constructors/{constructorId}/`, `/grid/{n}/`, `/status/{id}/`.

**Endpoints** (app usage marked with ●):

| Endpoint | Route | Returns |
|---|---|---|
| Races ● | `/ergast/f1/{season}.json` (e.g. `current.json`) | Season schedule: `RaceTable.Races[]` |
| Results ● | `/ergast/f1/{season}/{round}/results.json` | `Races[0].Results[]` for that race |
| Drivers ● | `/ergast/f1/{season}/drivers.json` | `DriverTable.Drivers[]` — **omits some current drivers**, merge with standings |
| Driver standings ● | `/ergast/f1/{season}/driverStandings.json` | `StandingsLists[0].DriverStandings[]` (position, points, wins, Driver, Constructors[0]) |
| Seasons | `/ergast/f1/seasons.json` | All seasons 1950→now |
| Qualifying | `/ergast/f1/{season}/{round}/qualifying.json` | Qualifying results |
| Sprint | `/ergast/f1/{season}/{round}/sprint.json` | Sprint race results |
| Laps | `/ergast/f1/{season}/{round}/laps.json` | Lap-by-lap timing |
| Pit stops | `/ergast/f1/{season}/{round}/pitstops.json` | Pit stops |
| Circuits | `/ergast/f1/circuits.json` | Circuit list/info |
| Constructors | `/ergast/f1/constructors.json` | Team list/info |
| Constructor standings | `/ergast/f1/{season}/constructorStandings.json` | Team championship standings |
| Status | `/ergast/f1/status.json` | Finishing-status codes |

**Key object shapes**:
- Race: `season, round, raceName, Circuit{circuitId, circuitName, Location{locality, country, lat, long}}, date, time` (UTC) + optional sessions `FirstPractice / SecondPractice / ThirdPractice / Qualifying / Sprint / SprintQualifying` (2024+; `SprintShootout` in 2023), each `{date, time}`. Mapped to our session labels in `race_data_manager._SESSION_MAP`.
- Result entry: `position, positionText, points, number, status, grid, laps, Time{time, millis}, Driver{driverId, code, givenName, familyName, permanentNumber}, Constructor{constructorId}, FastestLap{rank, lap, Time}`. Fastest lap of the race = entry with `FastestLap.rank == "1"`.
- All times from the API are UTC.

**Differences vs legacy Ergast (affects parsing)**: JSON only (no XML); duplicate filters → last one wins (no 400); standings endpoints require an explicit year (`current` allowed); `positionText` uses `R` not `N`; `Time.time` always has 3 decimals; from 2025 only a fixed set of statuses is used and **all retirements/accidents are `"Retired"`**; results are ordered by finishing count, not statusId — always sort by numeric `position` (`classified_results()` does).

**App usage today**: `current.json` (weekly Monday refresh + manual admin "Update Races"), `current/drivers.json` + `current/driverStandings.json` (merged in `_merge_driver_lists`, weekly + manual), `{year}/{round}/results.json` (resolve attempt race+3h via event manager, retried by the 12h maintenance job, manual admin trigger; on resolve only top-3 + fastest lap are stored in the bet pool — never persist failed/empty responses). Legacy driverId aliases normalized in `resolution_service.DRIVER_ID_ALIASES` (`lindblad` → `arvid_lindblad`).

## Scoring
- `core/scoring.py` pure engine: +1 correct driver/position, +1 correct team/position, +1 fastest lap, +1 perfect-podium bonus (max 8). Ties: who reached the score first. NC/DNF skipped via `classified_results()`. Bets close 2 min before race start.

## UI rules
- Mobile-first, bottom tab bar, dark theme. `mobile-styles.css` is the design system (tokens in `:root`). Background: dot grid + red glow on body, solid black on `html` (iOS overscroll). Cards = translucent + backdrop blur.
- `viewport-fit=cover`; top bar covers Dynamic Island via `--safe-top`, tab bar via `--safe-bottom`.
- App version is shown in `templates/legal_notice.html` footer ("Version X.Y") — bump it on user-facing releases and tag `vX.Y`.

## Git rules
- **Conventional commits**: `feat:`, `fix:`, `docs:`, `style:`, `chore:`, optional scope `fix(docker):`. Every commit ends with the trailer:
  ```
  Generated by Mistral Vibe.
  Co-Authored-By: Mistral Vibe <vibe@mistral.ai>
  ```
- Push `main` normally; force-push only with explicit user approval (state the branch). Tags: `git tag vX.Y && git push origin vX.Y`.
- Never commit secrets or data files; repo is public.

## Known accepted trade-offs
- Invite token: tiny race between validate/consume (two simultaneous registrations) — accepted.
- Single gunicorn worker is still required, but now because of the in-process event manager (it must not duplicate), not because of storage — SQLite/WAL would allow multi-worker.
- The `links` store prunes entries older than their purpose’s token lifetime on create.
