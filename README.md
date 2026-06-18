# EDC Recovery v2

A stateless, event-driven vehicle recovery pipeline that automates the full termination-to-recovery workflow across three sequential daily jobs,running as AWS ECS tasks triggered by EventBridge.

---

## Overview

EDC Recovery v2 is a complete rewrite of `service-recovery-edc`. It eliminates the persistent Flask server, SQS queues, and EC2 workers in favour of a clean, **container-per-job batch architecture** on AWS Fargate.

```
service-recovery-edc (original)        edc-recovery-v2 (new)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━        ━━━━━━━━━━━━━━━━━━━━━━
Flask HTTP server (always-on)          No HTTP interface
SQS queues (5 queues)          →       EventBridge scheduled rules
EC2 Workers (multiprocessing)          ECS Fargate tasks (per job)
CodeDeploy CI/CD                       Container image + ECS
~10,000 lines (with legacy)            ~2,000 lines (clean slate)
```

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                  AWS EventBridge (Daily Cron)                │
│                                                             │
│   08:00 SAST ──► JOB=1    09:00 SAST ──► JOB=2    10:00 SAST ──► JOB=3  │
└────────┬───────────────────────┬──────────────────────┬─────┘
         │                       │                      │
         ▼                       ▼                      ▼
┌─────────────────┐   ┌─────────────────┐   ┌──────────────────┐
│  ECS Task       │   │  ECS Task       │   │  ECS Task        │
│  Job 1          │   │  Job 2          │   │  Job 3           │
│  Account Intake │   │  Outsource      │   │  In Bond         │
└────────┬────────┘   └────────┬────────┘   └────────┬─────────┘
         │                     │                     │
         ▼                     ▼                     ▼
┌─────────────────────────────────────────────────────────────┐
│                     External Systems                         │
│                                                             │
│  ┌───────────┐  ┌────────────┐  ┌──────────┐  ┌─────────┐  │
│  │ Snowflake │  │ Swordfish  │  │ Mobalyz  │  │   AWS   │  │
│  │ (state)   │  │  (accounts)│  │(recovery)│  │S3 / SES │  │
│  └───────────┘  └────────────┘  └──────────┘  └─────────┘  │
│  ┌────────────────────┐  ┌──────────────────────────────┐   │
│  │  LendFusion        │  │  Slack (#recoveries-updates) │   │
│  │  (contracts + S3)  │  └──────────────────────────────┘   │
│  └────────────────────┘                                     │
└─────────────────────────────────────────────────────────────┘
```

---

## Three-Phase Workflow

### Job 1 — Account Intake (`08:00 SAST`)

Reads overdue accounts from Snowflake, validates them against live Swordfish data, sends termination letters via SES, and writes each validated account into the `TERMINATION_ACCOUNTS` state table.

```
Snowflake                Swordfish              SES / State
TERMINATION_QUEUE        (live validation)
      │                        │                     │
      ▼                        ▼                     ▼
 SELECT overdue ──► get_account() ──► valid? ──► send_termination_email()
 accounts              no PTP?                       │
                       no payment?                   ▼
                       DPD ≥ threshold?        upsert CANDIDATE
                                                     │
                                                     ▼
                                              to_notification_sent()
```

**Validation criteria:**
- Days Past Due (DPD) ≥ `TERMINATION_MIN_DPD` (env var)
- No active Promise-to-Pay (PTP) arrangement
- No payment received since last statement
- Account substatus is not excluded

---

### Job 2 — Outsource (`09:00 SAST`)

Picks up `NOTIFICATION_SENT` accounts where the 2-day notification window has elapsed. Reassembles a 6-document pack and submits the case to Mobalyz.

```
Snowflake                 DocBuilder                  Mobalyz / Swordfish
NOTIFICATION_SENT         (6-document pack)
      │                        │                            │
      ▼                        ▼                            ▼
 SELECT accounts ──► re-validate ──► build_pack() ──► POST /submit-vehicles
 (2-day window)       (Swordfish)         │               POST /submit-documents
                                          │               POST /api/outsource/
                          ┌───────────────┴────────────────┐
                          │       Document Assembly         │
                          │  1. Contract PDF (LendFusion)   │
                          │  2. NaTIS certificate           │
                          │  3. Client ID (OCR-extracted)   │
                          │  4. Power of Attorney (POA)     │
                          │  5. Account statement           │
                          │  6. Termination letter (PDF)    │
                          └─────────────────────────────────┘
```

**ID Document Extraction (OCR):**

```
Combined PDF (LendFusion S3)
        │
        ▼
  pdfplumber: render pages to images
        │
        ▼
  pytesseract (eng+afr): OCR each page
  ┌─── 4 rotation angles tried (0°, 90°, 180°, 270°) ───┐
  │    Matches "South Africa" / ID number patterns        │
  └───────────────────────────────────────────────────────┘
        │
        ▼
  ID pages extracted → combined into single PDF
```

---

### Job 3 — In Bond (`10:00 SAST`)

Monitors an S3 drop zone for agent-uploaded In Bond confirmation PDFs. For each file found, transitions the account to `VEHICLE_SECURED` and updates Swordfish.

```
S3 Drop Zone (pending/)             Swordfish              Snowflake
        │                               │                      │
        ▼                               ▼                      ▼
 list_objects() ──► match contract ──► set DEF_SEC ──► to_vehicle_secured()
 {CONTRACT}_*.pdf     number            substatus
                          │
                          ▼
                   register PDF as
                   account file
                          │
                          ▼
                 S3: pending/ → processed/
```

---

## Account State Machine

Accounts progress through well-defined states persisted in Snowflake. Invalid transitions are rejected at the database level.

```
                    ┌─────────────┐
                    │  CANDIDATE  │ ◄── Initial state on intake
                    └──────┬──────┘
                           │ termination email sent
                           ▼
                ┌──────────────────────┐
                │  NOTIFICATION_SENT   │
                └──────────┬───────────┘
                           │ 2-day window elapsed
                           │ re-validated (still eligible)
                           ▼
                    ┌────────────┐
                    │ OUTSOURCED │ ◄── Submitted to Mobalyz
                    └──────┬─────┘
                           │ In Bond PDF uploaded to S3
                           ▼
                  ┌─────────────────┐
                  │ VEHICLE_SECURED │ ◄── Agent confirmed seizure
                  └────────┬────────┘
                           │
                           ▼
                    ┌───────────┐
                    │ COMPLETED │  (terminal)
                    └───────────┘

Side exits from any pre-terminal state:
  ──► ON_HOLD     (temporary hold, can return to CANDIDATE)
  ──► REINSTATED  (client paid / PTP set)   [terminal]
  ──► ABSCONDED   (vehicle not located)      [terminal]
  ──► CANCELLED                              [terminal]
```

---

## Project Structure

```
edc-recovery-v2/
├── app/
│   ├── clients/                    # External service connectors
│   │   ├── lendfusion_client.py    # Contract & vehicle data
│   │   ├── lendfusion_docs.py      # S3 document retrieval
│   │   ├── mobalyz_client.py       # Recovery platform (OAuth2)
│   │   ├── s3_client.py            # AWS S3
│   │   ├── slack_client.py         # Slack notifications
│   │   ├── snowflake_client.py     # Snowflake data warehouse
│   │   └── swordfish_client.py     # Account management (session auth)
│   │
│   ├── jobs/                       # Three daily phases
│   │   ├── job1_account_intake.py  # 08:00 — intake & notify
│   │   ├── job2_outsource.py       # 09:00 — submit to Mobalyz
│   │   └── job3_in_bond.py         # 10:00 — vehicle secured
│   │
│   ├── models/
│   │   └── account.py              # AccountState enum + Account dataclass
│   │
│   ├── services/                   # Core business logic
│   │   ├── doc_builder.py          # 6-document pack assembly
│   │   ├── id_classifier.py        # Tesseract-based ID page extraction
│   │   ├── poa_generator.py        # Power of Attorney PDF generation
│   │   ├── state_machine.py        # Snowflake-backed state transitions
│   │   └── termination_letter.py   # HTML → PDF + SES email delivery
│   │
│   ├── utils/
│   │   ├── logging_config.py       # Structured JSON logging (CloudWatch)
│   │   └── rate_limiter.py         # API rate limiting
│   │
│   ├── config.py                   # All env var definitions
│   └── main.py                     # ECS entrypoint — routes JOB=1|2|3
│
├── tests/
│   ├── test_id_classifier.py
│   ├── debug_classifier.py
│   └── debug_images.py
│
├── Dockerfile
└── requirements.txt
```

---

## Tech Stack

| Category | Library / Service |
|----------|-------------------|
| Language | Python 3.11 (async/await throughout) |
| HTTP client | `aiohttp` |
| Data warehouse | `snowflake-connector-python` |
| PDF generation | `reportlab`, `xhtml2pdf`, `weasyprint` |
| PDF analysis | `pdfplumber`, `pypdf`, `pypdfium2` |
| OCR | `pytesseract` + Tesseract (eng + afr) |
| Image processing | `Pillow` |
| AWS | `boto3` — S3, SES, EventBridge |
| Notifications | Slack SDK |
| Logging | `python-json-logger` (structured JSON) |
| Rate limiting | `ratelimit` |
| Timezone | `pytz`, `python-dateutil` |

---

## Configuration

All configuration is read from environment variables. For local development, create a `.env` file.

### Snowflake

| Variable | Description |
|----------|-------------|
| `SF_USER` | Snowflake username |
| `SF_PASSWORD` | Snowflake password |
| `SF_ACCOUNT` | Snowflake account identifier |
| `SF_WAREHOUSE` | Compute warehouse |
| `SF_DATABASE` | Target database |
| `SF_SCHEMA` | Target schema |

### Swordfish (Account Management)

| Variable | Description |
|----------|-------------|
| `SWORDFISH_BASE_URL` | Swordfish API base URL |
| `SWORDFISH_USERNAME` | Login username |
| `SWORDFISH_PASSWORD` | Login password |
| `MOBALYZ_SWORDFISH_EDC_ID` | EDC company ID in Swordfish |
| `SWORDFISH_DEF_SEC_SUBSTATUS_ID` | Substatus ID for "Defaulting Secured" |
| `SWORDFISH_IN_BOND_FILE_CATEGORY_ID` | File category for In Bond PDFs |

### Mobalyz (Recovery Platform)

| Variable | Description |
|----------|-------------|
| `MOBALYZ_BASE_URL` | Mobalyz API base URL |
| `MOBALYZ_CLIENT_ID` | OAuth2 client ID |
| `MOBALYZ_CLIENT_SECRET` | OAuth2 client secret |
| `MOBALYZ_ACCESS_TOKEN_URL` | Token endpoint |
| `MOBALYZ_SUBSCRIPTION_KEY` | API subscription key |
| `MOBALYZ_SCOPE` | OAuth2 scope |

### LendFusion (Contract Data)

| Variable | Description |
|----------|-------------|
| `LENDFUSION_BASE_URL` | LendFusion API base URL |
| `LENDFUSION_API_KEY` | API key |
| `LENDFUSION_S3_BUCKET_NAME` | S3 bucket for LendFusion documents |

### AWS

| Variable | Description |
|----------|-------------|
| `AWS_REGION` | AWS region (e.g. `af-south-1`) |
| `AWS_ACCESS_KEY_ID` | IAM access key |
| `AWS_SECRET_ACCESS_KEY` | IAM secret key |
| `S3_BUCKET_NAME` | In Bond PDF drop zone bucket |
| `REPORTS_S3_BUCKET_NAME` | Reports/output bucket |
| `SES_SENDER_EMAIL` | From address for termination emails |
| `SES_REPLY_TO_EMAIL` | Reply-to address |

### Slack

| Variable | Description |
|----------|-------------|
| `SLACK_BOT_TOKEN` | Bot OAuth token |
| `SLACK_CHANNEL_ID` | Notification channel |

### Workflow Tuning

| Variable | Default | Description |
|----------|---------|-------------|
| `TERMINATION_MIN_DPD` | `90` | Minimum days past due for intake |
| `NOTIFICATION_WINDOW_DAYS` | `2` | Days to wait after termination letter before outsourcing |
| `BLOCK_ON_MISSING_CLIENT_ID` | `true` | Skip outsource if no ID doc found |

---

## Running Locally

```bash
# Install system dependencies (Ubuntu/Debian)
apt-get install tesseract-ocr tesseract-ocr-afr libpoppler-cpp-dev

# Install Python dependencies
pip install -r requirements.txt

# Copy and populate env file
cp .env.example .env

# Run a specific job
JOB=1 python -m app.main
JOB=2 python -m app.main
JOB=3 python -m app.main
```

---

## Docker

```bash
# Build
docker build -t edc-recovery-v2 .

# Run Job 1
docker run --env-file .env -e JOB=1 edc-recovery-v2

# Run Job 2
docker run --env-file .env -e JOB=2 edc-recovery-v2

# Run Job 3
docker run --env-file .env -e JOB=3 edc-recovery-v2
```

---

## AWS Deployment

### ECS Task Definition

The container image is deployed as a single ECS task definition. Each job is triggered via EventBridge using a **container override** on the `JOB` environment variable.

```
EventBridge Rule (cron)
  ├── 08:00 SAST → ECS RunTask (JOB=1)
  ├── 09:00 SAST → ECS RunTask (JOB=2)
  └── 10:00 SAST → ECS RunTask (JOB=3)
```

### Required IAM Permissions

```json
{
  "Effect": "Allow",
  "Action": [
    "s3:GetObject", "s3:PutObject", "s3:CopyObject", "s3:ListBucket",
    "ses:SendEmail", "ses:SendRawEmail",
    "logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"
  ]
}
```

### CloudWatch Logs

All output is structured JSON logged to CloudWatch. Each log entry includes:
- `level` — INFO / WARNING / ERROR
- `job` — 1, 2, or 3
- `contract_number` — account reference
- `message` — human-readable description
- `timestamp` — ISO 8601

---

## Comparison with Original Solution

| Aspect | edc-recovery-v2 | service-recovery-edc |
|--------|----------------|----------------------|
| Architecture | Stateless batch jobs | Flask API + SQS workers |
| Trigger | EventBridge cron | HTTP API + scheduler |
| Processing | Synchronous (per job) | Asynchronous (SQS-driven) |
| Deployment | ECS Fargate | EC2 + CodeDeploy |
| State persistence | Snowflake only | Snowflake + in-memory |
| Config | Env vars | SSM Parameter Store |
| Codebase size | ~2,000 lines | ~10,000 lines |
| HTTP endpoints | None | 14 REST endpoints |
| Queue infrastructure | None | 5 SQS queues |
| Cost profile | Pay-per-run | Always-on EC2 |
| On-demand triggers | No (EventBridge only) | Yes (API) |
| Legacy support | None (clean slate) | Full backward compat |

**When to use v2:** Fixed daily schedule, cost-sensitive, prefer operational simplicity.

**When to use original:** Need on-demand triggers, independent phase control, or API-driven workflow initiation.

---

## Document Pack (Job 2)

Each outsourced account submits exactly **6 documents** to Mobalyz:

| # | Document | Source |
|---|----------|--------|
| 1 | Instalment Sale Agreement (contract) | LendFusion S3 |
| 2 | NaTIS vehicle certificate | LendFusion S3 |
| 3 | Client ID document (extracted pages only) | LendFusion S3 → Tesseract OCR |
| 4 | Power of Attorney (EDC authorisation) | Generated (POAGenerator) |
| 5 | Account statement | Swordfish transaction history |
| 6 | Termination letter | Generated (TerminationLetterService) |

---

## Testing

```bash
# Run ID classifier tests
python -m pytest tests/test_id_classifier.py -v

# Debug classifier on a specific PDF
python tests/debug_classifier.py path/to/document.pdf

# Visualise page images from a PDF
python tests/debug_images.py path/to/document.pdf
```

---

## Logging

The service uses structured JSON logging throughout. All logs flow to stdout (captured by CloudWatch when running on ECS).

```python
from app.utils.logging_config import get_logger
logger = get_logger(__name__)
logger.info("Account outsourced", extra={"contract_number": "ABC123"})
```

Output:
```json
{
  "timestamp": "2026-05-07T08:05:12.341Z",
  "level": "INFO",
  "logger": "app.jobs.job2_outsource",
  "message": "Account outsourced",
  "contract_number": "ABC123"
}
```
