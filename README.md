# Azure Fee Management System

A cloud-based student fee management system built on Azure's free tier. Students look up their own fee status, administrators view and update any student's record, and a daily Durable Functions workflow emails reminders for overdue fees.

> **Status:** about 88% of the auditable requirements are verified (final audit, 2026-12-05). Open items: the **demo video is not recorded**, **reminder inbox delivery and the scheduled timer run are unconfirmed**, and a **SQL firewall limitation is mitigated, not solved**. See [Known limitations](#16-known-limitations).

## Contents
1. [Problem statement](#1-problem-statement) · 2. [Objectives](#2-objectives) · 3. [Features](#3-features) · 4. [Tech stack](#4-tech-stack) · 5. [Architecture](#5-architecture-overview) · 6. [Repository structure](#6-repository-structure) · 7. [Database](#7-database-schema-summary) · 8. [API](#8-api-summary) · 9. [Security](#9-security-overview) · 10. [Reminders](#10-reminder-workflow) · 11. [Local setup](#11-local-setup) · 12. [Testing, seed and load test](#12-testing-seed-and-load-test) · 13. [Configuration](#13-configuration-and-secrets) · 14. [Documentation](#14-documentation) · 15. [Academic context](#15-academic-context) · 16. [Limitations](#16-known-limitations) · 17. [Future improvements](#17-future-improvements) · 18. [Glossary](#18-glossary)

---

## 1. Problem statement
Fee tracking is often done by hand in spreadsheets. Students cannot check their own balance, administrators cannot update records safely, and overdue reminders are sent manually. This project replaces that with a small cloud service that stays within Azure's free allowances (target cost: zero).

## 2. Objectives
Taken from the course assignment:
- Store at least 5,000 student fee records in Azure SQL.
- Let a student retrieve their own payment status through an API.
- Let an administrator view and update fee records.
- Protect the API with Entra ID roles and an APIM subscription key, with rate limiting.
- Send automated reminders for overdue fees (Durable Functions).
- Monitor the system with Application Insights.
- Document the architecture and deployment, and record a demo.

## 3. Features
- Student lookup of own fee, balance, due date and status (`Paid`, `Partially Paid`, `Overdue`).
- Administrator lookup of any student and update of `PaidAmount` and `DueDate`, with validation and optimistic concurrency.
- Entra ID sign-in with `Student` and `Administrator` roles; the student is identified from the token, never from the request.
- API Management gateway with a subscription key and a rate limit of 20 calls per 60 seconds.
- Daily reminder workflow with idempotency (one reminder per student per due date), retries and a safe test mode.
- Application Insights telemetry.
- 5,000-record seed tool and a bounded, read-only load-test tool.

## 4. Tech stack
| Area | Technology |
|---|---|
| Compute | Azure Functions, Python 3.12, v2 programming model, Linux Consumption plan |
| Gateway | Azure API Management, Consumption tier |
| Database | Azure SQL Database, serverless, free offer (AutoPause) |
| Identity | Microsoft Entra ID (OAuth 2.0 / OIDC, v2 tokens, app roles) |
| Workflow | Durable Functions (timer, orchestrator, activities) |
| Email | SendGrid over SMTP (STARTTLS, port 587) |
| Monitoring | Application Insights with a Log Analytics workspace |
| Libraries | `azure-functions`, `azure-functions-durable`, `PyJWT[crypto]`, `pyodbc`; tests with `pytest` |
| Region | `centralindia` |

## 5. Architecture overview
```mermaid
flowchart LR
    C[Client] -->|subscription key + Bearer token| A[API Management]
    A --> F[Function App]
    F --> S[(Azure SQL)]
    F -.validates token.-> E[Entra ID]
    T[Daily timer] --> F
    F -->|SMTP| G[SendGrid]
    F -.telemetry.-> I[Application Insights]
```
Full diagrams (resources, lookup, update, authentication, reminders, error handling) and design decisions: **[docs/architecture.md](docs/architecture.md)**. Deployed resources are in `rg-feemgmt`. The full resource inventory is in the [deployment guide](docs/deployment-guide.md#3-azure-resource-inventory).

## 6. Repository structure
```text
README.md                         this file
db/
  schema.sql                      tables, constraints, indexes
  seed.sql                        24 fictional students + 3 administrators
  verify_student_count.sql        read-only check of the 5,000-row seed
api/
  function_app.py                 HTTP routes
  reminder_functions.py           timer, orchestrator, activities
  fee_api/                        auth, handlers, repository, reminders, status, validation, config
  tests/                          offline unit tests
  tools/                          sign-in checks, admin update, seed and load-test tools (not deployed)
  host.json, requirements*.txt    host config and dependencies
  local.settings.example.json     template of settings (placeholders only)
docs/
  architecture.md, deployment-guide.md
```

## 7. Database schema summary
Three tables (full ER diagram and constraints in [architecture.md section 5](docs/architecture.md#5-database-architecture)):

| Table | Purpose | Key columns |
|---|---|---|
| `Students` | Fee records | `StudentID` (PK), `Name`, `Course`, `TotalFee`, `PaidAmount`, `DueDate`, `Email`, `EntraObjectId` |
| `Administrators` | Administrator records (not used for authorization) | `AdminID` (PK), `Name`, `Role`, `EntraObjectId` |
| `ReminderLog` | One row per reminder, prevents duplicates | `ReminderID` (PK), `StudentID` (FK), `DueDateSnapshot`, `Status`, `SentAt`; `UNIQUE(StudentID, DueDateSnapshot)` |

Fee status is computed when a request is made (India date), not stored. The live database holds **5,000 students** (verified 2026-12-05).

## 8. API summary
Base URL: `https://apim-feemgmt-dwbvgl.azure-api.net/fee/`. Every call needs the headers `Ocp-Apim-Subscription-Key` and `Authorization: Bearer <token>`.

| Method and route | Role | Purpose |
|---|---|---|
| `GET /students/me/fee` | Student | Own fee record |
| `GET /students/{studentId}/fee` | Administrator | Any student's record |
| `PATCH /students/{studentId}/fee` | Administrator | Update `PaidAmount` and/or `DueDate` |

Responses contain `studentId`, `name`, `course`, `totalFee`, `paidAmount`, `balance`, `dueDate`, `status`, `asOf` (never the email or Entra ID). Status codes: 200, 400, 401, 403, 404, 409, 429, 503, 500. Examples and validation rules: [architecture.md section 6](docs/architecture.md#6-api-architecture).

## 9. Security overview
- Tokens are validated in the Function code (RS256 only; issuer, audience, expiry, scope `access_as_user`). **Roles and the student's identity come only from the token.**
- The APIM subscription key identifies the client application; it is not user authentication.
- SQL access uses parameterized queries and an encrypted connection; no secrets are stored in the repository.
- **Known weaknesses:** the Function URL is publicly reachable and bypasses APIM (token checks still apply); the SQL firewall includes the broad "Allow Azure services" rule as a workaround; no managed identity is used (SQL authentication with a connection string). Details: [architecture.md section 7](docs/architecture.md#7-security-architecture).

## 10. Reminder workflow
A timer runs daily at 03:30 UTC (09:00 India time). It finds overdue students with an email address and no earlier reminder for that due date, sends one email each through SendGrid, and records `Sent` or `Failed` in `ReminderLog`. Activities retry three times. For safety the live configuration sends **at most one email per run, to a single test inbox**.

**Evidence state:** manual runs completed and two `ReminderLog` rows are `Sent`. **Inbox delivery and an actual scheduled run have not been confirmed.** Procedure: [deployment guide section 9](docs/deployment-guide.md#9-reminder-workflow-setup-and-testing).

## 11. Local setup
Requirements: Windows PowerShell, **Python 3.12**, Node.js, and (for real database access) ODBC Driver 18 for SQL Server. From the `api` folder:
```powershell
& "C:\Users\<you>\AppData\Local\Programs\Python\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm install                                  # local Azure Functions Core Tools
Copy-Item local.settings.example.json local.settings.json   # then fill in your own values
```
More detail, including Azure deployment: **[docs/deployment-guide.md](docs/deployment-guide.md)**.

## 12. Testing, seed and load test

### Offline tests
```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
Last confirmed result: **430 passed, 1 skipped**. These tests use fakes and do not touch Azure.

### Seed 5,000 students and verify
The seed tool is a dry run by default. From `api`:
```powershell
.\.venv\Scripts\python.exe tools\seed_scale_students.py --assume-existing 24      # offline plan, no database
.\.venv\Scripts\python.exe tools\seed_scale_students.py --secrets <file> --verify # read-only check
```
`--execute` **writes** to the database (insert-only, idempotent, fictional `example.com` data). Read [deployment guide section 5.3](docs/deployment-guide.md#53-the-5000-record-seed-tool) before using it. The seed was run once on 2026-12-05: 24 -> 5,000 rows, no duplicates, original rows unchanged.

### Load test (read-only, bounded)
`tools\load_test_readonly.py` sends sequential GET requests through APIM only (`--plan` prints the plan offline).

| Result (2026-12-05) | Value |
|---|---|
| Requests | 30 sequential, 30 x HTTP 200, 0 errors, 0 x 429, all data correct |
| Latency, all 30 | avg 809 ms, median 445 ms, p95 796 ms, max 11,243 ms |
| Latency, excluding the first (cold start) | avg 449 ms, median 442 ms, p95 647 ms, max 796 ms |

**What this does not prove:** concurrent-user capacity, behaviour under stress, write performance, or reminder-query speed on 5,000 rows. The APIM limit of 20 calls per minute rules out a larger test.

## 13. Configuration and secrets
Settings live in `api/local.settings.json` locally (git-ignored) and in Function App **app settings** in Azure. The full table (name, purpose, required, format, placeholder, restart behaviour) is in [deployment guide section 8](docs/deployment-guide.md#8-configuration-reference). Rules:
- Never commit or share `local.settings.json`, `.secrets/` or `api/.secrets/`; do not include them in a submission archive.
- Never paste keys, tokens or connection strings into chat or documents. Placeholders look like `<this>`.
- If a secret is exposed, rotate it.

## 14. Documentation
| Document | Content |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Design, 7 diagrams, database, API, security, trade-offs |
| [docs/deployment-guide.md](docs/deployment-guide.md) | Setup, deployment, configuration, testing evidence, troubleshooting, cleanup |

## 15. Academic context
This is an assessed Azure assignment; the requirements and their status are summarised in [architecture.md section 1.5](docs/architecture.md#15-assignment-requirements-and-their-status). The demo video required by the assignment is **not yet recorded**.

## 16. Known limitations
- Demo video not recorded.
- Reminder inbox delivery and the scheduled timer run are unconfirmed; one manual run on 2026-12-05 05:52 UTC is undocumented.
- Linux Consumption connects to SQL from addresses outside its documented list; mitigated with many single-IP rules plus "Allow Azure services", not solved.
- The direct Function URL bypasses APIM; the rate limit is global (20 per 60 s), not per user.
- Only one student (S010) is linked to an Entra identity; the `Administrators` table is not used for authorization.
- No infrastructure-as-code, APIM policy file or Entra setup script is kept in the repository.
- Secret rotation housekeeping (Storage key) is pending; secrets are never stored in the repository.
- The load test is small and sequential. Efficiency of the reminder query at 5,000 rows is not measured.
- Mermaid diagrams were reviewed by eye but not render-tested with tooling.

## 17. Future improvements
Managed identity and Key Vault; infrastructure-as-code; a fixed outbound address or VNet integration to remove the broad firewall rule; APIM `validate-jwt` and per-user limits on a tier that supports them; student-to-identity mapping for all students; email delivery tracking; a larger load test in a non-free environment; end-to-end automated tests.

## 18. Glossary
| Term | Meaning here |
|---|---|
| Azure Functions | Serverless compute that runs the API and the reminder workflow |
| Azure SQL Database | The managed relational database holding the fee data |
| API Management (APIM) | The gateway in front of the Function App; enforces the subscription key and rate limit |
| Entra ID | Microsoft's identity service that signs users in and issues tokens |
| Durable Functions | Functions extension for reliable multi-step workflows with retries; used for reminders |
| APIM subscription key | A key sent in `Ocp-Apim-Subscription-Key` that identifies the client app; not user authentication |
| RBAC | Role-based access control: here, the `Student` and `Administrator` roles in the token decide what a caller may do |
| Application Insights | Azure monitoring for requests, errors and traces |
| Cold start | Delay on the first request after the serverless app or database has been idle (about 11 s in the load test) |
| Idempotency | Repeating an action has no extra effect; the reminder log and seed tool both rely on it |
| Rate limiting | Capping calls per time window (20 per 60 s at APIM) |

---
*Academic project. All student data in the repository is fictional (`example.com` addresses). Not intended for production use.*
