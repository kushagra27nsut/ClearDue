# ClearDue — HackEX project

**Working problem:** B2B suppliers struggle to resolve delayed payments because invoice, purchase-order, delivery and payment information is fragmented. Finance operators spend time finding discrepancies and deciding what to do next.

**MVP promise:** Turn a receivable into a reviewable resolution case: compare recorded invoice / PO / delivery figures, flag discrepancies with transparent rules, attach supporting documents, and draft a buyer follow-up for human review.

> This repository is a new, standalone HackEX project. It is not a continuation of any previous project. The sample cases and values are synthetic demonstration data, not real customer records or customer-validation evidence.

## Current implementation

- Receivables dashboard with outstanding balance, review, overdue and paid summary metrics.
- Create a case with buyer, invoice, purchase-order, delivery and payment figures.
- Deterministic reconciliation rules for invoice-vs-PO amount, billed-vs-ordered quantity, billed-vs-delivered quantity, missing delivery quantity and outstanding balance.
- Status and priority derived from explicit rules; no opaque AI score.
- Attach supporting files to a case and download them later.
- Optional Gemini document extraction for PDF, image, TXT, CSV, DOCX and XLSX files. Extraction results are shown for operator review; ClearDue does not silently apply model output.
- Apply reviewed invoice, purchase-order or delivery fields to a case, then rerun deterministic reconciliation.
- Generate a follow-up email draft for operator review; the system does not send email.
- Activity log, case deletion and manual operational-resolution marker.
- SQLite persistence and unit tests for core reconciliation logic.

## Not implemented yet

- Automatic background extraction. The operator must explicitly choose “Extract with Gemini”.
- Guaranteed extraction accuracy; all extracted fields require source-document review.
- Email ingestion, sending, accounting integrations or bank/payment verification.
- Multi-tenant permissions, per-user accounts, cloud file storage or full production security hardening. A single-operator sign-in protects the workspace; see below.
- GST/tax compliance checks or legal claims about payment obligations.

These remain outside the current MVP. Quantities also need to use the same unit of measure for a meaningful comparison.

## Configure sign-in

The app requires one operator account. Credentials are never stored in the database or in browser storage: the browser receives a signed, HttpOnly session cookie only.

From the `backend` folder, run:

```bash
python scripts/generate_auth_config.py
```

Enter a username and password when prompted. The tool prints four environment lines; copy them into the project-root `.env` file (do not share the output). It does not modify an existing `.env` file. `APP_PASSWORD_HASH` is a salted PBKDF2-HMAC-SHA256 hash, never a plaintext password. `APP_SESSION_SECRET` signs the session cookie.

Set `APP_ENV=development` for local work. Set `APP_ENV=production` only when the app is served over HTTPS: production rejects missing or weak secrets, marks cookies `Secure`, and disables `/docs`, `/redoc` and `/openapi.json`. `APP_SESSION_MAX_AGE` defaults to 28800 seconds (8 hours).

If the app starts with missing authentication configuration it exits with a clear setup error instead of running unprotected.

## Run locally

Permanent project root: `D:\Projects\ClearDue\`

Requirements: Python 3.11+.

```powershell
cd D:\Projects\ClearDueackend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8010
```

Open `http://127.0.0.1:8010`.

Existing `.venv` (install/update deps only):

```powershell
cd D:\Projects\ClearDueackend
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Existing virtual environment (Windows PowerShell, timezone dependency fix only):

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install "tzdata>=2024.1"
```


Open:

- App / sign-in: http://127.0.0.1:8010 (unauthenticated requests redirect to `/login`)
- API docs (development only): http://127.0.0.1:8010/docs
- Health (public liveness): http://127.0.0.1:8010/api/health
- Readiness (public DB check): http://127.0.0.1:8010/api/ready

Sign in with the `APP_USERNAME` and password used to generate `APP_PASSWORD_HASH`. Use **Sign out** in the top bar to end the session. All API requests other than sign-in, sign-out, session probe and health require the authenticated session cookie; state-changing requests also require the `X-CSRF-Token` header, which the bundled frontend sends automatically. API clients should first call `GET /api/auth/session` to receive the CSRF cookie.

The database (`cleardue.db` in the project root) and uploaded files (`uploads/`) are created automatically. In development, five synthetic example cases are inserted only when the database is first created and `APP_SEED_DEMO_DATA` is not disabled. Production never auto-seeds demo data (`APP_SEED_DEMO_DATA` is ignored in production), so an empty production database stays empty until an operator creates records. Existing SQLite databases receive a small additive migration for document-extraction metadata at startup.

### Enable Gemini document extraction

1. From the project root (the folder containing `.env.example`), copy `.env.example` to `.env`.
2. Add your own `GEMINI_API_KEY` to `.env`. Leave `GEMINI_MODEL=gemini-3.8-flash` unless you need to use another model available to your account.
3. Restart the backend.
4. Attach a supporting document, choose its document type, and click **Extract with Gemini**.
5. Review the extracted values against the original file, then click **Apply extracted fields**.

For a safe first test, use the three synthetic files in `sample_documents/`: upload each one to the Acme demo case using its matching document type (Invoice, Purchase order, Delivery proof). The invoice and PO intentionally differ by ₹20,000 while their quantities match.

PDFs are uploaded to the Gemini Files API for extraction and ClearDue attempts to delete the temporary remote file after processing. Images are sent as inline content; text and office documents are parsed locally and their extracted text is sent to Gemini. Extraction is never triggered automatically. Do not use real customer, bank, tax or identity documents in this prototype.

## Run tests

From the `backend` directory:

```bash
pytest -q
```

## Backup and restore

### Local SQLite (development/local mode)

Create a consistent timestamped backup (SQLite online backup API + uploads copy) from the `backend` folder:

```powershell
python scripts/backup_cleardue.py
```

Optional custom output location:

```powershell
python scripts/backup_cleardue.py --output-dir ../backups
```

The backup folder contains `cleardue.db`, `uploads/`, and a `manifest.json`. The script verifies the copied database with `PRAGMA integrity_check` before finishing. It does not modify the live database or uploads and does not copy `.env` secrets.

Local restore (manual, deliberate only):

1. Stop the running ClearDue process.
2. Copy the current `cleardue.db` and `uploads/` to a safe location (do not overwrite your only copy).
3. Replace `cleardue.db` with the backup `cleardue.db`.
4. Replace the `uploads/` folder contents with the backup `uploads/` contents.
5. Start the app and confirm `GET /api/health` returns `200` and `GET /api/ready` returns `200`.

Do not run restore automatically. Do not restore into a running database.

### Supabase / PostgreSQL (production mode)

`backend/scripts/backup_cleardue.py` is **SQLite-only** and will refuse to run when `DATABASE_URL` points to PostgreSQL.

For Render + Supabase Free (hackathon demo) use manual exports:

- **PostgreSQL data:** export with `pg_dump` from a trusted machine/environment that has the Supabase session-pooler/direct connection string. Store exports securely; they contain financial demo data.
- **Supabase Storage documents:** export objects from the private `cleardue-documents` bucket using Supabase dashboard/tools or an authenticated server-side script. Keep exports private.
- **Secrets:** never back up `.env` values into public locations.

Limitation: Supabase Free does **not** include Pro-plan automatic daily backups/PITR. Manual exports are the operator's responsibility for this demo environment.

## Reconciliation rules

1. Invoice amount and PO amount differ by more than ₹1.00 → flag for review. Enter both amounts on the same tax basis (both tax-inclusive or both tax-exclusive).
2. Invoiced quantity exceeds ordered quantity → flag for review.
3. Delivered quantity is absent → flag as missing evidence.
4. Invoiced quantity exceeds recorded delivered quantity → flag for review.
5. Outstanding = max(invoice amount − amount received, 0).
6. A case is marked paid only when the recorded balance is within ₹1.00. Overdue status is applied only when there is an outstanding balance, the due date has passed and no review issue is recorded.

The ₹1.00 and quantity tolerances are initial implementation defaults, not accounting or contractual standards. They need confirmation against real workflows.

## Important security note

This is a local hackathon prototype, not a production finance system. A single-operator session login and CSRF protection are implemented, but there are no per-user accounts or tenant isolation, no server-side session store, and no malware scanning. Do not upload real customer, bank, tax or identity documents. File retention, audit attribution, horizontal scaling and deployment hardening need further engineering before real business use.
