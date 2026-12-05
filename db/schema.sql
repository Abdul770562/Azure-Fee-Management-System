/* =====================================================================
   Fee Management System - schema (Azure SQL Database / SQL Server)
   Source: course assignment (Task 1) + docs/architecture.md section 5.
   Idempotent: safe to re-run; creates only what is missing; never drops.
   NOT yet applied to Azure. Contains no data, credentials or secrets.
   ===================================================================== */
SET NOCOUNT ON;
SET QUOTED_IDENTIFIER ON;   -- required by filtered indexes
GO

/* ---------- Students (assignment columns + approved additions) ---------- */
IF OBJECT_ID(N'dbo.Students', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Students
    (
        StudentID      VARCHAR(20)      NOT NULL,           -- assignment; immutable business key
        Name           NVARCHAR(100)    NOT NULL,           -- assignment
        Course         NVARCHAR(100)    NOT NULL,           -- assignment
        TotalFee       DECIMAL(12,2)    NOT NULL,           -- assignment
        PaidAmount     DECIMAL(12,2)    NOT NULL
                       CONSTRAINT DF_Students_PaidAmount DEFAULT (0),   -- assignment
        DueDate        DATE             NOT NULL,           -- assignment
        Email          NVARCHAR(254)    NULL,               -- approved addition (reminders)
        EntraObjectId  UNIQUEIDENTIFIER NULL,               -- approved addition (token oid -> student)
        CONSTRAINT PK_Students PRIMARY KEY CLUSTERED (StudentID),
        CONSTRAINT CK_Students_StudentID_NotBlank CHECK (LEN(LTRIM(RTRIM(StudentID))) > 0),
        CONSTRAINT CK_Students_Name_NotBlank      CHECK (LEN(LTRIM(RTRIM(Name))) > 0),
        CONSTRAINT CK_Students_Course_NotBlank    CHECK (LEN(LTRIM(RTRIM(Course))) > 0),
        CONSTRAINT CK_Students_TotalFee_NonNeg    CHECK (TotalFee >= 0),
        CONSTRAINT CK_Students_PaidAmount_NonNeg  CHECK (PaidAmount >= 0),
        CONSTRAINT CK_Students_Paid_LE_Total      CHECK (PaidAmount <= TotalFee),
        CONSTRAINT CK_Students_Email_Format       CHECK (Email IS NULL OR (Email LIKE N'_%@_%._%' AND Email NOT LIKE N'% %' AND Email NOT LIKE N'%@%@%'))
    );
END
GO

/* One Entra identity per student (unique). E-mail is NOT unique: several students may
   share a guardian address for reminders; IX_Students_Email below is a plain lookup index. */
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_Students_EntraObjectId' AND object_id = OBJECT_ID(N'dbo.Students'))
    CREATE UNIQUE NONCLUSTERED INDEX UX_Students_EntraObjectId
        ON dbo.Students (EntraObjectId) WHERE EntraObjectId IS NOT NULL;
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Students_Email' AND object_id = OBJECT_ID(N'dbo.Students'))
    CREATE NONCLUSTERED INDEX IX_Students_Email
        ON dbo.Students (Email) WHERE Email IS NOT NULL;
GO
/* Overdue/reminder query: range seek on DueDate, covering the columns it reads */
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_Students_DueDate' AND object_id = OBJECT_ID(N'dbo.Students'))
    CREATE NONCLUSTERED INDEX IX_Students_DueDate
        ON dbo.Students (DueDate)
        INCLUDE (TotalFee, PaidAmount, Name, Email);
GO

/* ---------- Administrators (assignment columns + approved mapping) ---------- */
IF OBJECT_ID(N'dbo.Administrators', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Administrators
    (
        AdminID        VARCHAR(20)      NOT NULL,           -- assignment
        Name           NVARCHAR(100)    NOT NULL,           -- assignment
        Role           NVARCHAR(50)     NOT NULL,           -- assignment; descriptive label only
        EntraObjectId  UNIQUEIDENTIFIER NULL,               -- approved addition (token oid -> admin)
        CONSTRAINT PK_Administrators PRIMARY KEY CLUSTERED (AdminID),
        CONSTRAINT CK_Administrators_AdminID_NotBlank CHECK (LEN(LTRIM(RTRIM(AdminID))) > 0),
        CONSTRAINT CK_Administrators_Name_NotBlank    CHECK (LEN(LTRIM(RTRIM(Name))) > 0),
        CONSTRAINT CK_Administrators_Role_NotBlank    CHECK (LEN(LTRIM(RTRIM(Role))) > 0)
    );
END
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'UX_Administrators_EntraObjectId' AND object_id = OBJECT_ID(N'dbo.Administrators'))
    CREATE UNIQUE NONCLUSTERED INDEX UX_Administrators_EntraObjectId
        ON dbo.Administrators (EntraObjectId) WHERE EntraObjectId IS NOT NULL;
GO

/* ---------- ReminderLog (duplicate-prevention) ---------- */
IF OBJECT_ID(N'dbo.ReminderLog', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.ReminderLog
    (
        ReminderID       BIGINT IDENTITY(1,1) NOT NULL,
        StudentID        VARCHAR(20)      NOT NULL,
        DueDateSnapshot  DATE             NOT NULL,          -- the DueDate this reminder was about
        ReminderDate     DATE             NOT NULL,          -- day the reminder was processed (informational)
        Status           VARCHAR(10)      NOT NULL
                         CONSTRAINT DF_ReminderLog_Status DEFAULT ('Pending'),
        SentAt           DATETIME2(0)     NULL,              -- NOT NULL only when Status = 'Sent'
        CONSTRAINT PK_ReminderLog PRIMARY KEY CLUSTERED (ReminderID),
        CONSTRAINT FK_ReminderLog_Students FOREIGN KEY (StudentID)
            REFERENCES dbo.Students (StudentID),             -- no cascade: history is never silently deleted
        CONSTRAINT CK_ReminderLog_Status CHECK (Status IN ('Pending','Sent','Failed')),
        CONSTRAINT CK_ReminderLog_SentAt CHECK ((Status = 'Sent' AND SentAt IS NOT NULL) OR (Status <> 'Sent' AND SentAt IS NULL)),
        /* Duplicate prevention (architecture.md section 6): ONE reminder per student per due-date cycle.
           Changing a student's DueDate starts a new cycle (new DueDateSnapshot). ReminderDate is
           informational only (the day the reminder was processed). */
        CONSTRAINT UQ_ReminderLog_Student_DueCycle UNIQUE (StudentID, DueDateSnapshot)
    );
END
GO
