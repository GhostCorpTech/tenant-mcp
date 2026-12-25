-- Public demo: access keys, daily limits, temporary workspaces.

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'demo_app') THEN
    CREATE ROLE demo_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

CREATE SCHEMA demo;

CREATE TABLE demo.keys (
  id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  key_hash    text NOT NULL UNIQUE,  -- SHA-256; the key itself is shown once and not stored
  label       text NOT NULL,
  daily_limit integer NOT NULL CHECK (daily_limit > 0),
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL,
  revoked_at  timestamptz
);

-- key_id 0 is the whole server, which makes both limits one and the same check.
CREATE TABLE demo.usage (
  key_id integer NOT NULL,
  day    date NOT NULL,
  runs   integer NOT NULL DEFAULT 0,
  PRIMARY KEY (key_id, day)
);
CREATE TABLE demo.spending (
  day date PRIMARY KEY,
  usd double precision NOT NULL DEFAULT 0
);
CREATE TABLE demo.failed_attempts (
  ip      inet PRIMARY KEY,
  since   timestamptz NOT NULL,
  attempts integer NOT NULL
);

CREATE TABLE demo.workspaces (
  key_id        integer NOT NULL REFERENCES demo.keys (id) ON DELETE CASCADE,
  -- main: the visitor's company; left and right: the two copies of a comparison.
  slot          text NOT NULL CHECK (slot IN ('main', 'left', 'right')),
  tenant_id     uuid NOT NULL,
  client_id     text NOT NULL,
  client_secret text NOT NULL,
  locale        text NOT NULL,
  expires_at    timestamptz NOT NULL,
  PRIMARY KEY (key_id, slot)
);

GRANT USAGE ON SCHEMA demo TO demo_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA demo TO demo_app;
-- The demo creates and drops companies, so it also logs in as crm_admin. The MCP server does not.
