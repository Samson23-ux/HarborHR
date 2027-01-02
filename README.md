# HarborHR Payroll

![Python](https://img.shields.io/badge/python-3.14-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white)
![Celery](https://img.shields.io/badge/Celery-5.6-37814A?logo=celery&logoColor=white)
![RabbitMQ](https://img.shields.io/badge/RabbitMQ-4.0-FF6600?logo=rabbitmq&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-8-DC382D?logo=redis&logoColor=white)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

A multi-tenant payroll engine for Nigerian small and medium businesses. It calculates each employee's monthly pay, takes the run through review and approval, and produces payslips that can be reproduced exactly years later.

Built with **FastAPI**, **SQLAlchemy 2 (async)**, **PostgreSQL with row-level security**, **Celery + RabbitMQ** and **Redis**, all run with Docker Compose.

> Money is exact to the kobo. Approved runs are never edited. One organization can never see another's data.

**Live API:** <https://harborhr.onrender.com> · **Swagger docs:** <https://harborhr.onrender.com/docs> · every route is under `/api/v1`. It runs on a free instance, so the first request after a quiet period can take a while as the service wakes up.

---

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Run lifecycle](#run-lifecycle)
- [Key design decisions](#key-design-decisions)
- [What happens if…](#what-happens-if)
- [Multi-tenancy](#multi-tenancy)
- [Security](#security)
- [Observability](#observability)
- [Project structure](#project-structure)
- [Running it locally](#running-it-locally)
- [Running the tests](#running-the-tests)
- [Performance](#performance)
- [API overview](#api-overview)
- [Known limits](#known-limits)
- [Project documents](#project-documents)

---

## What it does

| Area | Features |
|---|---|
| **Organizations and users** | Sign-up with email or Google, email verification, invites, three roles (Admin, Payroll Officer, Employee) |
| **Employees** | Employment periods (rehires supported), effective-dated pay versions, deactivation instead of deletion |
| **Statutory rules** | Versioned tax bands, relief and pension rates. A run uses the version in force on the first day of its period |
| **Payroll runs** | Start, recalculate, submit, send back, approve, mark paid, cancel. Calculation runs in the background |
| **Calculation** | Proration for joiners and leavers, mid-month pay changes split into segments, progressive PAYE, one-off bonuses and reimbursements, banker's rounding to the kobo |
| **Adjustments** | Corrections to an approved run, applied in the next run instead of editing the past |
| **Payslips** | Stored with every input and intermediate value, returned with line items (earnings, deductions, employer contributions) that add up to gross and net |
| **Reports** | Run summary, statutory remittance (PAYE and pension), and an organization dashboard |
| **Audit** | A log of every run state change, pay change, adjustment and employee change |

The business rules (R-xx) and product decisions (D-xx) it implements are listed in [harborhr-project-path.md](harborhr-project-path.md).

---

## Architecture

```
                ┌──────────────┐   202 Accepted    ┌─────────────┐
  Client ──────▶│  FastAPI API │──── enqueue ─────▶│  RabbitMQ   │
    ▲           └──────┬───────┘                   └──────┬──────┘
    │  SSE events      │ async sessions                   │
    │                  ▼                                  ▼
    │           ┌──────────────┐  sync session    ┌──────────────┐
    │           │ PostgreSQL   │◀─────────────────│ Celery worker│
    │           │ (RLS per org)│                  │ (calculation)│
    │           └──────────────┘                  └──────┬───────┘
    │                  ▲                                 │ heartbeat, pub/sub
    │                  │                                 ▼
    └──────────────────┴─────────────────────────── ┌────────────┐
                 stuck-run sweeper (Celery beat)    │   Redis    │
                                                    └────────────┘
```

- **API** (`app/api`): routers, then services (business rules), then repositories (SQL). A middleware adds a request ID (`X-Request-Id`) to every response, and rate limits are route dependencies. Sentry is initialised at startup in the API and the worker, and its FastAPI and Celery integrations capture errors and traces.
- **Calculation** (`app/api/services/pay_calculation.py`, `task_run.py`): the pay and tax maths are pure functions with no database access. The worker gathers the inputs, calls them, and saves the results in one transaction.
- **Worker** (`app/worker`): Celery with `acks_late` and a prefetch multiplier of 1. A Redis heartbeat marks a run as alive. Celery beat runs a sweeper that requeues runs whose worker died, and it also clears expired idempotency keys and expired invites.
- **Notifications**: the worker publishes to Redis pub/sub after committing, and the API forwards the event to the organization's SSE stream (`GET /events`). `GET /runs/{id}` is always the source of truth.

---

## Run lifecycle

A run has two independent states: **where it is in approval** (`run_status`) and **whether its numbers are ready** (`computation_status`).

```mermaid
stateDiagram-v2
    [*] --> draft: start (202)
    draft --> draft: recalculate (202)
    draft --> in_review: submit
    in_review --> draft: send back (reason required)
    in_review --> approved: approve
    approved --> paid: mark paid (payment reference)
    draft --> cancelled: cancel
    paid --> [*]
    cancelled --> [*]
```

| Action | Who | From → to | Checked first |
|---|---|---|---|
| **Start** | Admin, Payroll Officer | → `draft` | One run per period, excluding cancelled runs (`RUN_PERIOD_CONFLICT`). Every earlier run is approved, paid or cancelled (`PREVIOUS_RUN_OPEN`). Returns 202, and the run is `calculating` |
| **Recalculate** | Admin, Payroll Officer | `draft` → `draft` | Picks up the latest employees, pay, rule version and pending adjustments. Returns 202 |
| **Submit** | Admin, Payroll Officer | `draft` → `in_review` | The run is `calculated` (`RUN_NOT_CALCULATED`), and no employee has negative net pay. Every problem employee is returned in one response (`NEGATIVE_NET_PAY`). Submitting freezes the results |
| **Send back** | Admin, Payroll Officer | `in_review` → `draft` | A reason is required |
| **Approve** | Admin only | `in_review` → `approved` | Separation of duties: nobody who started, recalculated or submitted the run, entered its one-off values or created an adjustment in it can approve it (`APPROVER_NOT_ELIGIBLE`). Approving also marks the included adjustments as applied, in the same transaction |
| **Mark paid** | Admin only | `approved` → `paid` | A payment reference is required. No money moves; this only records it |
| **Cancel** | Admin, Payroll Officer | `draft` → `cancelled` | Final. A new run for the period is a new run, never a reopened one |

**Computation status:** `calculating` while a worker holds the run, then `calculated`, or `failed` if retries run out. While a run is calculating, it can't be submitted or recalculated again.

Once a run is **approved or paid**, neither it nor its payslips can change through any endpoint. Any action in the wrong state returns `RUN_INVALID_STATUS`.

---

## Key design decisions

Each decision lists the alternative that wasn't chosen. The longer reasoning is in [harborhr-project-path.md §6 and §8](harborhr-project-path.md).

| Decision | Chosen | Not chosen, and why |
|---|---|---|
| **Money** | `Decimal` in code, `NUMERIC(14,2)` in the database, strings with exactly two decimals in JSON. Half-to-even rounding, once per line | Floats or integer kobo. Floats can't represent kobo exactly. Integer kobo works, but makes every rule's "round once, here" step harder to read |
| **Organization isolation** | PostgreSQL **row-level security**. The app connects as a non-owner role, and each transaction sets `app.current_org`. The application also filters by organization | Application filters only. One forgotten `WHERE organization_id = …` would leak data. With RLS as a safety net, that mistake fails closed |
| **Calculation** | **Asynchronous**: `POST /runs` returns 202, and a Celery worker calculates | Synchronous. A large run would hold an HTTP request and a database connection open for seconds to minutes |
| **Finding out it finished** | **SSE** per organization, plus `GET /runs/{id}` | Polling only. It wastes requests and adds latency, so polling is kept only as a fallback after reconnecting |
| **Retries and double-clicks** | An `Idempotency-Key` header on every state-changing action. The key is stored *before* the work, with a hash of the request body and the stored response | Relying on state checks alone. A retried approve would return an error instead of the original success |
| **Reproducibility** | A payslip stores its inputs (pay version, rule version, days paid), every rounded line and every intermediate tax value. Corrections are always new rows | Recalculating old payslips from current data. That breaks as soon as pay or rules change |
| **Dashboard speed** | Heavy totals are stored once when a run is calculated (`run_summary`, `prorated_pay`). Employee activity is a running total over months | Aggregating payslips on every request. It measured about 1.2 s of database time per request at 5,000 employees |

---

## What happens if…

| Situation | What handles it | Result |
|---|---|---|
| **A user double-clicks approve**, or a client retries after a timeout | The `Idempotency-Key` row is written *before* the work, in the same transaction, with a keyed hash of the request body | The retry gets the **stored first response**. While the first request is still running, a retry gets `IDEMPOTENCY_REQUEST_IN_PROGRESS`. The same key with a different body gets `IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD` |
| **Two users act on the same run at once** | `SELECT … FOR UPDATE NOWAIT` on the run, then the state is re-read before acting | Exactly one succeeds. The other gets `RUN_LOCKED` (retryable), or `RUN_INVALID_STATUS` if the state has already moved on |
| **Two requests start a run for the same month** | A partial unique index on `(organization_id, period)` that excludes cancelled runs | One run is created. The other gets `RUN_PERIOD_CONFLICT`, even if both passed the application check |
| **A worker crashes mid-calculation** | The whole calculation is one transaction, and `acks_late` is on. A Redis heartbeat (`ping:{run_id}`) expires, and a beat job finds runs with no heartbeat that have waited longer than `RUN_MAX_QUEUE_WAIT` | Nothing half-written is kept. The task is redelivered or requeued, and the run calculates again from scratch |
| **The same task is delivered twice** | The worker locks the run and calculates only if it's still `draft` and `calculating`. A Redis key per Celery task ID records completed tasks | The duplicate exits without writing anything |
| **Postgres briefly drops a connection or hits a serialization conflict** | Those errors (`OperationalError`, `InterfaceError`, `TransactionRollbackError`) are retried up to 5 times with exponential backoff and jitter | Usually recovers. If retries run out, the run is marked `failed` and the message goes to the dead-letter queue `harbor.dlq` |
| **Any other calculation error** | The transaction is rolled back, the run is marked `failed`, and the task is rejected without requeueing | The run shows `failed` with an SSE event. The message is kept in `harbor.dlq` for inspection |
| **A calculation runs past its limit** | At 100 s, Celery's **soft** time limit raises `SoftTimeLimitExceeded` inside the task. It goes through the same error handling as any other calculation error | The transaction is rolled back, the run is marked `failed`, and the message goes to `harbor.dlq` |
| **The soft limit can't get through** (the worker is blocked inside a long database call) | The **hard** limit at 120 s kills the worker process. No code runs in it after that, so nothing can mark the run failed | Nothing is committed. The run stays `calculating` until the beat job requeues it |
| **A browser misses SSE events** while disconnected | It reconnects with `Last-Event-ID`. Missed events are replayed from `run_state_log` | The client catches up, and `GET /runs/{id}` confirms the current state |

---

## Multi-tenancy

Organizations are isolated **twice**: every query filters by `organization_id`, and Postgres **row-level security** enforces it again underneath.

- **The app can't bypass RLS.** The API and workers connect as `harbor_app`, created by `scripts/db.sh` as `NOSUPERUSER NOBYPASSRLS` and not the owner of any table. Only migrations run as the owner role.
- **The organization is set per transaction.** Repositories call `set_config('app.current_org', :org, true)`. The `true` makes it local to the transaction, so a pooled connection can never carry one organization's setting into another request.
- **It survives commits.** The organization is also stored on the SQLAlchemy session (`session.info`). An `after_begin` listener ([app/database/session.py](app/database/session.py)) sets it again at the start of every new transaction, so a refresh or query after a commit stays inside the tenant.
- **The policies fail closed.** They compare `organization_id` with `NULLIF(current_setting('app.current_org', true), '')::uuid`. With no organization set, that's `NULL`, which matches no rows.
- **Workers set the organization from the task** (`org_id` in the Celery payload) before reading anything.
- **Cross-organization jobs use `SECURITY DEFINER` functions.** The stuck-run sweeper (`calculating_runs()`) and the idempotency-key cleanup (`purge_expired_idempotency_keys()`) run with the owner's rights, but only through those two narrow functions, not a general bypass.
- **Composite foreign keys** such as `(employee_id, organization_id)` mean a child row can't point at another organization's employee, even if application code got it wrong.
- **Another organization's resource returns 404,** never 403, so a user can't even confirm that it exists.

RLS covers the tenant tables: employees, employment periods, pay, runs, participants, one-off values, payslips, segments, adjustments, the audit logs and idempotency keys. It doesn't cover `users`, `invites`, `roles` and `statutory_rules`, which are protected by authentication and membership checks, or are global reference data.

---

## Security

- **Passwords:** Argon2 (`pwdlib`) with a server-side pepper, so a leaked database alone isn't enough to attack the hashes.
- **Tokens:** a short-lived JWT access token (10 minutes) and a refresh token (7 days), each signed with its own secret. The refresh token is sent as an `HttpOnly`, `SameSite=Lax` cookie, `Secure` outside development.
- **Sign-in options:** email and password with a one-time code for verification (15-minute expiry, 5 attempts), or Google (OpenID Connect through Authlib).
- **Invites:** the token is stored only as a keyed hash (HMAC-SHA256) and expires. Accepting an invite is single-use.
- **Authorization:** every route declares the roles it allows (`require_roles`). Business rules such as separation of duties are checked in the service layer. Organization isolation is enforced by RLS as well (see above).
- **Rate limits:** Redis-backed limits on read and write routes, stricter on writes.
- **Statutory rules** can only be added by HarborHR staff, never by a customer role (D-13).
- **Errors** use one format with a code and a message. They never include stack traces or reveal other organizations' data.
- **Secrets** come only from environment variables ([.env.example](.env.example)), never from the code.

---

## Observability

- **Request IDs:** every response has an `X-Request-Id` header, and every error body includes the same `request_id`. Someone reporting a problem can quote one ID that matches the server's records.
- **Sentry in the API and the worker:** errors, traces and profiles, plus structured logs through `sentry_sdk.logger`. Log lines carry named fields, such as the run ID and `details={"org_id": …}`, rather than formatted strings, so they can be searched by organization or run. The sample rates are set to 100%, which suits development. Production would lower them.
- **Calculation duration per run:** `started_at` and `ended_at` on every run. The performance numbers below were measured from these.
- **Audit trail:** `run_state_log` records every state change, and `run_value_log` records the values before and after each change, for example the run summary and the stored prorated pay. Both are written by a Celery task and can't be edited through the API.
- **Skipped employees:** an employee left out of a run, for example one with no pay record covering the month, is logged with the reason and listed in the run summary.

---

## Project structure

```
app/
├── main.py              app, middleware, exception handlers, Sentry, lifespan
├── deps.py              dependency wiring: sessions, services, roles, rate limits
├── middleware.py        request ID
├── api/
│   ├── routers/         HTTP layer: one module per resource
│   ├── services/        business rules, flows and the calculation (pay_calculation.py, task_run.py)
│   ├── repo/            SQL and queries, including the dashboard aggregates
│   ├── models/          SQLAlchemy models, constraints and indexes
│   └── schemas/         Pydantic request and response models
├── core/                settings, enums and error codes, exceptions, security
├── database/            engines, sessions, the RLS listener
└── worker/
    ├── celery_app.py    Celery app and Sentry
    ├── celeryconfig.py  queues, dead-letter exchange, beat schedule
    └── tasks/           calculate_run, recover_run, emails, invites, audit logs, key cleanup
alembic/versions/        migrations, including the RLS policies and SECURITY DEFINER functions
scripts/                 database role setup (db.sh), role seeding
test/                    pytest suite, one module per area
```

---

## Running it locally

**Prerequisites:** Docker Desktop (give it at least 4 GB of memory), [uv](https://docs.astral.sh/uv/), and Python 3.14 for running the tests.

1. **Create `.env`** from the example, and replace every `change-me`:

   ```bash
   cp .env.example .env
   ```

   The example uses the Compose service names as hosts (`harborhr_postgres`, `harborhr_rabbitmq`, `harborhr_redis`). The `127.0.0.1` version of each URL is there too, for running the API on the host. The test variables always point at a local Postgres and Redis.

2. **Start the stack:**

   ```bash
   docker compose up --build
   ```

   The `harborhr_migration` service runs `alembic upgrade head` and seeds the roles, then the API, two workers and beat start. On first start, `scripts/db.sh` creates the application role `harbor_app` **without** `BYPASSRLS`, so RLS applies to the app.

3. **Open the API:** <http://localhost:8000/docs> (OpenAPI UI). All routes are under `/api/v1`. The health check is at `GET /health`.

> **After adding a migration, rebuild:** `harborhr_migration` uses the built image, not a mounted copy of the code. So `docker compose up --build` is needed for it to see new migration files. The API and workers mount the repository and pick up code changes, although the workers need a restart.

---

## Running the tests

The tests run **locally only**, with no test container. They need a **local PostgreSQL and Redis** on the host, with a dedicated test database and Redis database set by the test variables above (`DB_TEST`, `ASYNC_APP_TEST_DB_URL`, `ASYNC_OWNER_TEST_DB_URL`, `TEST_REDIS_URL`).

```bash
# once: create the test database named in DB_TEST on the local Postgres
createdb harborhr_test

uv sync
uv run pytest
```

The test setup creates the test role and its grants itself, and builds the tables on each run.

- **Isolation between tests:** each test runs inside a transaction that is rolled back afterwards. The schema is created with `metadata.create_all`, and the tests connect as a non-owner role, as the app does.
- **No live broker:** Celery tasks are patched out, so the tests never need RabbitMQ.
- **Coverage:** 227 tests. They include every Finance worked example to the kobo (full month, joiner, bonus, mid-month salary change, negative net, rounding cases) and the rounding-order regressions. Calculation and adjustment tests reference the rule IDs they prove (R-10 to R-51, R-80 to R-82, D-03 to D-21).

---

## Performance

Measured on an **Intel Core i7-8550U laptop** (4 cores / 8 threads, 1.8 GHz base), 7.9 GB of RAM with 3.75 GB given to Docker Desktop, an NVMe SSD, Windows 11, and Postgres 18.4 with default settings. Everything ran on that one machine: the API, workers, Postgres and the load generator.

### Calculating a run

Timed from the worker's `started_at` to `ended_at`, through the real API and Celery.

| Run | Employees | Calculation | Whole task | Target |
|---|---|---|---|---|
| Full months, no extras | 500 | 0.3–1.0 s | | **< 10 s** ✓ |
| With 100 mid-month raises, 50 joiners, 30 leavers, 150 adjustments, 100 one-off values | 550 | 0.9–2.6 s | | ✓ |
| The same mix at ten times the size | 5,000 | **11.0 s** | **21.9 s** (loading, calculating and writing 5,000 payslips and 6,000 segments) | **< 90 s** ✓ |

### Reading the dashboard

k6 with **50 virtual users**, each waiting 5–15 s between loads like a person reading the page, against an organization with **5,000 employees and 24 months of runs** (117,000 payslips). The full 24-month range was requested each time.

| | p50 | p95 | p99 | Errors | Target |
|---|---|---|---|---|---|
| Run 1 | 60 ms | **123 ms** | 220 ms | 0% | **p95 < 300 ms** ✓ |
| Run 2 | 80 ms | **200 ms** | 319 ms | 0% | ✓ |

The k6 scripts for these tests are kept outside the repository.

### How it got there

The first load test failed badly. Each step below came from measuring first (`EXPLAIN ANALYZE`, and sampling `pg_stat_activity` during the test), not from guessing.

| Step | What the measurement showed | Change | Result |
|---|---|---|---|
| 1. First run: 50 VUs with no pause | p95 **15.9 s**, and **59% of requests failed with 500**. Each request opens 5 sessions to run its queries in parallel, so 50 users wanted up to 250 connections from a pool of 15 | — | A baseline |
| 2. Time each query | About **1.2 s of Postgres time per request**: the trend took 828 ms, the totals 561 ms, the cost breakdown 227 ms and the distribution 63 ms | The trend and the headline read the runs' stored `run_summary` instead of aggregating payslips | Trend **828 → 0.3 ms**. Totals 561 → 229 ms |
| 3. Three API processes, pool of 20 | Errors stopped, but p95 stayed around 11 s. With no pause between requests, latency ≈ users ÷ throughput (50 ÷ 5.8 requests/s ≈ 8.6 s), whatever the queries cost | The k6 test now waits 5–15 s between loads, like a person reading the page | The test measures real use, not a queue |
| 4. Profile the slowest query | 227 of the 229 ms went to employee activity. It paired every month with every employment period (24 × 5,300 ≈ 127,000 rows) and then grouped them back into 24 | A **running total**: a +1 when someone starts and a −1 when they stop counting as active, summed with a window function | **198 → 7 ms**. It returned the same results as the old query on real data and on 9 boundary cases |
| 5. Sample what's running during the test | p95 was still 0.7–1.7 s. The cost breakdown was **63%** of all active query samples, and Postgres reached **684% CPU**. To total one run's pay, it scanned **every segment of every run ever calculated** (117,000 rows, 3 parallel processes per request) | The worker now stores each run's **prorated pay per component** when it calculates the run, and the breakdown reads one row | p95 **123–200 ms**. Postgres peaked at **36–67% CPU** |

Two correctness bugs came to light along the way:
- **The median was calculated in floating point.** `percentile_cont` interpolates in `double precision`, so a median that should be exactly ₦355,966.665 came back a fraction above it and rounded the wrong way. It's now the average of the two middle values from `percentile_disc`, calculated exactly in Python.
- **A cartesian product in the worker's one-off query.** It paired every one-off value with every payslip in the organization. On a first run there are no payslips yet, so **every bonus and reimbursement was silently dropped**. On a recalculation of the 5,000-employee run, it built 5 million rows and ran Postgres out of memory. Only testing at full size exposed it.

---

## API overview

The deployed API is at <https://harborhr.onrender.com/api/v1>, and its Swagger docs are at <https://harborhr.onrender.com/docs>.

All responses use one shape: `{"message": …, "data": …}`. Errors use `{"error": {"code": …, "message": …}}`, with a stable machine-readable `code`. Lists use cursor pagination. Dates are ISO 8601, timestamps are UTC, and pay periods are calculated in **Africa/Lagos** time.

| Resource | Endpoints |
|---|---|
| Auth | `POST /auth/signup`, `/auth/login`, `/auth/refresh`, `/auth/logout`, Google sign-in, email verification |
| Organization, invites | `GET/PATCH /organization/{id}`, `POST /invites`, `POST /invites/accept` |
| Employees | `POST/GET /employees`, employment periods, pay versions (`POST /employees/{id}/pay`, void), deactivate and reactivate |
| Statutory rules | `GET /statutory-rules`; adding a version is for HarborHR staff only |
| Runs | `POST /runs` (202), `POST /runs/{id}/recalculate` (202), `submit`, `send-back`, `approve`, `mark-paid`, `cancel`, `GET /runs`, `GET /runs/{id}` |
| Run reports | `GET /runs/{id}/summary`, `/runs/{id}/remittance`, `/runs/{id}/payslips`, `/runs/summaries`, `/runs/remittances` |
| Payslips | `GET /payslips`, `GET /payslips/{id}`: the employee's own, approved or paid runs only, with line items |
| Adjustments | `POST/GET /adjustments` |
| Dashboard | `GET /dashboard?from=&to=`: headline, trend, employee activity, cost breakdown, net pay distribution, pending work |
| Events | `GET /events`: the SSE stream of run events for the organization |

State-changing run actions require an `Idempotency-Key` header. Reusing a key with a different body returns `IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD`.

---

## Known limits

These are deliberate cuts or known gaps, not surprises.

- **Immutability is enforced by the application, not the database.** Approved runs and payslips can't be changed through any endpoint, but the database would still accept an `UPDATE` from the owner role. Revoking `UPDATE`/`DELETE` or adding triggers is a planned hardening step.
- **The dashboard opens five database connections per request** to run its queries in parallel. With three API processes, that puts the pool close to Postgres's default of 100 connections. In production this would go through a connection pooler such as PgBouncer.
- **The tax rules are the app's own, not official Nigerian law.** The tax bands, relief formula and pension rates come from a simplified rule set defined for this project (statutory rule version 2026-01). They don't follow the current Nigerian tax legislation or official FIRS tables, so the PAYE figures are not valid for real filings. New bands can be added as a new rule version, but that has to be done by hand from the official source.
- **Personal data after an organization leaves is not handled** (D-08). Records are kept, and the organization is deactivated.

---

## Project documents

| Document | What's in it |
|---|---|
| [harborhr-brief.md](harborhr-brief.md) | The original product brief: rules R-xx, Finance's worked examples, and the PM decisions log D-xx |
| [harborhr-design-doc.md](harborhr-design-doc.md) | Data model, run flow, calculation engine, authorization matrix, trade-offs, risks, and Example 4 worked by hand |
| [harborhr-project-path.md](harborhr-project-path.md) | The consolidated spec: final rules, architecture decisions, non-functional requirements, and the build plan |
