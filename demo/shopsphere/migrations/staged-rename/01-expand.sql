-- Step 1, expand: add the new column beside the old one. Nullable with no default,
-- so it is a metadata-only change and existing readers and writers keep working.
ALTER TABLE public.users ADD COLUMN email_address text;
