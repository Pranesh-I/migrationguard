-- PostgreSQL can apply this conversion, but callers expecting text get binary data.
ALTER TABLE public.users ALTER COLUMN email TYPE bytea USING convert_to(email, 'UTF8');
