-- Reconciliation invariant for the staged rename. Every count except total_users must
-- be 0 before the reader switch, and must stay 0 until the contract step.
SELECT
    count(*) AS total_users,
    count(*) FILTER (WHERE email_address IS NULL) AS missing_email_address,
    count(*) FILTER (WHERE email_address IS DISTINCT FROM email) AS unsynchronized_rows,
    count(email_address) - count(DISTINCT email_address) AS duplicate_email_address
FROM public.users;
