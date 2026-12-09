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
- Dev: `cd src && ./build.sh` (venv `src/.venv`, dev server :5000). Tests: `cd src && .venv/bin/python -m pytest tests/ -q` — expect **41 passed**; conftest redirects all singleton stores to temp files, real data is never touched.
- Prod: Docker — `docker compose up -d --build`, gunicorn `--workers 1 wsgi:app` on :8080 behind an HTTPS reverse proxy (push needs HTTPS). **Single worker is mandatory** (in-process event manager must not duplicate).
- `src/wsgi.py` wraps the app in `ProxyFix` (1 hop). Set `PUBLIC_BASE_URL` for correct invite links.

## Code structure
```
src/app/
├── __init__.py            # create_app(); logging into <src>/instance/logs
├── auth_decorators.py     # login_required, admin_required
├── core/                  # config.py (ALL env access), json_store.py (persistence),
│                          # logger.py (app.log + events.log), scoring.py (pure engine)
├── services/              # user, bet, resolution, notification, invite, mail (+mail_templates), view_models
├── routes/                # main, auth, betting, admin, notifications, system (blueprints)
├── race_data_manager.py   # races/drivers/canceled + Jolpica API client
├── push_manager.py        # Web Push
├── event_manager.py       # background scheduler
├── timezone_utils.py      # APP_TIMEZONE display tz; browser-local rendering via data-utc-iso + local-times.js
├── data/                  # JSON stores (dev; gitignored, never commit)
├── instance/              # logs + .secret_key (gitignored)
├── static/                # css/mobile-styles.css (design system), js/, icons/, sw.js, manifest.json
└── templates/             # base.html, welcome, auth/, admin/, betting/, mail/, ...
```
Root: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `data/` + `instance/` (prod bind-mount targets).

## Persistence rules
- Everything goes through `JsonStore` (`core/json_store.py`): atomic write + `.bak`, corrupt-file restore, mode 0600. Services are singletons holding one `_store`; tests swap `_store` to temp files.
- **Never commit data**: `src/app/data/`, `data/`, `instance/`, `.env`, `vapid_keys.json` are gitignored; `.dockerignore` excludes them from the image. History was purged of old data files (git-filter-repo) — keep it that way; do not re-add.
- `config.py` paths: `_PROJECT_ROOT` (3× `..`) = repo/image root → `.env` lives there; `_INSTANCE_DIR` (2× `..` + `instance`) = `src/instance` → `.secret_key` lives there. In Docker: `/app/.env` and `/app/src/instance/.secret_key` (the bind mount). Do not "fix" one by breaking the other (incident 2026-12-08).

## Docker / deploy
- compose bind-mounts `./data:/app/src/app/data` and `./instance:/app/src/instance` (visible files in the host repo — backup = copy those two dirs). Container runs as non-root `app` (uid 1000); `.env` is baked with `--chown=app:app --chmod=644` (wildcard tolerates absence; runtime `env_file:` is the alternative). HEALTHCHECK on `/`.
- Deploy on server: `git pull --ff-only`, `chown -R 1000:1000 data instance`, `docker compose down && docker compose up -d --build`, verify `curl localhost:8080` = 200 and health status, then `docker volume rm` any old named volumes.
- Env vars: `SECRET_KEY`, `VAPID_*`, `APP_TIMEZONE`, `LOG_LEVEL`, `MAIL_*` (host/port/user/password/from/use_tls), `PUBLIC_BASE_URL`.

## Auth & invites
- Registration is **invitation-only** (registration password feature was removed). `GET /invite/<token>` → `/register?invite=...`; token = itsdangerous signed (`INVITE_SALT`), **24h expiry** (`INVITE_MAX_AGE`), single-use via sha256 hash in `invites.json`; consumed on successful registration. First user on a fresh install may register openly and is auto-promoted admin (`ensure_first_admin`).
- Admin creates invites at `/admin/users` (`POST /admin/invites/new`, optional email → sent via mail service from `no-reply@…`).
- Mail: `services/mail_service.py` (SMTP, STARTTLS/SSL), settings in `data/mail_config.json` + `MAIL_*` env fallback, templates in `templates/mail/` via `mail_templates.py`.

## Time & events (important, was buggy before)
- All stored times are UTC ISO. **Display times are rendered in the browser's timezone** (`data-utc-iso` attrs + `local-times.js`); server-side scheduling/display uses `APP_TIMEZONE`. Never mix.
- `event_manager.py`: 12h maintenance job (00:00/12:00 server time) schedules the next 24h of events (qualifying/race start, 1h-before-race bet reminder, weekend overview 09:00 on FP1 day, resolve attempt race+3h, results notification once per race with 24h recency guard) + weekly Monday refresh. Only the maintenance job schedules events — no duplicates. Events log: `instance/logs/events.log`.
- Jolpica API quirk: `drivers.json` endpoint omits some drivers — always merged with driver standings (`_merge_driver_lists`). Legacy driverId aliases normalized in `resolution_service.DRIVER_ID_ALIASES` (`lindblad` → `arvid_lindblad`).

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
- Single gunicorn worker: JSON stores are safe, but multi-worker would not be (see SQLite migration discussion).
- `invites.json` prunes entries older than the token lifetime on create.
