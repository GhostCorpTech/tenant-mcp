-- Accounts for the sign-in page in front of Hydra. A client's own directory replaces this table.

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'idp_app') THEN
    CREATE ROLE idp_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

CREATE SCHEMA idp;
CREATE TABLE idp.users (
  username      text PRIMARY KEY,
  password_hash text NOT NULL,
  subject       text NOT NULL UNIQUE,
  company       text NOT NULL,
  -- The most this person may grant to an application.
  scopes        text[] NOT NULL
);
GRANT USAGE ON SCHEMA idp TO idp_app;
GRANT SELECT ON idp.users TO idp_app;
