-- Step 4, contract: remove the old column only after the removal review in
-- fixtures/staged-rename/steps.json. MigrationGuard still reports DROP COLUMN as
-- HIGH. The review evidence decides whether an owner approves the exception.
ALTER TABLE public.users DROP COLUMN email;
DROP TRIGGER users_sync_email ON public.users;
DROP FUNCTION public.users_sync_email();
