\set ON_ERROR_STOP on

BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'shopsphere_collector') THEN
        CREATE ROLE shopsphere_collector NOLOGIN;
    END IF;
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO shopsphere_collector', current_database());
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO shopsphere_collector;
ALTER ROLE shopsphere_collector SET default_transaction_read_only = on;

\getenv collector_password DEMO_COLLECTOR_PASSWORD
\if :{?collector_password}
SELECT length(:'collector_password') > 0 AS configure_login \gset
\if :configure_login
ALTER ROLE shopsphere_collector LOGIN PASSWORD :'collector_password';
\endif
\endif

COMMIT;
