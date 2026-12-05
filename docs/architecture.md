# Solution Architecture - Azure Fee Management System

**Related documents:** [README](../README.md) · [Deployment guide](deployment-guide.md)

---

## 1. Document overview

### 1.1 Purpose
This document explains how the Azure Fee Management System is designed: which Azure services it uses, why they were chosen, how data flows between them, how it is secured, and what has and has not been proven by testing.

### 1.2 Scope
It describes the system **as implemented and deployed** in the project (resource group `rg-feemgmt`, region `centralindia`). Proposed improvements are listed separately in [section 11](#11-limitations-and-future-improvements) and are never described as built.

### 1.3 Audience
Assessors and technical reviewers, and the student author who needs to explain every component in an interview. Azure terms are explained when they first appear.

### 1.4 Objectives (from the assignment)
1. Automate fee notifications.
2. Provide a secure API for managing and querying fees.
3. Allow role-based access for students and administrators.

### 1.5 Assignment requirements and their status
Status labels follow the final compliance audit. **VERIFIED** means it was checked against the live Azure deployment, not only in code or documents.

| Requirement (from the course assignment) | How it is met | Status |
|---|---|---|
| Azure SQL Database with `Students` and `Administrators`, at least 20 sample students | `db/schema.sql`, `db/seed.sql` (24 students, 3 admins), later 5,000 students | VERIFIED |
| Reminders with Logic Apps **or** Durable Functions; fetch overdue students; email via SendGrid or Outlook | Durable Functions workflow, SendGrid SMTP | VERIFIED for manual runs (email accepted by SendGrid). The **scheduled** timer firing and inbox delivery are **not yet confirmed** |
| Azure Functions for fee calculation and API logic | Python Function App, 3 HTTP functions | VERIFIED |
| Payment status API returning "Paid", "Partially Paid" or "Overdue" | `GET` endpoints | VERIFIED |
| Exposed through API Management with rate limiting and API-key authentication | APIM `fee-api`, subscription key, `rate-limit` 20 calls / 60 s | VERIFIED |
| Admin update endpoint secured with Azure AD and role-based access | `PATCH` endpoint, Entra ID role `Administrator` | VERIFIED |
| Azure AD authentication and role-based access for students and administrators | Entra ID tokens validated in the Function code | VERIFIED |
| Application Insights monitoring; retry policies if Logic Apps/Service Bus are used | Application Insights; Durable Functions retry policy (neither Logic Apps nor Service Bus is used) | VERIFIED |
| At least 5,000 student records handled efficiently | 5,000 rows verified; indexed queries; 30-request sequential API test | **PARTIALLY COMPLETE**: capacity verified, efficiency evidence limited (see section 9) |
| Submission: code, architecture with diagrams, deployment guide | Repository and `docs/` | Mostly complete; some setup steps (APIM policy, Entra ID, resource creation) exist only as documentation, not scripts |
| Submission: recorded 5-10 minute demo | Demo plan kept outside this repository | **NOT COMPLETE**: the video has not been recorded |

---

## 2. System overview

### 2.1 What the system does
Students sign in and see their own fee details and payment status. Administrators look up any student and update the paid amount or due date. Once a day, an automated workflow finds students whose fees are overdue and emails them a reminder.

### 2.2 Users
| User | Entra ID role | Can do |
|---|---|---|
| Student | `Student` | Read **their own** fee record (`GET /students/me/fee`) |
| Administrator | `Administrator` | Read any student's record; update `PaidAmount` and/or `DueDate` |
| Timer (system) | not a person | Starts the reminder workflow once a day |

### 2.3 Key capabilities
- Fee status calculated on the server from the database values (never trusted from the client).
- Sign-in through Microsoft Entra ID; the role comes from the signed token.
- A front-door gateway (API Management) requiring a subscription key and limiting call rates.
- Reminder emails with built-in duplicate prevention and retries.
- Monitoring through Application Insights.

### 2.4 Assumptions and constraints
- **Free Trial subscription with the spending limit On.** No upgrade and no Pay-As-You-Go. Free offers are used where possible (Azure SQL free database with AutoPause, Consumption plans).
- All students in the database are **fictional**. Seed email addresses use the reserved domain `example.com`.
- Fee status uses the **India date** (UTC+05:30).
- Reminders are currently configured as a **demonstration**: one student per run and all emails redirected to one test inbox (section 8).
- Entra ID sign-in is demonstrated with two test users (one student, one administrator). Only one student user is linked to a database row (sample student S010).

---

## 3. Architecture diagrams

### 3.1 High-level system architecture
```mermaid
flowchart LR
    S["Student<br/>(role: Student)"]
    A["Administrator<br/>(role: Administrator)"]
    ENTRA["Microsoft Entra ID<br/>sign-in, tokens, roles"]
    APIM["API Management<br/>subscription key<br/>rate limit 20 per 60 s"]
    FUNC["Azure Function App<br/>HTTP API + reminder workflow<br/>checks token and role"]
    SQL[("Azure SQL Database<br/>Students, Administrators,<br/>ReminderLog")]
    SG["SendGrid<br/>email delivery"]
    MAIL["Test inbox<br/>(demo redirect)"]
    AI["Application Insights<br/>monitoring"]

    S -- "1 sign in" --> ENTRA
    A -- "1 sign in" --> ENTRA
    ENTRA -- "2 access token" --> S
    ENTRA -- "2 access token" --> A
    S -- "3 request + token + key" --> APIM
    A -- "3 request + token + key" --> APIM
    APIM -- "4 forwards request" --> FUNC
    FUNC -- "5 reads or updates" --> SQL
    FUNC -. "public signing keys" .-> ENTRA
    FUNC -- "daily reminder emails" --> SG
    SG --> MAIL
    FUNC -. "logs and telemetry" .-> AI
```
*How to read it:* people get a token from Entra ID, then call API Management with the token and a subscription key. API Management forwards to the Function App, which validates the token, applies the role rules and talks to the database. The Function App also sends reminder emails and telemetry.

### 3.2 Azure resource architecture
```mermaid
flowchart TB
    subgraph RG["Resource group rg-feemgmt - region centralindia"]
        APIM["API Management<br/>apim-feemgmt-dwbvgl<br/>Consumption tier"]
        subgraph FA["Function App func-feemgmt-dwbvgl - Linux Consumption, Python 3.12, HTTPS only"]
            HTTP["HTTP functions<br/>get_my_fee<br/>get_student_fee<br/>update_student_fee"]
            subgraph DF["Durable Functions workflow"]
                T["reminder_timer"]
                O["reminder_orchestrator"]
                ACT1["get_overdue_students"]
                ACT2["send_reminder_activity"]
            end
        end
        ST[("Storage account<br/>stfeemgmtdwbvgl<br/>host files and Durable state")]
        SRV["SQL server<br/>sql-feemgmt-j40dqi"]
        DB[("Database db-feemgmt<br/>free offer, AutoPause")]
        AI["Application Insights<br/>appi-feemgmt"]
        LA["Log Analytics<br/>log-feemgmt"]
    end
    ENTRA["Microsoft Entra ID<br/>apps fee-management-api<br/>and fee-demo-client"]
    SG["SendGrid (external)<br/>smtp.sendgrid.net:587"]

    APIM --> HTTP
    HTTP --> DB
    T --> O --> ACT1 --> DB
    O --> ACT2
    ACT2 --> DB
    ACT2 --> SG
    DF --> ST
    SRV --- DB
    FA -. "telemetry" .-> AI --> LA
    HTTP -. "token signing keys" .-> ENTRA
```
*Dependencies:* the Function App needs the Storage account to run (and for Durable Functions state). The Function App needs the SQL firewall to allow its outbound address ([section 7.6](#76-sql-access-and-firewall)).

### 3.3 Student fee lookup flow
```mermaid
sequenceDiagram
    autonumber
    actor Student
    participant Entra as Microsoft Entra ID
    participant APIM as API Management
    participant Func as Function App
    participant SQL as Azure SQL

    Student->>Entra: Sign in (browser, Authorization Code + PKCE)
    Entra-->>Student: Access token (role Student, scope access_as_user)
    Student->>APIM: GET /fee/students/me/fee + token + subscription key
    APIM->>APIM: Check key and rate limit (429 if over limit)
    APIM->>Func: Forward request with Authorization header
    Func->>Func: Validate token (signature, issuer, audience, expiry, scope, role Student)
    Func->>SQL: SELECT where EntraObjectId = token oid
    SQL-->>Func: Student fee row
    Func->>Func: Calculate status (Paid, Partially Paid, Overdue)
    Func-->>APIM: 200 with fee details (no email, no Entra ID)
    APIM-->>Student: 200 JSON
```
The student never sends a StudentID. The Function derives identity from the token's `oid` claim (the user's unique object ID in Entra ID).

### 3.4 Administrator fee update flow
```mermaid
sequenceDiagram
    autonumber
    actor Admin as Administrator
    participant APIM as API Management
    participant Func as Function App
    participant SQL as Azure SQL

    Admin->>APIM: PATCH /fee/students/STUDENT_ID/fee with PaidAmount and/or DueDate
    APIM->>Func: Forward (key and rate limit already checked)
    Func->>Func: Validate token, require role Administrator
    Func->>Func: Validate StudentID and body (only PaidAmount and DueDate allowed)
    Func->>SQL: Read current record
    alt student not found
        Func-->>Admin: 404
    else PaidAmount greater than TotalFee
        Func-->>Admin: 400
    else valid
        Func->>SQL: UPDATE ... WHERE StudentID = ? AND TotalFee = ? (parameterized)
        alt no row updated (record changed meanwhile)
            Func-->>Admin: 409
        else updated
            SQL-->>Func: Updated row
            Func-->>Admin: 200 with new fee details and recalculated status
        end
    end
```
The demo tools `admin_update_demo.py` and `admin_interactive_update.py` are clients of this same endpoint; the interactive one asks for a StudentID and amount, shows the record, requires the user to type `yes`, sends one PATCH and restores the old value only on request.

### 3.5 Authentication and authorization flow
```mermaid
flowchart TD
    REQ["Incoming request"] --> KEY{"APIM: valid<br/>subscription key?"}
    KEY -- "no" --> R401A["401 from APIM"]
    KEY -- "yes" --> RATE{"Within 20 calls<br/>per 60 s?"}
    RATE -- "no" --> R429["429 from APIM"]
    RATE -- "yes" --> TOK{"Function: bearer token<br/>valid? RS256, issuer, audience,<br/>expiry, scope access_as_user"}
    TOK -- "no" --> R401B["401 unauthorized"]
    TOK -- "yes" --> ROLE{"Role in token<br/>allowed for this route?"}
    ROLE -- "no" --> R403["403 forbidden"]
    ROLE -- "yes" --> ROUTE{"Route"}
    ROUTE -- "me/fee, role Student" --> OID["Find student by token oid"]
    ROUTE -- "students/id/fee, role Administrator" --> VAL["Validate StudentID and body"]
    OID -- "no linked student" --> R403
    OID --> OK["200"]
    VAL --> OK
```
*Authentication* answers "who are you?" (the signed token). *Authorization* answers "what may you do?" (the `Student` / `Administrator` role). The APIM key only identifies the calling application; it is **not** a user login.

### 3.6 Scheduled reminder workflow
```mermaid
sequenceDiagram
    autonumber
    participant Timer as reminder_timer (03:30 UTC daily)
    participant Orch as reminder_orchestrator
    participant Q as get_overdue_students
    participant Send as send_reminder_activity
    participant SQL as Azure SQL
    participant SG as SendGrid SMTP
    participant Inbox as Recipient inbox

    Timer->>Timer: Is REMINDER_TIMER_ENABLED exactly "true"?
    alt not enabled
        Timer->>Timer: Log "no run started" and stop
    else enabled
        Timer->>Orch: Start orchestration (instance ID logged)
        Orch->>Q: Run with retry (3 attempts)
        Q->>SQL: Overdue, has email, no Pending or Sent log, TOP batch limit
        SQL-->>Q: Students
        Q-->>Orch: Student list
        loop each student, one at a time
            Orch->>Send: Run with retry (3 attempts)
            Send->>SQL: Claim ReminderLog row (Pending)
            alt already claimed or sent
                Send-->>Orch: skipped
            else claimed
                Send->>SG: Send email (STARTTLS)
                alt accepted
                    Send->>SQL: Mark row Sent with SentAt
                    Send-->>Orch: sent
                    SG-->>Inbox: Deliver (outside this system)
                else failure
                    Send->>SQL: Mark row Failed
                    Send-->>Orch: error, retried by policy
                end
            end
        end
        Orch-->>Orch: Result: found, sent, skipped, failed
    end
```
**Evidence status:** orchestrations were started by **manual** triggers and completed (for example `found 1, sent 1`). The timer has **never been observed firing on its own schedule**, and delivery to the inbox is **not independently confirmed** (the application records "Sent" when SendGrid accepts the message).

### 3.7 Error handling, retry and monitoring flow
```mermaid
flowchart LR
    subgraph API["HTTP API errors"]
        E1["Exception in a handler"] --> MAP["Mapped to a safe response<br/>400, 401, 403, 404, 409, 503, 500<br/>no stack trace to the client"]
        MAP --> LOG1["Logged server-side"]
    end
    subgraph DBR["Database connection"]
        C1["Connect to SQL"] --> TR{"Transient error?<br/>auto-pause wake-up, timeout"}
        TR -- "yes" --> W["Retry up to 4 attempts<br/>10 s apart"]
        TR -- "no, for example firewall 40615" --> FAIL["Fail immediately"]
    end
    subgraph DUR["Reminder workflow"]
        A1["Activity fails"] --> RP["Durable retry policy<br/>3 attempts, first retry after 5 s,<br/>back-off x2"]
        RP -- "still failing" --> CNT["Student counted as failed<br/>run continues with the next student"]
    end
    LOG1 --> AI["Application Insights<br/>requests, traces, exceptions"]
    FAIL --> AI
    CNT --> AI
```

---

## 4. Component descriptions

| Component (actual name) | What it is | Responsibility and why it is used | Receives | Sends | Interacts with |
|---|---|---|---|---|---|
| **Microsoft Entra ID** (apps `fee-management-api`, `fee-demo-client`) | Microsoft's cloud identity service (formerly Azure AD) | Signs users in, issues signed access tokens carrying the user's `oid` and role (`Student`/`Administrator`). Used because the assignment requires Azure AD authentication and role-based access (RBAC) | Sign-in (user + password + MFA) | Access token; public signing keys | Users, Function App |
| **API Management** (`apim-feemgmt-dwbvgl`, Consumption tier) | Managed API gateway | Public front door: requires a **subscription key** (`Ocp-Apim-Subscription-Key`) and limits calls with a `rate-limit` policy (20 per 60 s). Used because the assignment requires APIM with rate limiting and API keys. It does **not** validate the Entra token | Client request with key and token | Same request to the Function App; 401/429 itself | Clients, Function App |
| **Function App** (`func-feemgmt-dwbvgl`) | Serverless Python 3.12 app on the Linux Consumption plan, HTTPS-only | Runs all business logic: validates the token (PyJWT, RS256), enforces roles, validates input, calculates status, reads/updates SQL, and hosts the reminder workflow. Chosen because the assignment requires Azure Functions and it costs nothing when idle | HTTP requests; timer events | JSON responses; SQL queries; emails; telemetry | APIM, Entra ID (keys), SQL, SendGrid, Application Insights, Storage |
| **Azure SQL Database** (`db-feemgmt` on `sql-feemgmt-j40dqi`) | Managed relational database, General Purpose serverless, **free offer**, AutoPause | System of record for students, administrators and the reminder log. SQL gives constraints and transactions for financial data. After idle time it pauses; the first query then takes longer (code retries) | Parameterized queries | Rows | Function App only |
| **Durable Functions** (inside the Function App) | An extension that runs long, reliable workflows | `reminder_timer` starts `reminder_orchestrator`, which calls two activities, with automatic retry and stored state. Chosen over Logic Apps (the assignment allows either) to keep the logic in tested code | Timer event | Workflow results | Storage account (state), SQL, SendGrid |
| **Storage account** (`stfeemgmtdwbvgl`) | Azure Storage | Required by Functions for host files and by Durable Functions for workflow state | Workflow state | State | Function App |
| **SendGrid** (external, free plan) | Email delivery service | Receives the message over SMTP (`smtp.sendgrid.net`, port 587, STARTTLS, user `apikey`) and delivers it. A verified Single Sender is used as the From address | Email message | Delivery (outside our control) | Function App |
| **Application Insights** (`appi-feemgmt`) + **Log Analytics** (`log-feemgmt`) | Monitoring | Collect requests, traces and exceptions from the Function App so failures can be diagnosed | Telemetry | Query results in the portal | Function App |

**Managed identity** is **not** used. The Function App connects to SQL with a SQL login in an app setting (see limitations).

---

## 5. Database architecture

### 5.1 Tables and relationships
```mermaid
erDiagram
    Students ||--o{ ReminderLog : "StudentID (foreign key)"
    Students {
        varchar StudentID PK
        nvarchar Name
        nvarchar Course
        decimal TotalFee
        decimal PaidAmount
        date DueDate
        nvarchar Email
        uniqueidentifier EntraObjectId
    }
    ReminderLog {
        bigint ReminderID PK
        varchar StudentID FK
        date DueDateSnapshot
        date ReminderDate
        varchar Status
        datetime2 SentAt
    }
    Administrators {
        varchar AdminID PK
        nvarchar Name
        nvarchar Role
        uniqueidentifier EntraObjectId
    }
```
`Administrators` has no foreign-key relationship: administrator **authorization comes from the Entra ID role in the token**, and the table is not consulted by the API. `Email`, `EntraObjectId` and `ReminderLog` are additions beyond the assignment's column lists (needed for reminders and for linking a signed-in user to a student).

### 5.2 Important constraints (from `db/schema.sql`)
| Item | Rule |
|---|---|
| `Students` primary key | `StudentID` (varchar 20) |
| Fee amounts | `DECIMAL(12,2)`; `TotalFee >= 0`, `PaidAmount >= 0`, **`PaidAmount <= TotalFee`** (`CK_Students_Paid_LE_Total`) |
| Text columns | `StudentID`, `Name`, `Course` must not be blank |
| Email | NULL or a simple valid shape (no spaces, one `@`) |
| `EntraObjectId` | Unique when set (filtered unique index) so one identity maps to one student |
| `ReminderLog` | Foreign key to `Students` (no cascade delete); `Status` in `Pending`, `Sent`, `Failed`; `SentAt` set only when `Sent`; **`UNIQUE(StudentID, DueDateSnapshot)`** (`UQ_ReminderLog_Student_DueCycle`) |

### 5.3 Indexes and query considerations
- Primary-key lookups serve the API (`WHERE StudentID = ?`) and the `EntraObjectId` unique index serves `/students/me/fee`.
- `IX_Students_DueDate` (on `DueDate`, covering `TotalFee`, `PaidAmount`, `Name`, `Email`) supports the overdue query used by reminders.
- `IX_Students_Email` is a non-unique lookup index (several students may share a guardian address).
- A query plan or timing test for the overdue query at 5,000 rows has **not** been done, and that query has not run on the full table yet (the last reminder run happened before seeding).

### 5.4 Fee-status calculation (`api/fee_api/status.py`)
| Condition (evaluated in this order) | Status |
|---|---|
| `PaidAmount >= TotalFee` | **Paid** |
| otherwise, `DueDate` is before today (India date) | **Overdue** |
| otherwise (including zero paid before the due date) | **Partially Paid** |

Because the assignment does not define the edge cases, "zero paid but not yet due" is an interpretation: it is reported as Partially Paid. Status is **calculated when the API is called**; it is not stored.

### 5.5 ReminderLog behaviour
One row per student per due-date cycle (`DueDateSnapshot`). A row is created `Pending` when a reminder is claimed, set `Sent` (with `SentAt`) after the email is accepted, or `Failed` if sending fails (a `Failed` row may be claimed again). Changing a student's `DueDate` starts a new cycle. The overdue query excludes students with a `Pending` or `Sent` row. A run that crashes between claim and send leaves a `Pending` row that is not retried automatically (a known limitation).

### 5.6 Sample data, 5,000-record seed and verification
- `db/seed.sql`: 24 fictional students (`S001`-`S024`) and 3 administrators; safe to re-run (inserts only missing rows). Due dates are relative to the India date when seeded.
- `api/tools/seed_scale_students.py`: adds fictional students `SG00001`... until the table has 5,000 rows. It is **dry-run by default**, **insert-only** (`INSERT ... WHERE NOT EXISTS`, one transaction, parameterized), **idempotent** (rerunning inserts 0), never touches existing rows and never sends email. Generated emails are `sgNNNNN@example.com`. About 25% are Paid, 35% Overdue, 40% Partially Paid.
- `db/verify_student_count.sql` and `seed_scale_students.py --verify` are read-only checks.
- **Verified result (live, 2026-12-05):** before 24 students; 4,976 inserted; **5,000 total**; 0 duplicate IDs; 0 invalid amounts; no disabled or untrusted constraints; status mix Paid 1,250 / Overdue 1,754 / Partially Paid 1,996; a hash over the 24 original rows was identical before and after; `ReminderLog` and `Administrators` unchanged; a second dry-run planned 0 inserts. Re-checked later the same day: still 5,000 rows.

---

## 6. API architecture

Public base URL (through APIM): `https://apim-feemgmt-dwbvgl.azure-api.net/fee/`. The Function App's own URL (`https://func-feemgmt-dwbvgl.azurewebsites.net/api/`) also works but **bypasses APIM** (see section 7.8).

### 6.1 Endpoints
| Method and path | Purpose | Role required |
|---|---|---|
| `GET /fee/students/me/fee` | The signed-in student's own fee details | `Student` |
| `GET /fee/students/{studentId}/fee` | Any student's fee details | `Administrator` |
| `PATCH /fee/students/{studentId}/fee` | Update `PaidAmount` and/or `DueDate` | `Administrator` |

Every call needs two headers: `Ocp-Apim-Subscription-Key: <subscription key>` (APIM) and `Authorization: Bearer <access token>` (Function App).

### 6.2 Validation rules
- `studentId`: 1-20 characters, letters, digits, `-` or `_`.
- PATCH body (JSON): only `PaidAmount` and/or `DueDate` are allowed; any other field (for example `TotalFee`) is rejected with 400; at least one field is required.
- `PaidAmount`: a finite number, not negative, at most 2 decimal places, at most `9999999999.99`, and not greater than the student's `TotalFee`.
- `DueDate`: ISO date `YYYY-MM-DD`, between 2000-01-01 and 2100-12-31.

### 6.3 Sanitized examples
Response from a read (all values fictional):
```json
{
  "studentId": "S000",
  "name": "Example Student",
  "course": "B.Sc Computer Science",
  "totalFee": 85000.0,
  "paidAmount": 40000.0,
  "balance": 45000.0,
  "dueDate": "2026-11-30",
  "status": "Overdue",
  "asOf": "2026-12-05"
}
```
The response never contains `Email` or `EntraObjectId`. Update request:
```http
PATCH /fee/students/S000/fee
Ocp-Apim-Subscription-Key: <subscription key>
Authorization: Bearer <access token>
Content-Type: application/json

{ "PaidAmount": 41000 }
```
Error response shape: `{ "error": "bad_request", "message": "PaidAmount cannot be negative" }`.

### 6.4 Status codes
| Code | When | From |
|---|---|---|
| 200 | Success | Function |
| 400 | Invalid StudentID, body, field, amount or date; `PaidAmount` above `TotalFee` | Function |
| 401 | Missing or invalid subscription key | APIM |
| 401 | Missing, invalid, expired or wrong-audience token | Function |
| 403 | Valid token but wrong role; or no student linked to this identity | Function |
| 404 | StudentID not found | Function |
| 409 | Record changed during the update, or the database rejected the update | Function |
| 429 | More than 20 calls in 60 seconds | APIM |
| 503 | Signing keys or database temporarily unavailable (database waking from AutoPause); `Retry-After` header set | Function |
| 500 | Unexpected error (for example the SQL firewall blocks the Function App's address); no internal details returned | Function |

### 6.5 APIM subscription key and rate limit
The API `fee-api` (URL suffix `fee`, HTTPS only, backend `https://func-feemgmt-dwbvgl.azurewebsites.net/api`) requires a subscription key. The subscription `fee-demo-key` is scoped to this API. The only policy is:
```xml
<rate-limit calls="20" renewal-period="60" />
```
APIM Consumption does not support `rate-limit-by-key`. No `validate-jwt` policy is used: token validation happens in the Function App.

---

## 7. Security architecture

### 7.1 Authentication versus authorization
Authentication proves identity (a valid, signed Entra ID token). Authorization decides permissions (the role claim). Both are done in the Function code (`api/fee_api/auth.py`, `handlers.py`). Token checks: RS256 signature against Entra ID's published keys (the token's own algorithm choice is never trusted), issuer, audience (the API app's client-ID GUID, v2 tokens), expiry, a valid `oid`, a `roles` claim, and the delegated scope `access_as_user`.

### 7.2 Roles and scopes as implemented
App registration `fee-management-api` exposes the scope `access_as_user` and two app roles, `Student` and `Administrator`, assigned to users through the enterprise application ("Assignment required" on). `fee-demo-client` is a public client (redirect `http://localhost`) used by the demo tools for browser sign-in.

### 7.3 Student identity
`GET /students/me/fee` accepts **no StudentID**. The Function looks up the student whose `EntraObjectId` equals the token's `oid`. If none exists the answer is 403. A student therefore cannot read another student's record. Only one test student is mapped (sample student S010).

### 7.4 Administrator restrictions
Only role `Administrator` may call the admin routes; the role comes **only** from the validated token (never from the URL or body). Updates are limited to `PaidAmount` and `DueDate`; `TotalFee` and `StudentID` cannot be changed through the API.

### 7.5 APIM protection and secrets
APIM requires a key and rate-limits calls; the key is not a user credential. Secrets (SQL connection string, SendGrid key, Application Insights connection string) are **Function App settings**, never in source. Local copies live in git-ignored files (`.secrets/`, `api/.secrets/`, `api/local.settings.json`) that are excluded from deployment by `api/.funcignore`. The demo tools read the APIM key from an environment variable and never print tokens or keys. SQL is accessed only with parameterized queries.

### 7.6 SQL access and firewall
The SQL server rejects all connections unless a firewall rule allows the caller. Current state (read 2026-12-05): 25 rules: 23 single-IP rules for Function App outbound addresses (`func-ip-1` to `func-ip-23`), one single-IP rule created by the portal's Query editor, and the **"Allow Azure services" rule (`AllowAllWindowsAzureIps`, `0.0.0.0`)**, which the owner decided to keep for this assessment project.

### 7.7 Transport
Function App and APIM use HTTPS only (TLS 1.2 minimum); the SQL connection is encrypted.

### 7.8 Known security limitations
The system is a **student assessment project, not production-secure**:
1. **APIM can be bypassed:** the Function URL accepts calls directly (a valid token is still required, but the key and rate limit are skipped).
2. **Broad SQL firewall rule** ("Allow Azure services") lets any Azure customer's resources attempt a login (a valid SQL login is still required).
3. **SQL admin login** is used by the application (no least-privilege database user, no managed identity).
4. **Storage credentials**: a credential was displayed during development; rotating the Storage account key is a pending cleanup action.
5. Local secret files and `api/local.settings.json` are git-ignored and must never be submitted or shared.
6. Anonymous function-level auth: all protection relies on in-code token validation.

---

## 8. Reliability and monitoring

### 8.1 Retry behaviour
| Layer | Behaviour |
|---|---|
| Database connection | Up to 4 attempts, 10 s apart, only for transient errors (serverless wake-up, timeouts). A firewall block (error 40615) is **not** retried |
| Durable activities | Retry policy: 3 attempts, first retry after 5 s, back-off coefficient 2 |
| Failed student | Counted in `failed`; the run continues with the next student |
Live evidence: the activity retries were observed in logs when the firewall blocked the database (three attempts per activity).

### 8.2 Duplicate prevention
The `UNIQUE(StudentID, DueDateSnapshot)` constraint plus a claim step (`INSERT ... WHERE NOT EXISTS`) guarantees one reminder per student per due-date cycle, even if two workers race.

### 8.3 Reminder configuration (current deployment)
| Setting | Current value | Meaning |
|---|---|---|
| `REMINDER_TIMER_ENABLED` | `true` | The daily timer will start a run (03:30 UTC = 09:00 IST) |
| `REMINDER_BATCH_LIMIT` | `1` | At most one student per run |
| `REMINDER_TEST_RECIPIENT` | set (value not shown) | **Every** reminder goes to this one test inbox, not to students |
The timer is enabled; if you do not want a daily email, set it to `false`.

### 8.4 Monitoring and troubleshooting
Application Insights receives requests, traces and exceptions (verified by querying it). The Function logs `Reminder run started: <instance id>` for each run, and `... no run started` if the guard blocks. Typical queries: `requests | summarize count() by name, resultCode`; `exceptions | order by timestamp desc`; `traces | where message has "Reminder run"`. API errors are logged server-side without being returned to clients. No alerts or dashboards are configured.

### 8.5 Known limitations
- Durable activities (orchestrator state) are stored in the Storage account; an exposed key there is an open item.
- The scheduled timer and inbox delivery are unconfirmed (section 3.6).
- A `Pending` row left by a crash is not retried automatically.

---

## 9. Scalability and performance

### 9.1 What is verified
- **5,000 student rows** exist in `db-feemgmt` (verified live; see section 5.6).
- Queries are index-based: primary key and unique `EntraObjectId` lookups for the API; `IX_Students_DueDate` plus a limited `TOP (n)` query for reminders (`n` = batch limit, maximum 200 per run).
- The Function App runs on a Consumption plan that scales out by itself; the database is a small free serverless database.

### 9.2 Controlled load test (2026-12-05)
| Item | Detail |
|---|---|
| What | 30 read-only `GET /fee/students/{id}/fee` requests as the Administrator **through APIM**, one at a time, in stages of 5, 10 and 15 requests (at most 15 per minute because of the APIM limit of 20 per 60 s); 30 distinct synthetic IDs spread over the table |
| Result | 30 of 30 HTTP 200; 0 HTTP 429; 0 errors (0.0% error rate); all 30 had correct fee data and status |
| Latency (all 30) | average 809 ms, median 445 ms, 95th percentile 796 ms, maximum 11,243 ms |
| Latency (excluding the first request) | average 449 ms, median 442 ms, 95th percentile 647 ms, maximum 796 ms |
| First request | 11.2 s: attributed to a cold start (not isolated to a specific component) |
| Data safety | The 5,000-row table was unchanged afterwards (hash identical); no reminder or email |
The test script is `api/tools/load_test_readonly.py` (offline plan with `--plan`).

### 9.3 What the test proves and does not prove
- **Proves:** single lookups on a 5,000-row table return correct data, typically in under one second once warm, under light sequential load, through the full path (APIM, Function, SQL).
- **Does not prove:** concurrent-user capacity, throughput, behaviour under sustained or heavy load, or the performance of the reminder query on 5,000 rows. It was **not** a stress test or a production load test, and the APIM limit prevents anything larger without changing configuration. The sample is small, so the percentile figures are only indicative.

---

## 10. Architecture decisions and trade-offs

| Decision | Benefit | Limitation | Alternative |
|---|---|---|---|
| **Durable Functions** for reminders | Logic in tested Python; built-in retry and state | More code than a visual workflow | Logic Apps (allowed by the assignment) |
| **One Function App** for HTTP API and reminders | Simple deployment, one place to monitor | Shared scaling and settings | Separate apps |
| **Token validated in the Function**, not in APIM | Works with the Consumption tier; fully unit-tested | Direct calls to the Function URL skip APIM | `validate-jwt` in APIM plus a function key held by APIM |
| **Identity from the token `oid`** | A student cannot pass another student's ID | Needs a one-time mapping of user to student row | Look up by email (less safe) |
| **Status calculated on read** | Always consistent with today's date | Computed on every request | Stored column updated by a job |
| **Azure SQL free offer, serverless** | No cost | AutoPause causes slow first call | Provisioned tier (cost) |
| **SendGrid SMTP** | Free plan, simple | Delivery outside our control; demo uses a verified single sender | Outlook/Graph |
| **Single-IP rules plus "Allow Azure services"** | Lets the Consumption app reach SQL | Broad and not production-grade (the app's outbound address moves between ranges) | VNet integration or a plan with a fixed outbound IP (may cost money) |

---

## 11. Limitations and future improvements

### 11.1 Known limitations (current state)
1. **SQL firewall versus the Function App's changing outbound IP is unresolved.** On Linux Consumption the app connected from addresses outside its documented list and from several ranges (`4.213.x`, `20.235.x`, `135.235.x`), causing HTTP 500 / SQL error 40615 until rules were added. The broad rule is a workaround.
2. APIM bypass, SQL admin login and the pending Storage key rotation (section 7.8).
3. Inbox delivery of reminders and the scheduled timer run are unconfirmed; a second manual run happened on 2026-12-05 05:52 UTC that is not otherwise documented (the log shows 2 `Sent` rows).
4. Reminders are demonstration-only (one student per run, redirected to one inbox): overdue students do not receive their own reminders in this configuration.
5. The 5,000-record requirement is only partly proven for performance (section 9).
6. Setup of APIM, Entra ID and the Azure resources is documented, not scripted or exported as configuration files.
7. The demo video is not yet recorded.
8. The Linux Consumption plan reaches end of support on 2028-09-30 (an Azure notice; irrelevant for this assignment).

### 11.2 Future improvements (proposals only; not implemented)
- Stable outbound access to SQL (VNet integration or a fixed-IP plan) and removal of the broad firewall rule.
- Managed identity and a least-privilege database user instead of the SQL admin login.
- `validate-jwt` and a function key in APIM to stop direct access.
- Infrastructure as code (Bicep) and exported APIM policy files.
- A proper load test with a performance baseline, and alerts in Application Insights.
- Retry of stale `Pending` reminder rows; delivery tracking with SendGrid event webhooks.
- Per-student reminders to real addresses (after a production email setup) with a higher batch limit.
