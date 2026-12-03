# Messy Lead Intake & Triage Pipeline

A public dashboard that turns messy inbound messages into structured leads.
Submit a message, upload a CSV, or call the intake API. Gemini extracts lead
details, live checks verify email domains and company websites, and routing
rules decide whether to qualify, reject, or send a lead for human review.

## Live demo

- [Open the lead dashboard](https://messy-lead-intake-triage-pipeline-1.onrender.com)
- [Open the API docs](https://messy-lead-intake-triage-pipeline.onrender.com/docs)
- [Architecture and design decisions](./DECISIONS.md)

The dashboard and intake API are open without login. Use synthetic data when testing.

### Try the live intake API

Run this command in Windows PowerShell:

```powershell
'{"source":"email","raw_text":"Please send pricing for automating appointment reminders. Contact readme.demo@gmail.com."}' | curl.exe -sS -i -H "Content-Type: application/json" --data-binary '@-' https://messy-lead-intake-triage-pipeline.onrender.com/api/ingest
```

A successful response includes a `lead_id`, extracted details, and a routing
reason. This Gmail-only inquiry should go to `NEEDS_REVIEW`.

### Try the dashboard

1. Submit a sample lead or upload a CSV.
2. Open a lead to see its extracted fields, routing reason, and audit trace.
3. Edit and approve a lead under **Needs Review**, then check **Approved**.
4. Use **Export to CSV** to download the leads in the current filter.

## Local startup

Install Python 3.12 or later, Node.js 22.12 or later, and Docker with Compose v2. Start Docker and run the following from the repository root in PowerShell.

```powershell
Copy-Item .env.example .env
Copy-Item frontend/.env.example frontend/.env
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd ci --prefix frontend
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
```

On macOS or Linux, use `cp` for `Copy-Item`, `python3` to create the virtual environment, `./.venv/bin/python` for the virtual environment interpreter, and `npm` for `npm.cmd`.

Start the API from the repository root.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload --reload-dir backend
```

Start the frontend in a second terminal from the repository root.

```powershell
npm.cmd run dev --prefix frontend
```

## Verify locally

```powershell
curl.exe --fail http://127.0.0.1:8000/api/health
curl.exe --fail -i -H "Origin: http://localhost:5173" http://127.0.0.1:8000/api/health
.\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini current
npm.cmd run build --prefix frontend
```

Expect `{"status":"ok"}`, an `access-control-allow-origin` header matching the supplied origin, and the Alembic revision at `head`. On macOS or Linux, use `curl` for `curl.exe`. Open `http://localhost:5173` and check that the lead queue loads. A fresh database shows **No leads yet**. The build writes to `frontend/dist/`.

## Public intake API

Send unauthenticated JSON to `POST /api/ingest`. `source` is required and accepts `email`, `form`, `dm`, or `transcript`. `raw_text` must be a nonblank string of at most 32,768 characters. `external_id` is optional and can be a string of up to 255 characters or `null`. Invalid submissions return HTTP `400` with an `error` and, when identifiable, a `field`.

```powershell
'{"source":"form","raw_text":"Synthetic request for a demo","external_id":"example-1"}' | curl.exe -sS -i -H "Content-Type: application/json" --data-binary '@-' http://127.0.0.1:8000/api/ingest
```

Set `GEMINI_API_KEY` in the root `.env` using a Gemini Developer API key from a Free-tier project. `GEMINI_MODEL` defaults to `gemini-3.1-flash-lite` and can be set to another Free-tier model that supports structured output. Restart the API after changing either value. [Gemini model and pricing](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite)

The API saves valid input and returns `201` with `lead_id`, `status`, `extracted`, `enrichment`, and `routing_reason` after processing. Without a configured key, it saves the lead and returns `503 PENDING`. Resubmit the same text after configuring the key to process that lead. In-progress duplicates receive `202 PROCESSING` and the same ID. Completed duplicates receive the stored body and HTTP status. A later submission can reclaim an abandoned processing attempt after two minutes.

### Routing and verification

1. Failed extraction routes to `NEEDS_REVIEW` with explicit audit errors and unavailable extraction fields. Gemini gets up to 12 seconds per attempt and one retry for recoverable errors.
2. Identifiable spam, gibberish, and non-actionable messages are `REJECTED`.
3. Actionable `SUPPORT` and other leads outside `SALES` or `PARTNERSHIP` go to `NEEDS_REVIEW`. A sales or partnership lead needs confidence of at least `0.75`, a usable contact email, and either a verified non-free business email domain or a live company website. A free email can be used for contact when an independent website verifies the company. Known free email provider sites are excluded from website verification. Any remaining case goes to `NEEDS_REVIEW`.

Email verification looks for a non-null DNS MX record and checks a list of common free providers. A final website `2xx` verifies availability. Title extraction is optional. The website check has a five-second deadline across DNS, connection, redirects, and body reads. It validates and pins public addresses at each hop and inspects at most 128 KiB for the title. Results and errors are stored with the lead and its audit trace.

### CSV batches

Upload one UTF-8 CSV using multipart field `file`. The header must contain `source` and `raw_text`, with optional `external_id`, in any order. Each column can appear once. Use an empty cell for an absent `external_id`. A file can contain up to 100 data records and 128 KiB, with a 144 KiB limit on the complete multipart request. The same source and field length validation applies as for direct intake.

```powershell
$upload = curl.exe -fsS -F 'file=@synthetic.csv;type=text/csv' http://127.0.0.1:8000/api/batches | ConvertFrom-Json
curl.exe -fsS "http://127.0.0.1:8000$($upload.status_url)"
```

`POST /api/batches` returns `202` after saving the batch and its rows, including invalid rows. Poll `GET /api/batches/{batch_id}` using `status_url` for counts and per-row status. `row_number` is the physical line where the record starts, with the header on line 1. Quoted multiline fields retain their newlines. Invalid rows with known boundaries do not interrupt parsing. If quoting makes the next boundary uncertain, the API marks that record invalid, reports a warning, and processes the rows it could read. A batch is `COMPLETED` once every row is `COMPLETED`, `INVALID`, or `FAILED`. Provider extraction failures mark a row `FAILED` and keep its linked lead in `NEEDS_REVIEW`.

Each API process runs three CSV worker slots when Gemini is configured. Direct intake and CSV share one PostgreSQL rate limit for all Gemini attempts, including retries. `GEMINI_REQUESTS_PER_MINUTE` defaults to 5. Set it at or below the project's quota. When a first attempt cannot get a slot within 15 seconds, CSV retries the row later and direct intake returns `503 PENDING`. This setting controls request starts. Gemini also applies token and daily limits. [Gemini rate limits](https://aistudio.google.com/docs/rate-limits)

Queued rows resume after a restart. An interrupted claim becomes eligible again after its two-minute lease expires. If the lead was saved before the interruption, the worker reuses its completed intake response. A graceful shutdown lets active rows finish. Without a Gemini key, uploads are accepted and valid rows stay queued until an API process starts with a key.

### Dashboard and review

Open `http://localhost:5173` to submit a lead, upload a CSV, or filter the queue. Open a lead to inspect its source message, extraction, original enrichment, and timestamped trace. For a Needs Review lead, save validated edits before clicking Approve or Reject. The trace retains the original extraction, and the enrichment remains the snapshot collected during intake.

`GET /api/leads` accepts `status`, `limit`, and `offset`. `GET /api/leads/{lead_id}` includes the trace. `PATCH /api/leads/{lead_id}/extracted` saves the editable extraction fields and recomputes `missing_fields`. `POST /api/leads/{lead_id}/review` accepts `APPROVE` or `REJECT` as `action`. Repeating a completed action returns the current lead without adding another event. Other changes to a decided lead return `409`. Ingest duplicates still replay the original intake result.

**Export to CSV** downloads every lead in the active filter. The server quotes all cells and prefixes formula-like text with an apostrophe. [CSV injection guidance](https://owasp.org/www-community/attacks/CSV_Injection)

### Outbound webhooks

Save a public `https://` URL under **Webhook destination**. The dashboard displays the hostname and accepts a replacement URL or a clear action. The URL is stored server-side. This setting is shared by visitors to the public demo. Use a test receiver and synthetic lead data.

When a lead first becomes `AUTO_QUALIFIED` or `APPROVED`, its status and one webhook delivery record commit together. The worker POSTs the structured lead with a `delivery_id` in the body and in the `Idempotency-Key` and `X-Delivery-ID` headers. Rejected leads have no delivery. If the destination was empty at the transition, the trace shows **Not configured** with zero attempts. Changes to the setting apply to future transitions. Each queued delivery and its retries keep the original destination and payload.

The sender requires HTTPS on port 443, validates and pins public DNS addresses on every attempt, and blocks redirects. Each attempt has a five-second deadline and a 32 KiB response body limit. The trace records the attempt start, finish, response status, and any failure. A restarted worker resumes queued deliveries. An interrupted in-flight attempt becomes failed after its two-minute lease expires. [SSRF prevention guidance](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)

Open a failed delivery and click **Retry Webhook**. The API queues one retry per observed failed attempt, reusing its delivery ID. A timeout can happen after the receiver accepts the POST, so a later retry can deliver it again. Receivers can deduplicate using `delivery_id`. [Transactional outbox pattern](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html)

The destination APIs are `GET` and `PATCH /api/settings/webhook` with `{"destination":"https://…"}` or `{"destination":null}` for writes. To retry a failed delivery with the API, POST `{"attempt_count":1}` to `/api/leads/{lead_id}/webhook/{delivery_id}/retry`, using the observed attempt count.

For the PostgreSQL integration tests, set `TEST_DATABASE_URL` to a test database connection string. The test suite creates an isolated schema and applies the migrations there.

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-dev.txt
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

## Configuration and migrations

- The root `.env` is for PostgreSQL and server configuration. If you change the local database user, password, or name, update `DATABASE_URL` to match and URL-encode reserved characters in the connection URL. PostgreSQL uses these settings when initializing its data volume.
- `CORS_ORIGINS` is a JSON array of exact frontend origins, including scheme and port where applicable. Restart the API after changing it.
- `frontend/.env` holds the public `VITE_API_BASE_URL`. Restart Vite or rebuild the deployed frontend after changing it. Vite embeds `VITE_` variables in browser assets, so keep credentials in server configuration. [Vite environment variables](https://vite.dev/guide/env-and-mode.html)
- The health route checks whether the API is running. Use `alembic current` with the configuration above to check the database connection and revision.
- Create a schema revision with `.\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini revision -m "describe schema change"`. Fill in `upgrade()` and `downgrade()` in the generated file, then run `upgrade head`. Revision `0001` establishes the migration history before the first application tables.
- Run `docker compose down` to stop PostgreSQL and retain its data volume.

## Deployment

1. Create a Neon Free PostgreSQL database for durable storage across API restarts. Use its direct TLS connection string as the backend `DATABASE_URL`, changing the URI scheme to `postgresql+psycopg://` and retaining the supplied query parameters. From your local terminal, set this server-side environment variable and run the same `alembic upgrade head` command against Neon before deploying each schema change. [Neon Free plan](https://neon.com/docs/introduction/plans)
2. Deploy `backend/` as a Render Free Web Service. Use `pip install -r requirements.txt` to build it and `uvicorn app.main:app --host 0.0.0.0 --port $PORT` to start it. Set `DATABASE_URL`, `CORS_ORIGINS`, and `GEMINI_API_KEY` in the backend service and use `/api/health` as its health check. Expect a cold start after the service idles. [Render FastAPI deployment](https://render.com/docs/deploy-fastapi) · [Render free services](https://render.com/docs/free)
3. Deploy `frontend/` as a Render Static Site with build command `npm ci && npm run build` and publish directory `dist`. Set `VITE_API_BASE_URL` to the deployed API origin. Add the static site's HTTPS origin to `CORS_ORIGINS` on the backend. [Render Static Sites](https://render.com/docs/static-sites)
