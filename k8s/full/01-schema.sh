#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv reader FEATURE_DB_USER
\getenv reader_password FEATURE_DB_PASSWORD
CREATE ROLE :"reader" LOGIN PASSWORD :'reader_password';
CREATE TABLE public.digit_features (
  feature_id text PRIMARY KEY,
  pixels jsonb NOT NULL CHECK (
    jsonb_typeof(pixels) = 'array' AND jsonb_array_length(pixels) = 784
  )
);
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"reader";
GRANT SELECT ON public.digit_features TO :"reader";
SQL
