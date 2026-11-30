# Warehouse Management API (Django REST Framework)

Backend for the 5×5 warehouse take-home. The UI repository holds the main docs
(README, DESIGN.md, AI_USAGE.md): **https://github.com/mr-batwings-dev/warehouse-ui**.

## Requirements

- **Python 3.12** (tested on 3.12.x; Django 5.2 also supports 3.10–3.13)
- SQLite for local use (bundled with Python). Hosted deployment uses PostgreSQL via `DATABASE_URL`.

## Setup

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export SQLITE_PATH=./db.sqlite3            # optional; this is the default location
export EVAL_ADMIN_PASSWORD=...  EVAL_AUDITOR_PASSWORD=...  EVAL_TECHNICIAN_PASSWORD=...   # your own disposable values
python manage.py migrate --noinput
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000 --noreload
```

Health check (no auth): `GET /health/` → `{"status": "ok"}`.

Run the API tests: `python manage.py test` (12 tests: role matrix, validation, unload conflict, DB-level double-booking guard and the 409 race path, history consistency, pallet lookup, shuttle last transfer, user lifecycle).

### `seed_demo`

Idempotent; safe to run repeatedly. It never deletes data.

- Creates or updates `demo_admin`, `demo_auditor`, `demo_technician` (usernames overridable with
  `EVAL_*_USERNAME`), setting role, `is_active=True`, and the password from `EVAL_*_PASSWORD`.
  If a password variable is missing and the user does not exist yet, that user is skipped with a warning.
- Creates the shuttle `SHUTTLE-01` if missing.
- Only when the pallet table is **empty**: generates deterministic sample history (fixed RNG seed)
  covering the last 7 days, ending in the current stock. Re-running does not duplicate it.

There is no destructive reset command. To start over locally, point `SQLITE_PATH` at a new file.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `SQLITE_PATH` | `./db.sqlite3` | SQLite file (local/evaluation) |
| `DATABASE_URL` | – | If set, use this Postgres DB instead of SQLite (hosted) |
| `DJANGO_DEBUG` | `1` | `0` in production; then `DJANGO_SECRET_KEY` is required |
| `DJANGO_SECRET_KEY` | dev key when DEBUG | Secret key |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Comma-separated |
| `CORS_ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | UI origins (with DEBUG on, any localhost port is also allowed) |
| `LOGIN_THROTTLE_RATE` | `60/min` | Per-IP login attempt limit |
| `EVAL_{ADMIN,AUDITOR,TECHNICIAN}_{USERNAME,PASSWORD}` | – | Demo accounts for `seed_demo` |

See `.env.example`. `evaluation.json` lists the evaluator setup command (`seed_demo`) and `ready_path`.

## Local vs hosted

| | Local / evaluation | Hosted |
| --- | --- | --- |
| Database | SQLite at `SQLITE_PATH` | PostgreSQL (`DATABASE_URL`, SSL required) |
| Server | `runserver` | Vercel Python serverless function (Vercel's Django preset runs `config.wsgi`) |
| DEBUG | on (any localhost origin may call the API) | off; HTTPS redirect, explicit CORS origins |

Both databases enforce the same constraints (partial unique indexes, check constraints).

Hosted on Vercel (https://warehouse-api-weld.vercel.app) with Neon Postgres from the Vercel Marketplace.
Vercel forwards each deployment's own hostname, so `VERCEL_URL` is added to `ALLOWED_HOSTS` automatically.
Migrations/seed are run manually against Neon's unpooled URL:
`DATABASE_URL=<unpooled url> python manage.py migrate --noinput && python manage.py seed_demo`.

## API overview

All endpoints except `/health/` and login require `Authorization: Token <token>`.

| Method & path | Roles | Purpose |
| --- | --- | --- |
| `POST /api/auth/login/` | anyone | `{username, password}` → `{token, user}` |
| `POST /api/auth/logout/` | any | Revoke this session's token |
| `GET /api/auth/me/` | any | Current user |
| `GET /api/warehouse/` | any | 25 locations with pallet details + summary |
| `GET /api/shuttle/` | any | Shuttle identifier, status, battery, last transfer (derived from pallet history) |
| `POST /api/pallets/` | technician, admin | Load: `{pallet_number, barcode, product, quantity, location}` |
| `POST /api/pallets/<id>/unload/` | technician, admin | Unload pallet back to A1 (leaves stock) |
| `GET /api/dashboard/` | auditor, admin | Counts, 7-day history, stock list, recent movements |
| `GET /api/pallets/search/?q=` | auditor, admin | Up to 50 pallets (in stock or already unloaded) matching number, barcode or product |
| `GET/POST /api/users/` | admin | List / create users |
| `PATCH /api/users/<id>/` | admin | Change `role` or `is_active` (remove/restore access) |
| `POST /api/users/<id>/password/` | admin | Set a new password (signs the user out elsewhere) |

Errors: `400` field errors `{field: [msg]}`, `401` not signed in, `403` role not allowed,
`404` unknown id, `409` state conflict (e.g. already unloaded, or lost a race).
