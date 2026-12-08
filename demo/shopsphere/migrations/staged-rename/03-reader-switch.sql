-- Step 3, reader switch: run only after the backfill invariants report zero
-- differences. email_address takes on the guarantees readers rely on from email.
-- user-v2 and order-v2 then read email_address. Both columns stay in sync for the
-- rollback window, so redeploying user-v1 or order-v1 is still safe.
ALTER TABLE public.users ALTER COLUMN email_address SET NOT NULL;
ALTER TABLE public.users ADD CONSTRAINT users_email_address_key UNIQUE (email_address);
