-- Creates a least-privilege modification account for confirmed write/DDL operations.
-- Separate from the SELECT-only account (database/create_readonly_user.sql).
-- 1. Replace the password below (and use the same value in your .env as WRITE_DB_PASSWORD).
-- 2. Run as an administrative user:  mysql -u root -p < database/create_write_user.sql
CREATE USER IF NOT EXISTS 'sql_assistant_rw'@'%' IDENTIFIED BY 'CHANGE_ME_write_password';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX ON company_db.* TO 'sql_assistant_rw'@'%';
FLUSH PRIVILEGES;
-- Verify with:  SHOW GRANTS FOR 'sql_assistant_rw'@'%';
