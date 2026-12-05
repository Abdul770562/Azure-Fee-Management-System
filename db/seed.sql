/* =====================================================================
   Fee Management System - sample data (FICTIONAL; no real personal data)
   Targets db/schema.sql. NOT yet applied to Azure. No secrets.
   Safe to re-run: each row is inserted only if its key does not exist yet
   (existing rows are never updated). Entra identity columns are left NULL.
   Due dates are RELATIVE to today's INDIA-LOCAL business date (India Standard
   Time, UTC+05:30), so the overdue / not-overdue mix is preserved whenever it
   is applied. The same IST date is used by the check queries at the end.
   Status rule (docs/architecture.md section 4, an interpretation):
     Paid           : PaidAmount >= TotalFee
     Overdue        : PaidAmount <  TotalFee AND DueDate < today
     Partially Paid : everything else (incl. zero paid, not yet due)
   Emails use reserved example.com / example.org domains. S004 and S005
   deliberately share a guardian address (rao.family@example.org).
   ===================================================================== */
SET NOCOUNT ON;
SET QUOTED_IDENTIFIER ON;
SET XACT_ABORT ON;
GO

DECLARE @Today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE N'India Standard Time' AS DATE);

BEGIN TRY
BEGIN TRANSACTION;

INSERT INTO dbo.Students (StudentID, Name, Course, TotalFee, PaidAmount, DueDate, Email, EntraObjectId)
SELECT v.StudentID, v.Name, v.Course, v.TotalFee, v.PaidAmount, DATEADD(DAY, v.DueOffsetDays, @Today), v.Email, NULL
FROM (VALUES
        (N'S001', N'Aarav Mehta', N'B.Sc Computer Science', 85000.00, 85000.00,  -60, N'aarav.mehta@example.com'),
        (N'S002', N'Diya Nair', N'B.Com', 60000.00, 60000.00,  -45, N'diya.nair@example.com'),
        (N'S003', N'Kabir Sethi', N'BBA', 90000.00, 90000.00,   10, N'kabir.sethi@example.com'),
        (N'S004', N'Ishita Rao', N'M.Sc Data Science', 120000.00, 120000.00,   25, N'rao.family@example.org'),
        (N'S005', N'Rohan Rao', N'B.Tech Mechanical', 110000.00, 110000.00,  -10, N'rao.family@example.org'),
        (N'S006', N'Sana Qureshi', N'MBA', 150000.00, 150000.00,   40, N'sana.qureshi@example.com'),
        (N'S007', N'Vihaan Kapoor', N'B.A. Economics', 55000.00, 0.00,   -5, N'vihaan.kapoor@example.com'),
        (N'S008', N'Anaya Joshi', N'B.Tech Electronics', 105000.00, 0.00,  -20, N'anaya.joshi@example.com'),
        (N'S009', N'Arjun Bhatt', N'BBA', 90000.00, 0.00,  -90, N'arjun.bhatt@example.com'),
        (N'S010', N'Meher Singh', N'B.Sc Computer Science', 85000.00, 40000.00,   -3, N'meher.singh@example.com'),
        (N'S011', N'Reyansh Das', N'B.Com', 60000.00, 25000.00,  -15, N'reyansh.das@example.com'),
        (N'S012', N'Tara Iyer', N'MBA', 150000.00, 100000.00,  -30, N'tara.iyer@example.com'),
        (N'S013', N'Yash Malhotra', N'B.Tech Mechanical', 110000.00, 55000.00,  -45, N'yash.malhotra@example.com'),
        (N'S014', N'Nisha Verma', N'M.Sc Data Science', 120000.00, 30000.00, -120, N'nisha.verma@example.com'),
        (N'S015', N'Advait Kulkarni', N'B.A. Economics', 55000.00, 20000.00,    7, N'advait.kulkarni@example.com'),
        (N'S016', N'Myra Pillai', N'B.Tech Electronics', 105000.00, 50000.00,   14, N'myra.pillai@example.com'),
        (N'S017', N'Samar Chopra', N'BBA', 90000.00, 45000.00,   30, N'samar.chopra@example.com'),
        (N'S018', N'Zoya Khan', N'B.Sc Computer Science', 85000.00, 60000.00,   60, N'zoya.khan@example.com'),
        (N'S019', N'Dev Agarwal', N'B.Com', 60000.00, 0.00,    5, N'dev.agarwal@example.com'),
        (N'S020', N'Kiara Menon', N'MBA', 150000.00, 0.00,   20, N'kiara.menon@example.com'),
        (N'S021', N'Neil Fernandes', N'B.Tech Mechanical', 110000.00, 0.00,   45, N'neil.fernandes@example.com'),
        (N'S022', N'Pari Desai', N'M.Sc Data Science', 120000.00, 0.00,    0, N'pari.desai@example.com'),
        (N'S023', N'Ayaan Bose', N'B.A. Economics', 55000.00, 54999.00,   -1, N'ayaan.bose@example.com'),
        (N'S024', N'Lavanya Reddy', N'B.Tech Electronics', 105000.00, 52500.00,    1, N'lavanya.reddy@example.com')
) AS v (StudentID, Name, Course, TotalFee, PaidAmount, DueOffsetDays, Email)
WHERE NOT EXISTS (SELECT 1 FROM dbo.Students s WHERE s.StudentID = v.StudentID);

INSERT INTO dbo.Administrators (AdminID, Name, Role, EntraObjectId)
SELECT v.AdminID, v.Name, v.Role, NULL
FROM (VALUES
        ('A001', N'Meera Kulkarni', N'Fee Administrator'),
        ('A002', N'Rahul Banerjee', N'Accounts Manager'),
        ('A003', N'Farah Siddiqui', N'Registrar')
) AS v (AdminID, Name, Role)
WHERE NOT EXISTS (SELECT 1 FROM dbo.Administrators a WHERE a.AdminID = v.AdminID);

COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;   -- all-or-nothing: no partial seed
    THROW;                                      -- re-raise the original error
END CATCH;
GO

/* Quick check after applying (read-only): expect 24 students / 3 admins; Paid 6, Overdue 9, Partially Paid 9 */
DECLARE @Today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE N'India Standard Time' AS DATE);
SELECT COUNT(*) AS Students FROM dbo.Students;
SELECT COUNT(*) AS Administrators FROM dbo.Administrators;
SELECT CASE WHEN PaidAmount >= TotalFee THEN 'Paid'
            WHEN DueDate < @Today THEN 'Overdue'
            ELSE 'Partially Paid' END AS Status, COUNT(*) AS Cnt
FROM dbo.Students GROUP BY CASE WHEN PaidAmount >= TotalFee THEN 'Paid'
            WHEN DueDate < @Today THEN 'Overdue'
            ELSE 'Partially Paid' END;
GO
