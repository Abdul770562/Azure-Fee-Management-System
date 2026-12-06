# Solution Architecture - Azure Fee Management System

**Related documents:** [README](../README.md) · [Deployment guide](deployment-guide.md)

---

## 1. Overview

The Azure Fee Management System is a cloud-hosted application that lets students view their own fee status, lets administrators look up and update fee records, and automatically emails reminders to students whose fees are overdue.

It is built from managed Azure services: Microsoft Entra ID for sign-in and roles, API Management as the public gateway, Azure Functions (Python 3.12) for the business logic and the reminder workflow, Azure SQL Database for the data, SendGrid for email, and Application Insights for monitoring. Everything runs in the resource group `rg-feemgmt` in the `centralindia` region.

This document explains each component, how the components communicate, and how security, reliability and monitoring are handled. Azure terms are explained when they first appear.

---

## 2. Features

| Feature | What it provides |
|---|---|
| **Role-based access with Microsoft Entra ID** | Users sign in with Entra ID and receive a signed token containing their role (`Student` or `Administrator`). The API checks the token on every call, so permissions come from verified identity, never from request data. Verified live with one test student and one test administrator. |
| **Student self-service lookup** | A signed-in student retrieves their own fee record (`GET /students/me/fee`). The student's identity is taken from the token, so a student cannot request another student's record. |
| **Administrator lookup and update** | An administrator can read any student's fee record and update `PaidAmount` and `DueDate`. Other fields cannot be changed through the API. Updates are validated and protected against conflicting concurrent changes. |
| **Server-side payment status** | Each response includes a status of `Paid`, `Partially Paid` or `Overdue`, calculated from the stored amounts and the current India date, so it is always consistent with today's date. |
| **Secure API gateway** | API Management requires a subscription key and rate-limits calls to 20 per 60 seconds. Missing or invalid keys return 401 and excess calls return 429 (both observed in testing). |
| **Automated overdue reminders** | A Durable Functions workflow finds overdue students and emails them through SendGrid. It retries failed steps, records every attempt in a log table, and never sends the same reminder twice for the same due date. Manual runs of the workflow have been executed and verified; the timer is configured for 03:30 UTC (09:00 India time) daily. |
| **5,000 student records** | The database holds 5,000 student records. Lookups use indexed keys, and a read-only test of 30 requests through the full path returned correct data on every call. |
| **Input validation and safe errors** | Every input is validated (ID format, allowed fields, amounts, dates). Errors map to clear HTTP status codes with no stack traces or internal details returned. |
| **Resilient database access** | The database connection retries automatically while the serverless database wakes from auto-pause. |
| **Monitoring** | Requests, traces and exceptions flow to Application Insights and Log Analytics, where they can be queried. |

---

## 3. System overview

### 3.1 What the system does
Students sign in and see their own fee details and payment status. Administrators look up any student and update the paid amount or due date. Once a day, an automated workflow finds students whose fees are overdue and emails them a reminder.

### 3.2 Users
| User | Entra ID role | Can do |
|---|---|---|
| Student | `Student` | Read **their own** fee record (`GET /students/me/fee`) |
| Administrator | `Administrator` | Read any student's record; update `PaidAmount` and/or `DueDate` |
| Timer (system) | not a person | Starts the reminder workflow once a day |

### 3.3 Conventions
- Fee status uses the **India date** (UTC+05:30).
- All student data is fictional; email addresses use the reserved domain `example.com`.
- Entra ID sign-in is demonstrated with two test users (one student, one administrator).

---

## 4. Architecture diagrams

### 4.1 High-level system architecture
```mermaid
flowchart LR
    S["Student<br/>(role: Student)"]
    A["Administrator<br/>(role: Administrator)"]
    ENTRA["Microsoft Entra ID<br/>sign-in, tokens, roles"]
    APIM["API Management<br/>subscription key<br/>rate limit 20 per 60 s"]
    FUNC["Azure Function App<br/>HTTP API + reminder workflow<br/>checks token and role"]
    SQL[("Azure SQL Database<br/>Students, Administrators,<br/>ReminderLog")]
    SG["SendGrid<br/>email delivery"]
    MAIL["Recipient mailbox"]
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

**Purpose.** This is the "big picture": every major component and the order in which a request moves through the system.

**Components and their jobs.**
- **Student and Administrator** are the two kinds of people who use the system. Each has a *role*, a label that decides what they are allowed to do.
- **Microsoft Entra ID** is Microsoft's cloud identity service. It checks who the user is and issues an **access token**: a small digitally signed document that says who the user is and which role they have.
- **API Management (APIM)** is a managed gateway that sits in front of the API. It checks a **subscription key** (a shared secret identifying the calling application) and enforces a **rate limit** of 20 calls per 60 seconds.
- **Azure Function App** is serverless code: Azure runs it only when needed. It contains the API logic and the reminder workflow. It verifies the token, applies the role rules, and talks to the database.
- **Azure SQL Database** is the managed database. It stores `Students`, `Administrators` and `ReminderLog`.
- **SendGrid** is an email delivery service that sends the reminder emails.
- **Application Insights** collects logs and telemetry so problems can be diagnosed.

**Request flow, step by step** (the numbers on the arrows).
1. The user signs in to Entra ID.
2. Entra ID returns an access token containing the user's role.
3. The user's client sends the API request to API Management with two items: the token and the subscription key.
4. API Management checks the key and the rate limit, then forwards the request to the Function App.
5. The Function App validates the token (Entra ID's public signing keys are fetched to verify the signature), checks the role, and reads or updates the database.

**Other flows.** Once a day the Function App's timer starts the reminder workflow, which reads overdue students from the database and sends emails through SendGrid, which delivers them to the recipient's mailbox. Throughout, the Function App sends logs and telemetry (dotted line) to Application Insights.

**How it fits together.** Entra ID proves *who* the caller is, API Management controls *how* the API is reached, the Function App decides *what* the caller may do, and the database holds the data. Each layer does one job, so a failure at any layer stops the request safely.

### 4.2 Azure resource architecture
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
        DB[("Database db-feemgmt<br/>serverless, auto-pause")]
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

**Purpose.** Diagram 4.1 shows the logical flow; this one shows the **actual Azure resources**, their names, and which ones live inside which container.

**What is shown.**
- **Resource group `rg-feemgmt`** is the Azure container that holds all the project's resources in the `centralindia` region, so they can be managed together.
- **API Management `apim-feemgmt-dwbvgl`** (Consumption tier, billed per call) is the public entry point. It forwards requests to the HTTP functions.
- **Function App `func-feemgmt-dwbvgl`** runs on Linux with Python 3.12 on the Consumption plan (it scales automatically and runs only when triggered) and accepts HTTPS only. It contains two groups of functions:
  - **HTTP functions** (`get_my_fee`, `get_student_fee`, `update_student_fee`) answer API requests.
  - **Durable Functions workflow**: `reminder_timer` is the daily trigger, `reminder_orchestrator` coordinates the run, `get_overdue_students` queries the database, and `send_reminder_activity` sends one email. *Durable Functions* is an Azure Functions extension for reliable multi-step workflows. It saves progress after each step.
- **Storage account `stfeemgmtdwbvgl`** holds the Function App's host files and the saved workflow state.
- **SQL server `sql-feemgmt-j40dqi` and database `db-feemgmt`.** The server is the logical host and the database is where the data lives. It is serverless and pauses itself when idle.
- **Application Insights `appi-feemgmt` and Log Analytics `log-feemgmt`.** Application Insights collects telemetry; Log Analytics stores it so it can be queried.
- **Outside the resource group:** Microsoft Entra ID (the apps `fee-management-api` and `fee-demo-client`) and SendGrid.

**How the parts connect.**
1. API calls go APIM → HTTP functions → database.
2. The daily path is `reminder_timer` → `reminder_orchestrator` → `get_overdue_students` (reads the database) → `send_reminder_activity` for each student (records the attempt in the database and sends the email through SendGrid).
3. The Durable workflow stores its progress in the Storage account. This is why the Function App cannot run without that account.
4. The HTTP functions download Entra ID's public signing keys to verify tokens.
5. The Function App sends telemetry to Application Insights, which stores it in Log Analytics.

### 4.3 Student fee lookup flow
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

**Purpose.** A sequence diagram reads top to bottom as a conversation. Each arrow is a message, and time moves down the page. This one shows exactly what happens when a student views their own fee.

**Steps.**
1. **Sign in.** The student signs in through the browser using *Authorization Code with PKCE*, the standard secure sign-in flow for apps that cannot keep a secret. The password goes to Microsoft only, never to this system.
2. **Token.** Entra ID returns an access token containing the student's role (`Student`) and the permission (*scope*) `access_as_user`.
3. **Request.** The student's client calls `GET /fee/students/me/fee`, sending the token in the `Authorization` header and the subscription key in the APIM key header. Note there is **no StudentID** in the request.
4. **Gateway check.** API Management validates the key and the rate limit. Over the limit, it answers 429 itself and the request goes no further.
5. **Forward.** APIM passes the request, including the `Authorization` header, to the Function App.
6. **Token validation.** The function checks the token's signature, issuer (who issued it), audience (who it is meant for), expiry, scope and role.
7. **Database lookup.** The function reads the token's `oid` claim (the user's unique object ID in Entra ID) and selects the student row whose `EntraObjectId` matches it.
8. **Status.** The function calculates the status from the stored amounts and today's India date.
9. **Response.** It returns HTTP 200 with the fee details. The response never contains the email address or the Entra ID. APIM relays it to the student.

**Why it works this way.** Identity comes from the signed token, not from anything the caller types, so one student cannot ask for another student's record.

### 4.4 Administrator fee update flow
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

**Purpose.** This shows how an administrator changes a fee record, and every outcome the request can have. The `alt`/`else` blocks are decision points: only one branch happens.

**Steps.**
1. **Request.** The administrator sends a `PATCH` request (a partial update) naming a student and the new `PaidAmount` and/or `DueDate`. The administrator has already signed in, as in diagram 4.3, and the request carries a token and a subscription key.
2. **Gateway.** API Management has already verified the key and rate limit, and forwards the request.
3. **Authorization.** The Function App validates the token and requires the role `Administrator`. A student's token is rejected with 403.
4. **Input validation.** The function checks the StudentID format and the body. Only `PaidAmount` and `DueDate` are accepted. Any other field, such as `TotalFee`, is rejected with 400.
5. **Read.** The function reads the student's current record.
6. **Decision.** If the student does not exist, the answer is **404**. If the new `PaidAmount` is greater than `TotalFee`, the answer is **400**.
7. **Update.** Otherwise, the function runs a *parameterized* UPDATE (values are passed separately from the SQL text, which prevents SQL injection). The statement also includes `TotalFee = ?`. This is *optimistic concurrency*: if the record changed in the meantime, no row matches and the function answers **409** instead of overwriting.
8. **Success.** On success the database returns the updated row and the function answers **200** with the new fee details and the recalculated status.

The demo tools `admin_update_demo.py` and `admin_interactive_update.py` are clients of this same endpoint. The interactive one asks for a StudentID and amount, shows the record, requires the user to type `yes`, sends one PATCH, and restores the old value only on request.

### 4.5 Authentication and authorization flow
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

**Purpose.** This decision tree shows every check a request passes, in order, and the status code returned when a check fails. Each diamond is a yes/no question.

*Authentication* answers "who are you?" (the signed token). *Authorization* answers "what may you do?" (the role in the token).

**Checks, in order.**
1. **Subscription key (API Management).** No valid key means **401** from APIM. The key identifies the calling application. It is **not** a user login.
2. **Rate limit (API Management).** More than 20 calls in 60 seconds means **429**.
3. **Token (Function App).** The function verifies that the bearer token has a valid RS256 signature (checked against Entra ID's published keys), the right issuer and audience, is not expired, and carries the scope `access_as_user`. Any failure means **401**.
4. **Role.** The role in the token must be allowed for the requested route; otherwise **403**.
5. **Route-specific work.**
   - `/students/me/fee` (role `Student`): the function finds the student linked to the token's `oid`. If no student is linked to that identity, the answer is **403**.
   - `/students/{id}/fee` (role `Administrator`): the function validates the StudentID and, for updates, the body.
6. **Success.** If every check passes, the request returns **200**.

The order matters: cheap checks run first, at the edge, and expensive work (database access) happens only for requests that passed everything.

### 4.6 Scheduled reminder workflow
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

**Purpose.** This diagram shows the automated reminder process from the daily trigger to the delivered email.

**Participants.**
- **`reminder_timer`** is a *timer trigger*: Azure runs it on a schedule (cron `0 30 3 * * *`, which is 03:30 UTC or 09:00 India time, every day).
- **`reminder_orchestrator`** is the *orchestrator*, the coordinator that decides the order of steps and keeps track of progress. Its saved state lets it recover from restarts.
- **`get_overdue_students`** and **`send_reminder_activity`** are *activities*, the individual units of work the orchestrator calls.
- **Azure SQL** holds the students and the `ReminderLog` table. **SendGrid** sends the email.

**Steps.**
1. The timer checks the setting `REMINDER_TIMER_ENABLED`. Only the exact value `true` allows a run. Otherwise it logs "no run started" and stops. This is a safety switch that prevents accidental emails.
2. If enabled, the timer starts the orchestrator and logs the run's instance ID.
3. The orchestrator calls `get_overdue_students`, retrying up to 3 times on failure.
4. That activity asks the database for students who are overdue, have an email address, have no `Pending` or `Sent` entry in `ReminderLog`, limited to a batch size (`REMINDER_BATCH_LIMIT`).
5. For **each** student, one at a time, the orchestrator calls `send_reminder_activity` (again with up to 3 attempts).
6. The activity first **claims** the student by inserting a `Pending` row into `ReminderLog`. If a row already exists, the student is skipped. This prevents duplicates.
7. If the claim succeeds, the activity sends the email to SendGrid over SMTP with STARTTLS (an encrypted connection).
8. When SendGrid accepts the message, the row is marked `Sent` with the time. SendGrid then delivers the message to the recipient's mailbox, which happens outside this system. If sending fails, the row is marked `Failed` and the retry policy tries again.
9. After the loop the orchestrator returns a summary: how many students were found, sent, skipped and failed.

**Evidence.** Orchestrations were started by manual triggers and automated trgeers (9:00 am at morning) and completed (for example `found 1, sent 1`). The application records `Sent` when SendGrid accepts the message.

### 4.7 Error handling, retry and monitoring flow
```mermaid
flowchart LR
    subgraph API["HTTP API errors"]
        E1["Exception in a handler"] --> MAP["Mapped to a safe response<br/>400, 401, 403, 404, 409, 503, 500<br/>no stack trace to the client"]
        MAP --> LOG1["Logged server-side"]
    end
    subgraph DBR["Database connection"]
        C1["Connect to SQL"] --> TR{"Transient error?<br/>auto-pause wake-up, timeout"}
        TR -- "yes" --> W["Retry up to 4 attempts<br/>10 s apart"]
        TR -- "no, for example a rejected connection" --> FAIL["Fail immediately"]
    end
    subgraph DUR["Reminder workflow"]
        A1["Activity fails"] --> RP["Durable retry policy<br/>3 attempts, first retry after 5 s,<br/>back-off x2"]
        RP -- "still failing" --> CNT["Student counted as failed<br/>run continues with the next student"]
    end
    LOG1 --> AI["Application Insights<br/>requests, traces, exceptions"]
    FAIL --> AI
    CNT --> AI
```

**Purpose.** This diagram shows how the system behaves when something goes wrong, in three independent areas, and how every problem ends up visible in monitoring.

**HTTP API errors.** If code in a request handler fails, the exception is converted into a safe response (400, 401, 403, 404, 409, 503 or 500). The client sees a short error code and message, never a stack trace or internal detail. The full detail is logged on the server.

**Database connection.** The serverless database pauses when idle, so the first connection after a pause can time out. The code distinguishes two cases. For *transient* errors (wake-up, timeouts) it retries up to 4 times, 10 seconds apart. For other errors, such as a connection the server rejects, retrying would not help, so it fails immediately with a clean error.

**Reminder workflow.** If an activity fails, the Durable Functions retry policy tries again: 3 attempts, the first retry after 5 seconds, each wait doubling (back-off ×2). If it still fails, that student is counted as `failed`, and the run continues with the next student instead of stopping.

**Monitoring.** All three paths feed Application Insights (requests, traces and exceptions), so failures can be searched and diagnosed later.

---

## 5. Component descriptions

| Component (actual name) | What it is | Responsibility and why it is used | Receives | Sends | Interacts with |
|---|---|---|---|---|---|
| **Microsoft Entra ID** (apps `fee-management-api`, `fee-demo-client`) | Microsoft's cloud identity service (formerly Azure AD) | Signs users in and issues signed access tokens carrying the user's `oid` and role (`Student`/`Administrator`), providing centralized authentication and role-based access control (RBAC) | Sign-in (user + password + MFA) | Access token; public signing keys | Users, Function App |
| **API Management** (`apim-feemgmt-dwbvgl`, Consumption tier) | Managed API gateway | Public front door: requires a **subscription key** (`Ocp-Apim-Subscription-Key`) and limits calls with a `rate-limit` policy (20 per 60 s). It does **not** validate the Entra token | Client request with key and token | Same request to the Function App; 401/429 itself | Clients, Function App |
| **Function App** (`func-feemgmt-dwbvgl`) | Serverless Python 3.12 app on the Linux Consumption plan, HTTPS-only | Runs all business logic: validates the token (PyJWT, RS256), enforces roles, validates input, calculates status, reads/updates SQL, and hosts the reminder workflow. Costs nothing when idle | HTTP requests; timer events | JSON responses; SQL queries; emails; telemetry | APIM, Entra ID (keys), SQL, SendGrid, Application Insights, Storage |
| **Azure SQL Database** (`db-feemgmt` on `sql-feemgmt-j40dqi`) | Managed relational database, General Purpose serverless, auto-pause | System of record for students, administrators and the reminder log. SQL provides constraints and transactions for financial data. After idle time it pauses; the first query then takes longer (the code retries) | Parameterized queries | Rows | Function App only |
| **Durable Functions** (inside the Function App) | An extension that runs long, reliable workflows | `reminder_timer` starts `reminder_orchestrator`, which calls two activities, with automatic retry and stored state. Keeps the reminder logic in tested code | Timer event | Workflow results | Storage account (state), SQL, SendGrid |
| **Storage account** (`stfeemgmtdwbvgl`) | Azure Storage | Required by Functions for host files and by Durable Functions for workflow state | Workflow state | State | Function App |
| **SendGrid** (external) | Email delivery service | Receives the message over SMTP (`smtp.sendgrid.net`, port 587, STARTTLS, user `apikey`) and delivers it. A verified Single Sender is the From address | Email message | Delivery to the mailbox | Function App |
| **Application Insights** (`appi-feemgmt`) + **Log Analytics** (`log-feemgmt`) | Monitoring | Collect requests, traces and exceptions from the Function App so failures can be diagnosed | Telemetry | Query results in the portal | Function App |

The Function App connects to SQL with a SQL login held in an app setting; no managed identity is used.

---

## 6. Database architecture

### 6.1 Tables and relationships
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

**Purpose.** An entity-relationship (ER) diagram shows the database tables, their columns, and how the tables relate.

- **`Students`** holds one row per student (5,000 records): the fee amounts, the due date, the email address used for reminders, and `EntraObjectId`, which links a signed-in Entra ID user to a student row.
- **`ReminderLog`** holds one row per reminder attempt. Each row belongs to exactly one student through `StudentID` (a *foreign key*), while one student can have many rows. The line `||--o{` means "one student, zero or more log rows".
- **`Administrators`** lists the administrators. It has no relationship to the other tables because administrator authorization comes from the **role in the Entra ID token**, not from this table.

### 6.2 Important constraints (from `db/schema.sql`)
| Item | Rule |
|---|---|
| `Students` primary key | `StudentID` (varchar 20) |
| Fee amounts | `DECIMAL(12,2)`; `TotalFee >= 0`, `PaidAmount >= 0`, **`PaidAmount <= TotalFee`** (`CK_Students_Paid_LE_Total`) |
| Text columns | `StudentID`, `Name`, `Course` must not be blank |
| Email | NULL or a simple valid shape (no spaces, one `@`) |
| `EntraObjectId` | Unique when set (filtered unique index) so one identity maps to one student |
| `ReminderLog` | Foreign key to `Students` (no cascade delete); `Status` in `Pending`, `Sent`, `Failed`; `SentAt` set only when `Sent`; **`UNIQUE(StudentID, DueDateSnapshot)`** (`UQ_ReminderLog_Student_DueCycle`) |

### 6.3 Indexes
- The primary key serves API lookups (`WHERE StudentID = ?`), and the unique `EntraObjectId` index serves `/students/me/fee`.
- `IX_Students_DueDate` (on `DueDate`, covering `TotalFee`, `PaidAmount`, `Name`, `Email`) supports the overdue query used by reminders.
- `IX_Students_Email` is a non-unique lookup index (several students may share a guardian address).

### 6.4 Fee-status calculation (`api/fee_api/status.py`)
| Condition (evaluated in this order) | Status |
|---|---|
| `PaidAmount >= TotalFee` | **Paid** |
| otherwise, `DueDate` is before today (India date) | **Overdue** |
| otherwise (including zero paid before the due date) | **Partially Paid** |

Status is **calculated when the API is called** and is not stored, so it is always current.

### 6.5 ReminderLog behaviour
One row per student per due-date cycle (`DueDateSnapshot`). A row is created `Pending` when a reminder is claimed, set `Sent` (with `SentAt`) after the email is accepted, or `Failed` if sending fails (a `Failed` row may be claimed again). Changing a student's `DueDate` starts a new cycle. The overdue query excludes students with a `Pending` or `Sent` row.

### 6.6 Data and verification
The database contains **5,000 student records** (fictional) and 3 administrators. A read-only verification (`db/verify_student_count.sql`, or `seed_scale_students.py --verify`) confirmed on 2026-12-05: 5,000 students, no duplicate IDs, no invalid amounts, and all constraints enabled and trusted. The data-loading procedure is in the [deployment guide](deployment-guide.md#5-database-setup).

---

## 7. API architecture

Public base URL (through APIM): `https://apim-feemgmt-dwbvgl.azure-api.net/fee/`.

### 7.1 Endpoints
| Method and path | Purpose | Role required |
|---|---|---|
| `GET /fee/students/me/fee` | The signed-in student's own fee details | `Student` |
| `GET /fee/students/{studentId}/fee` | Any student's fee details | `Administrator` |
| `PATCH /fee/students/{studentId}/fee` | Update `PaidAmount` and/or `DueDate` | `Administrator` |

Every call needs two headers: `Ocp-Apim-Subscription-Key: <subscription key>` (APIM) and `Authorization: Bearer <access token>` (Function App).

### 7.2 Validation rules
- `studentId`: 1-20 characters, letters, digits, `-` or `_`.
- PATCH body (JSON): only `PaidAmount` and/or `DueDate` are allowed; any other field (for example `TotalFee`) is rejected with 400; at least one field is required.
- `PaidAmount`: a finite number, not negative, at most 2 decimal places, at most `9999999999.99`, and not greater than the student's `TotalFee`.
- `DueDate`: ISO date `YYYY-MM-DD`, between 2000-01-01 and 2100-12-31.

### 7.3 Sanitized examples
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

### 7.4 Status codes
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
| 503 | Signing keys or database temporarily unavailable (for example the database waking from auto-pause); `Retry-After` header set | Function |
| 500 | Unexpected error; no internal details returned | Function |

### 7.5 APIM subscription key and rate limit
The API `fee-api` (URL suffix `fee`, HTTPS only, backend `https://func-feemgmt-dwbvgl.azurewebsites.net/api`) requires a subscription key. The subscription `fee-demo-key` is scoped to this API. The only policy is:
```xml
<rate-limit calls="20" renewal-period="60" />
```
The Consumption tier supports `rate-limit` but not `rate-limit-by-key`. No `validate-jwt` policy is used: token validation happens in the Function App.

---

## 8. Security architecture

### 8.1 Authentication versus authorization
Authentication proves identity (a valid, signed Entra ID token). Authorization decides permissions (the role claim). Both are done in the Function code (`api/fee_api/auth.py`, `handlers.py`). Token checks: RS256 signature against Entra ID's published keys (the token's own algorithm choice is never trusted), issuer, audience (the API app's client-ID GUID, v2 tokens), expiry, a valid `oid`, a `roles` claim, and the delegated scope `access_as_user`.

### 8.2 Roles and scopes
App registration `fee-management-api` exposes the scope `access_as_user` and two app roles, `Student` and `Administrator`, assigned to users through the enterprise application ("Assignment required" on). `fee-demo-client` is a public client (redirect `http://localhost`) used by the demo tools for browser sign-in.

### 8.3 Student identity
`GET /students/me/fee` accepts **no StudentID**. The Function looks up the student whose `EntraObjectId` equals the token's `oid`. If none exists the answer is 403, so a student cannot read another student's record.

### 8.4 Administrator restrictions
Only the role `Administrator` may call the admin routes. The role comes **only** from the validated token, never from the URL or body. Updates are limited to `PaidAmount` and `DueDate`; `TotalFee` and `StudentID` cannot be changed through the API.

### 8.5 Gateway protection and secrets
API Management requires a key and rate-limits calls; the key identifies the application and is not a user credential. Secrets (SQL connection string, SendGrid key, Application Insights connection string) are **Function App settings**, never in source. Local copies live in git-ignored files (`.secrets/`, `api/.secrets/`, `api/local.settings.json`) that are excluded from deployment by `api/.funcignore`. The demo tools read the APIM key from an environment variable and never print tokens or keys. SQL is accessed only with parameterized queries.

### 8.6 Transport
The Function App and APIM use HTTPS only (TLS 1.2 minimum), and the SQL connection is encrypted.

---

## 9. Reliability and monitoring

### 9.1 Retry behaviour
| Layer | Behaviour |
|---|---|
| Database connection | Up to 4 attempts, 10 s apart, only for transient errors (serverless wake-up, timeouts) |
| Durable activities | Retry policy: 3 attempts, first retry after 5 s, back-off coefficient 2 |
| Failed student | Counted in `failed`; the run continues with the next student |

### 9.2 Duplicate prevention
The `UNIQUE(StudentID, DueDateSnapshot)` constraint plus a claim step (`INSERT ... WHERE NOT EXISTS`) guarantees one reminder per student per due-date cycle, even if two workers race.

### 9.3 Reminder settings
| Setting | Meaning |
|---|---|
| `REMINDER_TIMER_ENABLED` | The daily timer (03:30 UTC = 09:00 IST) starts a run only when this is exactly `true` |
| `REMINDER_BATCH_LIMIT` | Maximum students per run (1-200) |
| `REMINDER_TEST_RECIPIENT` | If set, every reminder is sent to this one address instead of the student's address |

### 9.4 Monitoring
Application Insights receives requests, traces and exceptions (verified by querying it). The Function logs `Reminder run started: <instance id>` for each run, and `... no run started` if the safety switch blocks. Typical queries: `requests | summarize count() by name, resultCode`; `exceptions | order by timestamp desc`; `traces | where message has "Reminder run"`. API errors are logged server-side and are not returned to clients.

---

## 10. Scalability and performance

### 10.1 Design
- Queries are index-based: primary key and unique `EntraObjectId` lookups for the API; `IX_Students_DueDate` plus a limited `TOP (n)` query for reminders (`n` = batch limit, maximum 200 per run).
- The Function App runs on a Consumption plan that scales out automatically.

### 10.2 Controlled load test (2026-12-05)
| Item | Detail |
|---|---|
| What | 30 read-only `GET /fee/students/{id}/fee` requests as the Administrator **through APIM**, one at a time, in stages of 5, 10 and 15 (at most 15 per minute because of the APIM limit); 30 distinct synthetic IDs spread over the 5,000-row table |
| Result | 30 of 30 HTTP 200; 0 HTTP 429; 0 errors; all 30 had correct fee data and status |
| Latency (all 30) | average 809 ms, median 445 ms, 95th percentile 796 ms, maximum 11,243 ms |
| Latency (excluding the first request) | average 449 ms, median 442 ms, 95th percentile 647 ms, maximum 796 ms |
| First request | 11.2 s, attributed to a cold start |
| Data safety | The table was unchanged afterwards; no reminder or email was sent |

The test script is `api/tools/load_test_readonly.py` (offline plan with `--plan`). The test shows that single lookups on a 5,000-record table return correct data, typically in under one second once warm, through the full path (APIM, Function, SQL). It was a light sequential test, not a concurrency or stress test.

---

## 11. Architecture decisions

| Decision | Benefit | Trade-off | Alternative |
|---|---|---|---|
| **Durable Functions** for reminders (not Logic Apps) | Logic in tested Python; built-in retry and saved state | More code than a visual workflow | Logic Apps |
| **One Function App** for the HTTP API and reminders | Simple deployment, one place to monitor | Shared scaling and settings | Separate apps |
| **Token validated in the Function**, not in APIM | Works with the Consumption tier; fully unit-tested | Calls to the Function URL do not pass through APIM | `validate-jwt` in APIM plus a function key held by APIM |
| **Identity from the token `oid`** | A student cannot pass another student's ID | Needs a one-time mapping of user to student row | Look up by email (less safe) |
| **Status calculated on read** | Always consistent with today's date | Computed on every request | Stored column updated by a job |
| **Azure SQL serverless with auto-pause** | Low cost when idle | The first call after a pause is slower (handled by retry) | Provisioned tier |
| **SendGrid SMTP** | Simple to configure | Final delivery is outside the system's control | Outlook/Graph |

---

## 12. Limitations

1. **Direct Function URL.** The Function App's own URL also accepts calls, bypassing API Management's key and rate limit. A valid Entra ID token is still required.
2. **Database access hardening.** The application connects with a SQL login rather than a managed identity. Because the Consumption plan's outbound addresses are not fixed, the SQL firewall includes the broad "Allow Azure services" rule alongside single-IP rules.
3. **Storage account key.** This key was exposed in a terminal during development and has not been rotated.
4. **Reminders are configured for demonstration.** One student per run, with all emails redirected to one test mailbox. The 03:30 UTC scheduled firing has not yet been observed. Only manually triggered runs are verified. In the recorded demo, the email arrived in the Spam folder.
5. **Performance evidence is limited.** The load test was 30 sequential requests, and the reminder query has not been timed on the full 5,000 records.
6. **Setup is documented, not scripted.** API Management, Entra ID and resource creation steps are described in the [deployment guide](deployment-guide.md), not provided as infrastructure-as-code. Only one test student is linked to an Entra ID identity.
