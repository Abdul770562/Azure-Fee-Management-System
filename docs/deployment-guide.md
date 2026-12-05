# Deployment and Configuration Guide - Azure Fee Management System

**Related documents:** [README](../README.md) · [Architecture](architecture.md)

> **How to use this guide**
> - Commands marked **READ-ONLY** only inspect; commands marked **WRITES** create or change Azure resources or data. Read the comment above a command before running it.
> - The system is already deployed. Sections 6-7 are for building a **fresh** deployment. Do not repeat them against the existing one.
> - Never put real passwords, keys, tokens or connection strings in the repository, in chat, in logs or in screenshots. Placeholders look like `<this>`.
> - Resource-creation commands in section 6 are representative equivalents of what was done. They were **not re-run** while writing this guide, so check each with `az <command> -h` before use.
> - Use the free and Consumption tiers named in this guide. Do not upgrade the subscription or choose paid SKUs.

---

## 1. Overview

### 1.1 What this guide covers
How the system is built, configured, deployed, verified and cleaned up: local setup, database setup, Azure resources, Entra ID, API Management, the reminder workflow, configuration settings and test evidence.

### 1.2 Deployment architecture
`Client -> API Management -> Function App -> Azure SQL`, with Microsoft Entra ID for sign-in and roles, a Durable Functions reminder workflow that sends email through SendGrid, and Application Insights for monitoring. Diagrams and explanations: [architecture.md](architecture.md).

### 1.3 Deployment order
1. Resource group.
2. Storage account (the Function App needs it), Log Analytics and Application Insights.
3. SQL server and database, then schema and data.
4. Entra ID app registrations, roles and test users.
5. Function App, then its app settings, then deploy the code.
6. SQL firewall access for the Function App.
7. API Management (API, operations, subscription, policy).
8. SendGrid sender and key, then reminder settings.
9. Verification (section 10).

### 1.4 What is safe to repeat
| Step | Safe to repeat? |
|---|---|
| Local setup and offline tests (section 4) | Yes. No Azure involved |
| Read-only checks (`deployed_api_check.py`, `--verify`, `--plan`, portal views, Application Insights queries) | Yes |
| Creating resources, Entra setup, app settings, publishing (sections 6-8) | **No** for the existing deployment: they change Azure |
| Firewall rules (section 6.5) | Review first: each rule widens database access |
| `admin_update_demo.py`, `admin_interactive_update.py`, `seed_scale_students.py --execute` | **WRITES** data (fictional records only) |
| Reminder trigger (section 9.4) | **Sends a real email** |
| Key or password rotation | Only with a plan: the app stops working until the new value is set |

---

## 2. Prerequisites

| Need | Notes |
|---|---|
| Windows PowerShell | Commands use Windows PowerShell syntax |
| Python **3.12** | The Functions runtime is Python 3.12. Newer system Pythons (for example 3.14) are too new for the Functions worker, so the project virtual environment uses 3.12 |
| Node.js + npm | Only to install Azure Functions Core Tools locally (`api/package.json`: `azure-functions-core-tools` `^4.17.0`) |
| Azure CLI (`az`) | Installed at `C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd`; it may not be on `PATH`, so use the full path |
| ODBC Driver 18 for SQL Server | Needed on your PC for any script that opens a real database connection. The Azure Function host already has it |
| `sqlcmd` or the portal Query editor | To run `db/schema.sql` and `db/seed.sql` (they contain `GO` separators) |
| Azure subscription | Enough permission to create resources and register resource providers |
| Entra ID permissions | Create app registrations, enterprise-app role assignments and test users |
| SendGrid account | One verified Single Sender address and an API key with **Mail Send** permission only |

---

## 3. Azure resource inventory

All in resource group `rg-feemgmt`, region `centralindia`. "Actual" names are the deployed ones. For a fresh deployment, replace the random suffixes.

| Resource type | Actual name | Purpose | Depends on | Key configuration |
|---|---|---|---|---|
| Resource group | `rg-feemgmt` | Container for everything | Subscription | `centralindia` |
| SQL server | `sql-feemgmt-j40dqi` | Hosts the database | Resource group | SQL authentication; firewall rules (6.5) |
| SQL database | `db-feemgmt` | Students, Administrators, ReminderLog (5,000 student records) | SQL server | General Purpose serverless `GP_S_Gen5_1`, free offer (`useFreeLimit`), exhaustion behaviour **AutoPause**, backup redundancy Local |
| Storage account | `stfeemgmtdwbvgl` | Function host files and Durable Functions state | Resource group | StorageV2, Standard_LRS, Hot, TLS 1.2, no public blob access |
| Log Analytics workspace | `log-feemgmt` | Log store for Application Insights | Resource group | PerGB2018, 30-day retention, 0.5 GB daily cap |
| Application Insights | `appi-feemgmt` | Monitoring | Log Analytics | Workspace-based |
| Function App | `func-feemgmt-dwbvgl` | API and reminder workflow | Storage | Linux, Python 3.12, Consumption plan `CentralIndiaLinuxDynamicPlan` (Y1), HTTPS only |
| API Management | `apim-feemgmt-dwbvgl` | Gateway | Resource group | **Consumption** SKU; API `fee-api` (path `fee`); subscription `fee-demo-key`; policy `rate-limit` |
| Entra ID apps | `fee-management-api`, `fee-demo-client` | Authentication and roles | Tenant | Section 7 |
| SendGrid (external) | - | Email delivery | - | Single Sender, API key |

Gateway URL: `https://apim-feemgmt-dwbvgl.azure-api.net/fee/`. Function URL: `https://func-feemgmt-dwbvgl.azurewebsites.net/api/`.

---

## 4. Local project setup

All commands in this section are local and do not touch Azure (except where noted).

### 4.1 Open the project
Open the project folder in VS Code or PowerShell. All Python commands run from the `api` folder:
```powershell
cd "<project folder>\api"
```

### 4.2 Virtual environment and dependencies
```powershell
& "C:\Users\<you>\AppData\Local\Programs\Python\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```
`requirements.txt` holds the runtime packages (`azure-functions`, `azure-functions-durable`, `PyJWT[crypto]`, `pyodbc`). `requirements-dev.txt` adds `pytest`.

### 4.3 Functions Core Tools (local copy)
```powershell
npm install
```
This installs Core Tools into `api\node_modules`. Run it as `.\node_modules\.bin\func.cmd`.

### 4.4 Local settings
```powershell
Copy-Item local.settings.example.json local.settings.json
```
Fill in your own values (names in section 8). Never commit `local.settings.json`, `.secrets/` or `api/.secrets/`. They are git-ignored and excluded from deployment by `api/.funcignore`. If the project folder is synced by OneDrive, keep password files outside it and delete them when finished.

### 4.5 Offline tests (no Azure, no network)
```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
Last confirmed result: **430 passed, 1 skipped** (the skipped test is an HS256 algorithm-confusion token that PyJWT refuses to build).

### 4.6 Running the host locally
`.\node_modules\.bin\func.cmd start` starts the Functions host. A full local run against the real database was not part of the project's verification (verification used offline tests and the deployed app). It needs valid Entra settings, ODBC Driver 18, a SQL firewall rule for your IP, and a storage connection for the Durable workflow.

---

## 5. Database setup

### 5.1 Server and database
Created once (section 6.2). Check the configuration (**READ-ONLY**):
```powershell
$az = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"
& $az sql db show -g rg-feemgmt -s sql-feemgmt-j40dqi -n db-feemgmt --query "{free:useFreeLimit, behavior:freeLimitExhaustionBehavior, sku:sku.name}" -o table
```
Expected: `free True`, `behavior AutoPause`, `sku GP_S_Gen5_1`. Never use `BillOverUsage`.

### 5.2 Schema and sample data
`db/schema.sql` creates the three tables, constraints and indexes and is safe to re-run. `db/seed.sql` inserts 24 fictional students and 3 administrators, adding only rows that are missing. Both contain `GO`, so use `sqlcmd` or the portal Query editor from a machine the SQL firewall allows:
```powershell
# WRITES: creates tables / inserts sample rows. Needs a firewall rule for your IP (delete it afterwards).
sqlcmd -S tcp:sql-feemgmt-j40dqi.database.windows.net,1433 -d db-feemgmt -U <admin-login> -i ..\db\schema.sql
sqlcmd -S tcp:sql-feemgmt-j40dqi.database.windows.net,1433 -d db-feemgmt -U <admin-login> -i ..\db\seed.sql
```
`sqlcmd` prompts for the password. (The original deployment applied these files with a helper that is not kept in the repository.)

### 5.3 Reaching 5,000 student records
`api/tools/seed_scale_students.py` adds fictional students until the table holds **5,000 records**.
- **Dry-run by default.** It writes only with `--execute`.
- **Insert-only and idempotent.** Existing rows are never updated or deleted, and a second run inserts 0 rows. It does not touch `ReminderLog` and never sends email.
- **One transaction** (all-or-nothing), in parameterized batches.
- The secrets file is read in memory and never printed. It is a local text file with lines `server=<name without .database.windows.net>`, `login=<admin login>`, `password=<password>`. The server name must start with `sql-feemgmt-`.

Run from `api`:
```powershell
# 1. READ-ONLY, offline: shows the plan. No database, no secrets file.
.\.venv\Scripts\python.exe tools\seed_scale_students.py --assume-existing 24

# 2. READ-ONLY dry-run against the real database: one SELECT, no writes (needs a firewall rule for your IP)
.\.venv\Scripts\python.exe tools\seed_scale_students.py --secrets ..\.secrets\sql-admin.txt

# 3. WRITES: inserts the missing students. Run only when you intend to.
.\.venv\Scripts\python.exe tools\seed_scale_students.py --secrets ..\.secrets\sql-admin.txt --execute

# 4. READ-ONLY verification: total, status mix, PASS/FAIL for at least 5,000
.\.venv\Scripts\python.exe tools\seed_scale_students.py --secrets ..\.secrets\sql-admin.txt --verify
```
You can also run `db/verify_student_count.sql` in the portal Query editor (read-only).

Generated students include overdue records with `example.com` addresses, so they become reminder candidates. Keep `REMINDER_BATCH_LIMIT=1` and `REMINDER_TEST_RECIPIENT` set (section 9).

**Verified result (live, 2026-12-05):** 5,000 student records; 0 duplicate IDs; 0 invalid amounts; the original 24 rows unchanged; a second dry-run planned 0 inserts.

---

## 6. Azure deployment steps

### 6.1 Sign in and check the subscription (READ-ONLY)
```powershell
& $az login
& $az account show --query "{name:name, state:state}" -o table
```
Register the resource providers once (free): `Microsoft.Sql`, `Microsoft.Web`, `Microsoft.Storage`, `Microsoft.ApiManagement`, `Microsoft.Insights`, `Microsoft.OperationalInsights` (`az provider register -n <name>`).

### 6.2 Resource group and SQL (WRITES, fresh deployment only)
```powershell
& $az group create -n rg-feemgmt -l centralindia
& $az sql server create -g rg-feemgmt -n sql-feemgmt-<suffix> -l centralindia -u <admin-login> -p <strong-password>
& $az sql db create -g rg-feemgmt -s sql-feemgmt-<suffix> -n db-feemgmt -e GeneralPurpose --compute-model Serverless `
   --use-free-limit --free-limit-exhaustion-behavior AutoPause --backup-storage-redundancy Local
```
The flags match the verified database configuration. Keep the password out of shared files.

### 6.3 Storage, monitoring and Function App (WRITES, fresh deployment only)
```powershell
& $az storage account create -g rg-feemgmt -n stfeemgmt<suffix> -l centralindia --sku Standard_LRS --kind StorageV2 --access-tier Hot --min-tls-version TLS1_2 --allow-blob-public-access false
& $az monitor log-analytics workspace create -g rg-feemgmt -n log-feemgmt -l centralindia --sku PerGB2018 --retention-time 30 --quota 0.5
# Application Insights (workspace-based) appi-feemgmt linked to log-feemgmt: create in the portal
& $az functionapp create -g rg-feemgmt -n func-feemgmt-<suffix> --consumption-plan-location centralindia --runtime python --runtime-version 3.12 --os-type Linux --functions-version 4 --storage-account stfeemgmt<suffix> --disable-app-insights true
& $az functionapp update -g rg-feemgmt -n func-feemgmt-<suffix> --set httpsOnly=true
```
The Function App's automatic Application Insights creation is disabled; the connection string is supplied as an app setting (section 8). The original creation commands were not kept, so these are reconstructed from the resulting configuration.

### 6.4 Publish the code (WRITES)
Set the app settings first (section 8). From `api`, with the Azure CLI folder on `PATH` so Core Tools can use your login:
```powershell
$env:PATH = "C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin;" + $env:PATH
.\node_modules\.bin\func.cmd azure functionapp publish func-feemgmt-dwbvgl --python --build remote
```
Expected: "Remote build succeeded" and these 7 functions: `get_my_fee`, `get_student_fee`, `update_student_fee`, `reminder_timer`, `reminder_orchestrator`, `get_overdue_students`, `send_reminder_activity`. `.funcignore` keeps `.venv`, `node_modules`, `tests`, `tools`, `local.settings*` and `.secrets` out of the package.

### 6.5 SQL firewall access
Azure SQL blocks every connection until a rule allows the caller. The Function App and any PC that runs the database tools each need access.
```powershell
# READ-ONLY: list current rules
& $az sql server firewall-rule list -g rg-feemgmt -s sql-feemgmt-j40dqi -o table
# WRITES (widens access): one single-IP rule. Check the IP before running.
& $az sql server firewall-rule create -g rg-feemgmt -s sql-feemgmt-j40dqi -n <rule-name> --start-ip-address <ip> --end-ip-address <ip>
# WRITES: remove a rule that is no longer needed
& $az sql server firewall-rule delete -g rg-feemgmt -s sql-feemgmt-j40dqi -n <rule-name>
```
- **Your own PC:** add your public IP temporarily and delete the rule afterwards.
- **The Function App:** list its outbound addresses (**READ-ONLY**) and add one rule per address:
  `az functionapp show -g rg-feemgmt -n func-feemgmt-dwbvgl --query possibleOutboundIpAddresses -o tsv`

Rules can take up to 5 minutes to apply. If an API call returns HTTP 500 with SQL error 40615, see section 11.1.

### 6.6 API Management (portal or REST)
Create in the portal (*API Management > APIs*). The original configuration used REST calls from a script that is not kept in the repository.

| Item | Value |
|---|---|
| API | name `fee-api`, display name "Fee Management API", **Web service URL** `https://func-feemgmt-dwbvgl.azurewebsites.net/api`, URL suffix `fee`, HTTPS only, **subscription required** (header `Ocp-Apim-Subscription-Key`) |
| Operations | `GET /students/me/fee`, `GET /students/{studentId}/fee`, `PATCH /students/{studentId}/fee` |
| Subscription | `fee-demo-key`, scope **this API only**, active. Copy the key from the portal when needed; never save it in the repository |
| Policy (API scope, inbound) | below |
```xml
<policies>
  <inbound>
    <base />
    <rate-limit calls="20" renewal-period="60" />
  </inbound>
  <backend><base /></backend>
  <outbound><base /></outbound>
  <on-error><base /></on-error>
</policies>
```
The Consumption tier supports `rate-limit` but not `rate-limit-by-key`. The policy was read back from the live service on 2026-12-05: `rate-limit` 20 / 60 s and no `validate-jwt`. APIM forwards the `Authorization` header unchanged, and the Function validates it.

---

## 7. Authentication and API setup

### 7.1 Entra ID (portal steps)
*Microsoft Entra ID > App registrations.* Both apps are single-tenant. The settings below describe what exists.

1. **`fee-management-api`** (the API): Application ID URI `api://<client-id>`; exposed scope **`access_as_user`**; manifest `requestedAccessTokenVersion` = `2`; app roles **`Student`** and **`Administrator`** (allowed member type Users/Groups); `fee-demo-client` pre-authorized for the scope.
2. **`fee-demo-client`**: public client (mobile and desktop platform), redirect URI `http://localhost`, API permission `fee-management-api / access_as_user`.
3. **Enterprise application `fee-management-api`**: *Assignment required* = Yes. Assign one test user the `Student` role and another the `Administrator` role.
4. **Map a student to a database row** (the API finds a student by the token's `oid`). **WRITES** one row. Run once with the student user's object ID:
   ```sql
   UPDATE dbo.Students SET EntraObjectId = '<student-user-object-id>' WHERE StudentID = 'S010' AND EntraObjectId IS NULL;
   ```

The API accepts **v2 tokens whose audience is the API app's client-ID GUID** (not the `api://...` URI) and requires the scope `access_as_user`.

### 7.2 Endpoints
Every call needs **both** a header `Ocp-Apim-Subscription-Key: <key>` (APIM) and `Authorization: Bearer <token>` (Function).

| Method and route (after `/fee`) | Role | Purpose |
|---|---|---|
| `GET /students/me/fee` | `Student` | Own fee record (student found through the token's `oid`) |
| `GET /students/{studentId}/fee` | `Administrator` | Any student's record |
| `PATCH /students/{studentId}/fee` | `Administrator` | Update `PaidAmount` and/or `DueDate`; any other field is rejected |

Status codes: 200, 400, 401 (APIM key or token), 403, 404, 409, 429 (APIM), 503 (database unavailable, with `Retry-After`), 500. Details: [architecture.md](architecture.md#74-status-codes).

### 7.3 Calling the API without printing secrets
The project tools sign in through the browser (Authorization Code + PKCE, scope `access_as_user`), keep the token in memory and print only status and fee fields. From `api`:
```powershell
# READ-ONLY. Set the key for this window only, then clear it afterwards
$env:APIM_SUBSCRIPTION_KEY = Read-Host "Paste APIM key"
.\.venv\Scripts\python.exe tools\deployed_api_check.py --role student --base-url https://apim-feemgmt-dwbvgl.azure-api.net/fee/
.\.venv\Scripts\python.exe tools\deployed_api_check.py --role admin   --base-url https://apim-feemgmt-dwbvgl.azure-api.net/fee/
Remove-Item Env:APIM_SUBSCRIPTION_KEY
```
Use the Student account for `--role student` and the Administrator account for `--role admin` (a `403` usually means the browser reused the wrong account). `--student-id <id>` is available for the admin role.

| Tool (from `api`) | Writes data? |
|---|---|
| `tools\deployed_api_check.py` | No |
| `tools\load_test_readonly.py` (`--plan` offline) | No |
| `tools\admin_update_demo.py` | **Yes**: S010, 40000 -> 41000 -> 40000 (auto-restored) |
| `tools\admin_interactive_update.py` | **Yes**: one record, only after you type `yes`; restores only if you type `restore` |

---

## 8. Configuration reference

Local values go in `api/local.settings.json` (git-ignored, under `Values`). In Azure they are **app settings** on `func-feemgmt-dwbvgl`. **Changing an app setting in Azure restarts the Function host** (wait about a minute). Locally, restart `func start`.

| Setting | Purpose | Required? | Format / default | Placeholder | Secret? |
|---|---|---|---|---|---|
| `FUNCTIONS_WORKER_RUNTIME` | Language worker | Yes | `python` | `python` | No |
| `FUNCTIONS_EXTENSION_VERSION` | Functions runtime | Set by Azure | `~4` | - | No |
| `AzureWebJobsStorage` | Storage for host and Durable state | Yes | Azure: set by Azure; local: emulator string | `<storage connection string>` | **Yes** |
| `SQL_CONNECTION_STRING` | Database connection | Yes | ODBC string, driver `ODBC Driver 18 for SQL Server`, encrypted | `Driver={ODBC Driver 18 for SQL Server};Server=tcp:<server>.database.windows.net,1433;Database=db-feemgmt;Uid=<login>;Pwd=<password>;Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;` | **Yes** |
| `ENTRA_TENANT_ID` | Tenant used to validate tokens | Yes | GUID | `<tenant-id>` | No |
| `ENTRA_API_AUDIENCE` | Expected token audience | Yes | The `fee-management-api` **client-ID GUID** | `<api-client-id>` | No |
| `ENTRA_ISSUER` | Expected issuer | Optional | Default: tenant v2 issuer | - | No |
| `ENTRA_JWKS_URI` | Signing-key URL | Optional | Default: tenant v2 key endpoint | - | No |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | Telemetry destination | Azure: yes | From `appi-feemgmt` | `<app insights connection string>` | **Yes** |
| `SMTP_HOST` | Email server | For reminders | `smtp.sendgrid.net` | `smtp.sendgrid.net` | No |
| `SMTP_PORT` | Email port (STARTTLS) | Optional | `587` | `587` | No |
| `SMTP_USER` | SMTP login | For reminders | For SendGrid literally `apikey` | `apikey` | No |
| `SMTP_PASSWORD` | SMTP password = SendGrid API key | For reminders | API key | `<sendgrid api key>` | **Yes** |
| `SMTP_FROM` | Sender address | For reminders | A **verified** SendGrid Single Sender | `<verified sender address>` | No |
| `REMINDER_TEST_RECIPIENT` | If set, **all** reminders go to this address | Optional (use for demos) | Email address | `<your test inbox>` | Personal data |
| `REMINDER_BATCH_LIMIT` | Maximum students per run | Optional | Integer 1-200; missing or invalid means **200** | `1` | No |
| `REMINDER_TIMER_ENABLED` | Timer starts a run only if exactly `true` | Optional | `true`, otherwise off | `false` | No |
| `AzureWebJobsDashboard` | Created by Azure; not used by the code | - | - | - | **Yes** |
| `APIM_SUBSCRIPTION_KEY` | **Not an app setting.** Environment variable read by the demo tools in your own PowerShell window | For tools via APIM | Key from the portal | `<subscription key>` | **Yes** |

**Setting them in Azure without printing them (WRITES).** Put the values in a temporary JSON file **outside** the repository and OneDrive, apply it, then delete it.
```powershell
& $az functionapp config appsettings set -g rg-feemgmt -n func-feemgmt-dwbvgl --settings "@C:\path\outside\repo\settings.json" --only-show-errors --query "[].name" -o tsv
```
`--query "[].name"` prints only setting **names**. To read one non-secret value (**READ-ONLY**), filter by name, for example `--query "[?name=='REMINDER_TIMER_ENABLED'].value" -o tsv`. Never list all settings unfiltered.

---

## 9. Reminder workflow setup and testing

### 9.1 How it works
`reminder_timer` runs daily at **03:30 UTC (09:00 India time)**, only if `REMINDER_TIMER_ENABLED` is exactly `true`. It starts `reminder_orchestrator`, which runs `get_overdue_students` (unpaid, due date before today (India date), has an email, no `Pending` or `Sent` `ReminderLog` row, oldest due date first, at most `REMINDER_BATCH_LIMIT`) and then `send_reminder_activity` per student: claim a `ReminderLog` row -> send through SendGrid SMTP -> mark `Sent` (or `Failed`). Activities retry 3 times (first retry after 5 s, back-off x2). `UNIQUE(StudentID, DueDateSnapshot)` prevents duplicates. The subject is "Fee payment reminder". If `REMINDER_TEST_RECIPIENT` is set, every email goes there.

### 9.2 Current configuration (read 2026-12-05)
`REMINDER_TIMER_ENABLED=true`, `REMINDER_BATCH_LIMIT=1`, `REMINDER_TEST_RECIPIENT` set. A daily run therefore sends at most one email to the test mailbox. Set `REMINDER_TIMER_ENABLED=false` to stop automatic runs.

### 9.3 Manual test
Trigger `reminder_timer` through the Functions admin endpoint. The project has no HTTP starter; do not call the orchestrator or activities directly. The timer guard still applies, so `REMINDER_TIMER_ENABLED` must be `true` in the running host.

### 9.4 Manual trigger procedure (WRITES: sends one real email to the test mailbox)
Read the keys into variables and never print them:
```powershell
$keys   = (& $az functionapp keys list -g rg-feemgmt -n func-feemgmt-dwbvgl -o json) -join "`n" | ConvertFrom-Json
$master = $keys.masterKey
$dt     = $keys.systemKeys.durabletask_extension     # Durable status key
$fn     = "https://func-feemgmt-dwbvgl.azurewebsites.net"
$since  = [DateTime]::UtcNow.AddSeconds(-5).ToString('o')

# WRITES / SENDS EMAIL: exactly one trigger. HTTP 202 means only "accepted".
(Invoke-WebRequest -Uri "$fn/admin/functions/reminder_timer" -Method Post -Headers @{ 'x-functions-key' = $master } -ContentType 'application/json' -Body '{}' -UseBasicParsing).StatusCode
```
A 202 alone is not proof. Wait 10-60 s, then confirm a new orchestration (**READ-ONLY**):
```powershell
try {
  Invoke-RestMethod -Uri "$fn/runtime/webhooks/durabletask/instances?code=$dt&createdTimeFrom=$([uri]::EscapeDataString($since))&top=5" -TimeoutSec 30 |
    Select-Object name, instanceId, runtimeStatus, createdTime, output
} catch { "status query failed: HTTP " + [int]$_.Exception.Response.StatusCode }
$keys = $null; $master = $null; $dt = $null
```
Expected: `reminder_orchestrator`, `Completed`, output like `{"found":1,"sent":1,"skipped":0,"failed":0}`. Do not retrigger repeatedly. Never use `-Verbose` and never type `$keys`, `$master` or `$dt` alone on a line.

### 9.5 Verifying a reminder (READ-ONLY)
- **Application Insights > Logs:** `traces | where message has "Reminder run" | order by timestamp desc` shows `Reminder run started: <instance id>`. `requests | where name == "send_reminder_activity"` shows the sends.
- **ReminderLog (SQL):** `SELECT StudentID, DueDateSnapshot, ReminderDate, Status, SentAt FROM dbo.ReminderLog ORDER BY ReminderID;` Expect `Status = 'Sent'` and `SentAt` set.
- **Mailbox:** check the test mailbox, including Spam, and SendGrid's Activity page. In the application, "Sent" means SendGrid accepted the message.

---

## 10. Verification and testing evidence

| Test | Method | Result | Notes |
|---|---|---|---|
| Offline unit tests | `.\.venv\Scripts\python.exe -m pytest -q` from `api` | **430 passed, 1 skipped** (2026-12-05) | Fakes, no network |
| Seed tool tests | `tests/test_seed_scale_students.py` (33, part of the 430) | IDs, validity, idempotency, rollback, dry-run, insert-only SQL | Offline fakes |
| Entra tokens, both roles | `tools/entra_pkce_check.py` (mock database) | Student 11/11, administrator 13/13 | Mock database |
| SQL through the repository | `tools/sql_connectivity_check.py` | Passed (read-only) | One-time |
| Deployed API via APIM, both roles | `tools/deployed_api_check.py` | Passed on several runs; student record and administrator lookup confirmed in the recorded demo | Needs SQL firewall access for the Function App |
| APIM key and rate limit | no key, wrong key, 25-call burst | 401 without a valid key; 429 after the 20-call limit | Policy re-read live 2026-12-05 |
| Role enforcement | Administrator account on the student route | 403 | Expected result |
| Admin update | `tools/admin_update_demo.py` (S010, restored) | Passed | Fictional record |
| Interactive admin update | `tools/admin_interactive_update.py` | Passed offline; live run shown in the recorded demo | - |
| **5,000 student records** | `seed_scale_students.py --verify` and `db/verify_student_count.sql` | **5,000 rows**, 0 duplicate IDs, 0 invalid amounts | Count and integrity |
| **Controlled load test** | `tools/load_test_readonly.py` through APIM, as Administrator | **30 sequential requests: 30 HTTP 200, 0 errors, 0 x 429**, all data correct. All 30: avg 809 ms, median 445, p95 796, max 11,243. Excluding the first (cold start): avg 449, median 442, p95 647, max 796 | Light sequential test; the APIM limit of 20 calls/60 s caps test size |
| Reminder workflow | Manual trigger (9.4) | Orchestrations completed (`found 1, sent 1`); `ReminderLog` rows `Sent`; email received (Spam folder) | Scheduled firing not yet observed |

---

## 11. Troubleshooting

### 11.1 HTTP 500 with SQL error 40615
**Symptom:** an API call returns HTTP 500, or a reminder run ends `Failed`. Application Insights shows: `Cannot open server '<server>' requested by the login. Client with IP address '<x.x.x.x>' is not allowed to access the server (40615)`.

**Cause:** the caller's address is not covered by a SQL firewall rule.

**Find the blocked IP** (Application Insights > Logs, **READ-ONLY**):
```kusto
exceptions | where timestamp > ago(30m) | where innermostMessage has "not allowed to access the server" | project timestamp, innermostMessage
```
**Fix:** add a single-IP rule for the reported address (section 6.5; a firewall change, so check the address first) and wait up to 5 minutes. Run a read-only check (`deployed_api_check.py`) before any demo.

### 11.2 Other problems
| Symptom | Likely cause and fix |
|---|---|
| Functions missing after publish, or host will not start | Missing dependency (check `requirements.txt` and the remote build output), missing `AzureWebJobsStorage`, or wrong Python version (must be 3.12) |
| `pyodbc` "Data source name not found" locally | Install ODBC Driver 18 for SQL Server |
| Seed or check tool: "database unavailable after retries" | Firewall rule missing for your IP, or the database is waking from AutoPause (retry after about a minute) |
| 401 from APIM | Subscription key missing or wrong (header `Ocp-Apim-Subscription-Key`); or `APIM_SUBSCRIPTION_KEY` is not set in this window |
| 401 from the Function | Token missing, expired, wrong audience (must be the API client-ID GUID), wrong tenant, or missing scope `access_as_user` |
| 403 | Wrong role (Student on an admin route, Administrator on `/me`), the browser reused the other account, or no student row is mapped to this identity |
| 404 | StudentID not found |
| 429 | APIM rate limit (20 calls per 60 s): wait 60 seconds |
| 503 or slow first call | Serverless database waking from AutoPause; retry after 30-60 s |
| Reminder trigger returns 202 but nothing starts | `REMINDER_TIMER_ENABLED` is not `true` in the **running** host (restart pending); look for "no run started" in the traces |
| Reminder orchestration `Failed` | Check the exception in Application Insights: firewall (11.1), SendGrid login rejected (key or verified sender), or database login |
| Email delayed or in Spam | Check Spam and SendGrid Activity; a new or personal sender address may be filtered. Do not resend |
| `az rest` crashes printing APIM policy text | Windows encoding issue; write output to a file with `--output-file` |
| `ConvertFrom-Json \| Where-Object` returns everything (PowerShell 5.1) | Assign the parsed JSON to a variable first. Never print raw app settings |

Useful queries (Application Insights > Logs): `requests | summarize count() by name, resultCode`, `exceptions | order by timestamp desc`, `traces | where message has "Reminder run"`.

---

## 12. Cost, secrets and cleanup

### 12.1 Cost
The deployment uses free and consumption-based services: the Azure SQL free offer (serverless, AutoPause when the allowance ends), Functions Consumption, APIM Consumption, and Application Insights / Log Analytics allowances. The Storage account may use a small amount of credit. Check Cost Management in the portal for current usage. Do not choose paid tiers or `BillOverUsage`.

### 12.2 Secret handling
Keep secrets only in Azure app settings and git-ignored local files. Do not paste them into chat or documents. If a secret was ever displayed, **rotate it**. Do not submit or share `.secrets/`, `api/.secrets/` or `api/local.settings.json` (it holds a connection-string value).

### 12.3 Cleanup
- Set `REMINDER_TIMER_ENABLED=false` when automatic reminders are not wanted.
- List the SQL firewall rules (6.5) and delete any that are no longer needed, such as temporary or Query-editor IP rules.
- Revoke the SendGrid API key and delete local secret files.
- When the project is no longer needed: `az group delete -n rg-feemgmt` (**WRITES**: removes everything in the resource group).

---

## 13. Limitations

- **Direct Function URL.** The Function App's own URL also accepts calls, bypassing API Management's key and rate limit. A valid Entra ID token is still required.
- **Database access hardening.** The application uses a SQL login rather than a managed identity. Because the Consumption plan's outbound addresses are not fixed, the SQL firewall includes the broad "Allow Azure services" rule alongside single-IP rules.
- **Storage account key.** This key was exposed in a terminal during development and has not been rotated. Rotating it requires updating the Function App's storage setting at the same time.
- **Reminders are configured for demonstration** (one student per run, redirected to one test mailbox). Only manually triggered runs are verified; the scheduled 03:30 UTC firing has not yet been observed.
- **Setup is documented, not scripted.** The API Management and Entra ID steps and the resource-creation commands are described here but not provided as infrastructure-as-code, and the creation commands were not re-run for this guide.
