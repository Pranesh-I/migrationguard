#!/bin/sh
set -eu

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv database POSTGRES_DB
\getenv runtime_password PLATFORM_RUNTIME_PASSWORD
\getenv migration_password PLATFORM_MIGRATION_PASSWORD

CREATE ROLE migrationguard_runtime LOGIN PASSWORD :'runtime_password';
CREATE ROLE migrationguard_migrator LOGIN PASSWORD :'migration_password';
ALTER DATABASE :"database" OWNER TO migrationguard_migrator;
REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database" TO migrationguard_runtime;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO migrationguard_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE migrationguard_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO migrationguard_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE migrationguard_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO migrationguard_runtime;
SQL
