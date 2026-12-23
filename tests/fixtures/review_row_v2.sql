-- Synthetic shared SQLite native row only; no personal data or live paths.
CREATE TABLE chat(chat_identifier,service_name,style,guid);
CREATE TABLE handle(id);
CREATE TABLE message(guid,date,is_from_me,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,date_retracted,handle_id,associated_message_type,associated_message_guid,associated_message_emoji,is_sent,error,service);
CREATE TABLE chat_message_join(chat_id,message_id);
CREATE TABLE attachment(transfer_name,filename,mime_type,total_bytes);
CREATE TABLE message_attachment_join(message_id,attachment_id);
INSERT INTO chat VALUES ('+12025550103','iMessage',45,'synthetic-review-v2');
INSERT INTO handle VALUES ('+12025550103');
INSERT INTO message(ROWID,guid,date,is_from_me,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,date_retracted,handle_id,associated_message_type,associated_message_guid,associated_message_emoji,is_sent,error,service)
VALUES (7,'review-v2-fixture',2,0,'Synthetic Unicode review 🌱',NULL,NULL,1,0,0,1,0,NULL,NULL,1,0,'iMessage');
INSERT INTO chat_message_join VALUES (1,7);
-- Deliberately insert out of numeric order; null, empty, explicit zero differ.
INSERT INTO attachment(ROWID,transfer_name,filename,mime_type,total_bytes)
VALUES (30,NULL,'',NULL,9223372036854775807),
       (10,'',NULL,'application/octet-stream',0),
       (2,'写真✨'||char(10)||'quote".png','/synthetic/private/画像.png','IMAGE/PNG',NULL);
INSERT INTO message_attachment_join VALUES (7,30),(7,2),(7,10);
