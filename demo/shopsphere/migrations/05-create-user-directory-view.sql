-- PostgreSQL supports views. This case exercises MigrationGuard's unsupported DDL handling.
CREATE VIEW public.user_directory AS SELECT id, email FROM public.users;
