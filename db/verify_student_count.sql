/* READ-ONLY verification of the 5,000-record requirement (SELECTs only; changes nothing).
   Run in the portal Query editor / sqlcmd against db-feemgmt. Contains no data or secrets. */
SET NOCOUNT ON;
DECLARE @Today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE N'India Standard Time' AS DATE);

SELECT COUNT(*) AS TotalStudents,                                           -- expect >= 5000
       SUM(CASE WHEN StudentID LIKE 'SG%' THEN 1 ELSE 0 END) AS GeneratedStudents,
       SUM(CASE WHEN StudentID LIKE 'S0[0-2][0-9]' THEN 1 ELSE 0 END) AS OriginalSampleStudents  -- expect 24
FROM dbo.Students;

SELECT CASE WHEN PaidAmount >= TotalFee THEN 'Paid'
            WHEN DueDate < @Today THEN 'Overdue'
            ELSE 'Partially Paid' END AS Status, COUNT(*) AS Cnt
FROM dbo.Students
GROUP BY CASE WHEN PaidAmount >= TotalFee THEN 'Paid'
              WHEN DueDate < @Today THEN 'Overdue'
              ELSE 'Partially Paid' END;

SELECT COUNT(*) AS DuplicateIDs FROM (SELECT StudentID FROM dbo.Students GROUP BY StudentID HAVING COUNT(*) > 1) d;  -- expect 0
SELECT COUNT(*) AS ReminderLogRows FROM dbo.ReminderLog;                    -- the seed must not change this
