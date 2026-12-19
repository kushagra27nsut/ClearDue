# ClearDue

**Receivables reconciliation and resolution workspace**  
Built by **ByteForge** for **HackEX**.

ClearDue helps finance operators turn scattered invoice, purchase-order, delivery and payment information into reviewable receivables cases. It combines deterministic reconciliation, document intelligence and a prioritized action queue so operators can identify what needs attention and prepare a clear next step.

<p align="center">
  <a href="https://cleardue-czmr.onrender.com">Live public demo</a> ·
  <a href="https://github.com/kushagra27nsut/ClearDue">Source code</a>
</p>

> **Demo data notice:** The public workspace uses synthetic demonstration cases and sample documents. It does not expose the private operator workspace or production records. ClearDue is a hackathon prototype, not a production accounting or collections system.

## Try the demo

Open **[ClearDue — Public Demo](https://cleardue-czmr.onrender.com)**. The dashboard is available without signing in and is read-only.

The demo lets you explore:
- Receivables overview and case statuses.
- Case details, reconciliation findings and attached sample documents.
- The prioritized action queue and suggested next actions.
- Example follow-up email drafts, generated for review rather than sent.

The private operator workspace is available through **Operator Login** and requires the configured operator credentials. No public registration is provided.

## The problem

B2B payment follow-up often involves comparing several records that live in different places: an invoice, a purchase order, delivery evidence and payment updates. Differences can be missed, follow-ups become manual, and finance teams spend time deciding which case to handle next.

ClearDue brings those records into one case and makes the reconciliation logic visible. It helps answer:

1. What is still outstanding?
2. Which figures or supporting records do not match?
3. Which receivable should be reviewed first?
4. What is a useful next action, and how could the buyer be contacted?

## What is implemented

| Capability | What it does |
|---|---|
| Receivables dashboard | Summarizes outstanding, overdue, paid and review cases. |
| Case management | Records buyer, invoice, PO, delivery, payment and due-date information. |
| Deterministic reconciliation | Checks invoice vs. PO amounts, invoiced vs. ordered quantities, delivery evidence and outstanding balance. |
| Explainable prioritization | Builds an action queue from explicit case signals and score breakdowns, rather than an opaque AI-generated score. |
| Document management | Attaches supporting documents to a case and allows operators to download them. |
| Gemini document extraction | Extracts candidate fields from supported documents for operator review. |
| Human-reviewed application | Lets the operator review extracted values before applying them to a case and rerunning reconciliation. |
| Follow-up drafting | Generates an editable follow-up email draft based on case details and findings. ClearDue does not send the email. |
| Activity history | Records case-related operational actions. |
| Public demo | Serves a separate synthetic, read-only workspace for visitors and judges. |

### Document extraction

Gemini-assisted extraction is optional and requires a Google AI Studio API key. Supported inputs include PDF, image, TXT, CSV, DOCX and XLSX files.

Extraction is deliberately human-in-the-loop:
1. The operator uploads a document and selects its type.
2. The operator explicitly starts extraction.
3. ClearDue presents candidate fields and extraction results.
4. The operator checks those values against the source document.
5. Only after review can the operator apply fields to the case.

Model output is not silently written into receivable records. Extraction is not guaranteed to be accurate.

## How it works

```text
Invoice / PO / Delivery / Payment information
                    |
                    v
             Receivable case
                    |
                    v
        Deterministic reconciliation
                    |
          +---------+---------+
          |                   |
          v                   v
    Review findings      Outstanding balance
          |                   |
          +---------+---------+
                    |
                    v
       Explainable action queue
                    |
                    v
       Human-reviewed next action
                    |
                    v
        Follow-up email draft
```

Gemini document extraction is an optional input-assistance step. Reconciliation and action prioritization use application rules, not an LLM decision.

## Tech stack

- **Backend:** Python, FastAPI, SQLAlchemy, Pydantic
- **Database:** SQLite for local development; PostgreSQL supported for deployment
- **Document storage:** Local filesystem or Supabase Storage
- **Document intelligence:** Google Gemini via the Google GenAI SDK
- **Frontend:** HTML, CSS and vanilla JavaScript
- **Testing:** pytest and HTTPX

## Repository structure

```text
ClearDue/
├── backend/
│   ├── app/
│   │   ├── services/       # Reconciliation, prioritization, extraction, storage
│   │   ├── static/         # Browser application and login UI
│   │   ├── auth.py         # Session, CSRF and request security
│   │   ├── demo_data.py    # Synthetic public-demo dataset
│   │   ├── main.py         # FastAPI routes and application setup
│   │   ├── models.py       # SQLAlchemy models
│   │   └── schemas.py      # API schemas
│   ├── scripts/            # Auth configuration and backup utilities
│   ├── tests/
│   └── requirements.txt
├── sample_documents/       # Synthetic sample documents for the demo
├── .env.example
└── README.md
```

## Run locally

### Requirements

- Python 3.11 or newer
- Git
- Optional: a Gemini API key for document extraction

### 1. Clone the repository

```bash
git clone https://github.com/kushagra27nsut/ClearDue.git
cd ClearDue
```

### 2. Create and activate a virtual environment

**Windows PowerShell**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux**
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
python -m pip install -r requirements.txt
```

### 4. Configure operator authentication

The application requires a single operator account, including in local development. From the `backend` directory, run:

```bash
python scripts/generate_auth_config.py
```

Follow the prompts. The script prints the values for `APP_USERNAME`, `APP_PASSWORD_HASH` and `APP_SESSION_SECRET`. Add those values to a `.env` file in the **repository root** (the parent of `backend`). Do not commit or share these values.

Start with `APP_ENV=development`. Production mode requires stronger secrets and HTTPS.

### 5. Start the server

From the `backend` directory:

```bash
python -m uvicorn app.main:app --reload --port 8010
```

Open **http://127.0.0.1:8010**.

Useful local endpoints:
- App / public demo: `http://127.0.0.1:8010/`
- Operator sign-in: `http://127.0.0.1:8010/login`
- API documentation (development only): `http://127.0.0.1:8010/docs`
- Liveness: `http://127.0.0.1:8010/api/health`
- Database readiness: `http://127.0.0.1:8010/api/ready`

By default, local development uses SQLite (`cleardue.db` in the repository root) and local document storage (`uploads/`). Synthetic operator sample cases are seeded only when the local database is first created and demo seeding is enabled. The public demo uses a separate in-code synthetic dataset and does not read or write operator database records.

## Optional integrations

### Gemini document extraction

1. Create an API key in [Google AI Studio](https://aistudio.google.com/).
2. Add `GEMINI_API_KEY` to the repository-root `.env` file.
3. Optionally set `GEMINI_MODEL` to a model available to your account.
4. Restart the backend.
5. Upload a sample document, choose its document type and explicitly select **Extract with Gemini**.

The repository includes synthetic examples in `sample_documents/`. Do not upload real customer, bank, tax or identity documents to this prototype.

### PostgreSQL and Supabase Storage

For a hosted deployment, the application supports PostgreSQL through `DATABASE_URL` and Supabase Storage for uploaded documents.

Configure these server-side environment variables in your deployment environment:

- `DATABASE_URL` — PostgreSQL connection URI (the application normalizes it for psycopg and requires SSL for remote PostgreSQL connections by default).
- `STORAGE_BACKEND=supabase`
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `SUPABASE_BUCKET` — defaults to `cleardue-documents`

Keep the Supabase service-role key on the backend only. Never put it in frontend code, commit it to Git, or paste it into issue reports.

For local development, leave `STORAGE_BACKEND` unset (or set it to `local`) to use filesystem storage. See [`.env.example`](.env.example) for configuration notes.

## Run tests

From the `backend` directory with the virtual environment activated:

```bash
pytest -q
```

## Public demo API

The public demo endpoints are read-only and return synthetic data only:

| Endpoint | Purpose |
|---|---|
| `GET /api/demo/meta` | Demo reference date and timezone |
| `GET /api/demo/cases` | Synthetic receivables cases |
| `GET /api/demo/cases/{id}` | Synthetic case details |
| `GET /api/demo/action-queue` | Prioritized demo actions |
| `GET /api/demo/cases/{id}/draft` | Example follow-up draft |
| `GET /api/demo/documents/{id}/download` | Whitelisted sample-document download |

The demo API accepts only GET and HEAD requests. Other operator APIs require authentication; state-changing requests additionally require CSRF protection.

## Reconciliation rules

The current implementation uses explicit rules, including:

1. Invoice amount and PO amount differ by more than ₹1.00 → flag for review.
2. Invoiced quantity exceeds ordered quantity → flag for review.
3. Delivery quantity is missing → flag missing evidence.
4. Invoiced quantity exceeds recorded delivered quantity → flag for review.
5. Outstanding balance = `max(invoice amount − amount received, 0)`.
6. A case is marked paid when the recorded balance is within ₹1.00.
7. Overdue status requires an outstanding balance, a passed due date and no review issue.

The ₹1.00 tolerance and quantity comparisons are implementation defaults, not accounting, tax or contractual standards. Quantities must use the same unit of measure to be meaningfully compared. Invoice and PO amounts should use the same tax basis.

## Current limitations

ClearDue is an MVP. It does not currently provide:

- Automatic background document extraction.
- Guaranteed extraction accuracy or automatic acceptance of extracted fields.
- Email sending, mailbox ingestion, accounting-system integrations or bank/payment verification.
- Multi-tenant isolation, individual user accounts or role-based permissions.
- Malware scanning or a full enterprise document-retention workflow.
- GST/tax compliance determinations or legal conclusions about payment obligations.

The single-operator sign-in, signed session cookie and CSRF protection are safeguards for this prototype; they are not a substitute for a full production security review. Do not use this deployment to process real customer financial or identity documents.

## Team

**ByteForge** — HackEX

- [Kushagra Sharma](https://github.com/kushagra27nsut)

---

If you are exploring the project, start with the **[live public demo](https://cleardue-czmr.onrender.com)**, then browse the implementation in `backend/app/services/`.
