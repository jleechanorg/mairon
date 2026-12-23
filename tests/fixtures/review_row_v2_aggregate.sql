-- Apply after review_row_v2.sql. Synthetic raw fields within all per-field
-- bounds, with JSON escaping sufficient to reach exactly 512 KiB.
DELETE FROM message_attachment_join;
DELETE FROM attachment;
WITH RECURSIVE ids(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM ids WHERE n<21)
INSERT INTO attachment(ROWID,transfer_name)
SELECT n,replace(hex(zeroblob(2048)),'0',char(1)) FROM ids;
-- All ASCII controls, DEL, Unicode line/paragraph separators, and distinct
-- NFC/NFD spellings. No normalization, slash escaping or ASCII-only encoding.
INSERT INTO attachment(ROWID,transfer_name,filename,total_bytes)
VALUES (22,char(0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,127,8232,8233,233,32,101,769,32,34,32,92),
        replace(hex(zeroblob(618)),'0',char(1))||'xx',0);
INSERT INTO message_attachment_join SELECT 7,ROWID FROM attachment ORDER BY ROWID DESC;
