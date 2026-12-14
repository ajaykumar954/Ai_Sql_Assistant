#!/bin/bash
# Runs inside the MySQL container on first start (after schema.sql and sample_data.sql).
# Creates the SELECT-only application user from environment variables.
set -euo pipefail
mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS '${READONLY_DB_USER}'@'%' IDENTIFIED BY '${READONLY_DB_PASSWORD}';
GRANT SELECT ON company_db.* TO '${READONLY_DB_USER}'@'%';
FLUSH PRIVILEGES;
SQL
