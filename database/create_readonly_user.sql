-- Creates a SELECT-only account for the application.
-- 1. Replace the password below (and use the same value in your .env as DB_PASSWORD).
-- 2. Run as an administrative user:  mysql -u root -p < database/create_readonly_user.sql
CREATE USER IF NOT EXISTS 'sql_assistant_ro'@'%' IDENTIFIED BY 'CHANGE_ME_readonly_password';
GRANT SELECT ON company_db.* TO 'sql_assistant_ro'@'%';
FLUSH PRIVILEGES;
-- Verify with:  SHOW GRANTS FOR 'sql_assistant_ro'@'%';
