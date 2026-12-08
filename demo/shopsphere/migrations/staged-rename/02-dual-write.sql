-- Step 2, dual write: keep email and email_address identical while user-v1 (writes
-- only email) and user-v2 (writes only email_address) run side by side. The trigger
-- copies whichever column a writer changed and rejects writes that set them apart.
-- Existing rows are copied afterwards by fixtures/staged-rename/backfill-batch.sql.
CREATE FUNCTION public.users_sync_email() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.email := coalesce(NEW.email, NEW.email_address);
        NEW.email_address := coalesce(NEW.email_address, NEW.email);
    ELSIF NEW.email IS DISTINCT FROM OLD.email
            AND NEW.email_address IS NOT DISTINCT FROM OLD.email_address THEN
        NEW.email_address := NEW.email;
    ELSIF NEW.email_address IS DISTINCT FROM OLD.email_address
            AND NEW.email IS NOT DISTINCT FROM OLD.email THEN
        NEW.email := NEW.email_address;
    END IF;
    IF NEW.email IS DISTINCT FROM NEW.email_address THEN
        RAISE EXCEPTION 'email and email_address must match during the staged rename'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER users_sync_email
BEFORE INSERT OR UPDATE ON public.users
FOR EACH ROW EXECUTE FUNCTION public.users_sync_email();
