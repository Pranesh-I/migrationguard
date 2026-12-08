-- Copy email to email_address for at most 500 rows. Run it repeatedly until it updates
-- 0 rows. Each run is its own short transaction, so it can stop and resume at any point.
-- SKIP LOCKED leaves rows that application writers hold, and the next run picks them up.
UPDATE public.users AS target
SET email_address = target.email
WHERE target.id IN (
    SELECT id FROM public.users
    WHERE email_address IS DISTINCT FROM email
    ORDER BY id
    LIMIT 500
    FOR UPDATE SKIP LOCKED
);
