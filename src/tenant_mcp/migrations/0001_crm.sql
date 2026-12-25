-- CRM core. Runs as the migration user, which is never used to serve requests.
--
-- crm_app    serves requests: owns nothing, cannot bypass row-level security.
-- crm_admin  provisions tenants (seeding, demo workspaces). Never given to the MCP server.

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'crm_app') THEN
    CREATE ROLE crm_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'crm_admin') THEN
    CREATE ROLE crm_admin LOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE;
  END IF;
END $$;

CREATE SCHEMA crm;
GRANT USAGE ON SCHEMA crm TO crm_app, crm_admin;

CREATE TYPE crm.deal_stage AS ENUM
  ('lead', 'qualified', 'proposal', 'negotiation', 'won', 'lost');

CREATE TABLE crm.tenants (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name        text NOT NULL,
  currency    text NOT NULL DEFAULT 'USD',
  -- Freezes "today" for reproducible evaluation runs; NULL means the real date.
  frozen_date date,
  expires_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- Which tenant a token subject belongs to. The tenant is never taken from a tool argument
-- or a token claim: it is looked up here on every request, so removing a row cuts access off
-- immediately, before the token expires.
CREATE TABLE crm.members (
  subject    text PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON crm.members (tenant_id);

-- Foreign keys below are composite on purpose. Postgres checks foreign keys with row-level
-- security bypassed, so a plain "company_id REFERENCES companies (id)" would let one tenant
-- link to another tenant's row and learn from the error whether that row exists.

CREATE TABLE crm.companies (
  id         bigint GENERATED ALWAYS AS IDENTITY (START 1001) PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  name       text NOT NULL CHECK (name <> ''),
  industry   text,
  city       text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);

CREATE TABLE crm.contacts (
  id         bigint GENERATED ALWAYS AS IDENTITY (START 1001) PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  company_id bigint,
  first_name text NOT NULL CHECK (first_name <> ''),
  last_name  text NOT NULL,
  position   text,
  email      text,
  phone      text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CONSTRAINT contacts_company_fk FOREIGN KEY (tenant_id, company_id)
    REFERENCES crm.companies (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON crm.contacts (tenant_id, company_id);

CREATE TABLE crm.deals (
  id         bigint GENERATED ALWAYS AS IDENTITY (START 1001) PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  company_id bigint NOT NULL,
  contact_id bigint,
  title      text NOT NULL CHECK (title <> ''),
  amount     numeric(14, 2) NOT NULL DEFAULT 0 CHECK (amount >= 0),
  stage      crm.deal_stage NOT NULL DEFAULT 'lead',
  close_date date,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CONSTRAINT deals_company_fk FOREIGN KEY (tenant_id, company_id)
    REFERENCES crm.companies (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT deals_contact_fk FOREIGN KEY (tenant_id, contact_id)
    REFERENCES crm.contacts (tenant_id, id) ON DELETE SET NULL (contact_id)
);
CREATE INDEX ON crm.deals (tenant_id, company_id);
CREATE INDEX ON crm.deals (tenant_id, contact_id);
CREATE INDEX ON crm.deals (tenant_id, stage);

CREATE TABLE crm.tasks (
  id         bigint GENERATED ALWAYS AS IDENTITY (START 1001) PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  deal_id    bigint,
  contact_id bigint,
  title      text NOT NULL CHECK (title <> ''),
  due_date   date,
  done       boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CONSTRAINT tasks_deal_fk FOREIGN KEY (tenant_id, deal_id)
    REFERENCES crm.deals (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT tasks_contact_fk FOREIGN KEY (tenant_id, contact_id)
    REFERENCES crm.contacts (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON crm.tasks (tenant_id, deal_id);
CREATE INDEX ON crm.tasks (tenant_id, contact_id);
CREATE INDEX ON crm.tasks (tenant_id, due_date) WHERE NOT done;

CREATE TABLE crm.notes (
  id         bigint GENERATED ALWAYS AS IDENTITY (START 1001) PRIMARY KEY,
  tenant_id  uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  company_id bigint,
  contact_id bigint,
  deal_id    bigint,
  body       text NOT NULL CHECK (body <> ''),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CONSTRAINT notes_one_parent CHECK (num_nonnulls(company_id, contact_id, deal_id) = 1),
  CONSTRAINT notes_company_fk FOREIGN KEY (tenant_id, company_id)
    REFERENCES crm.companies (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT notes_contact_fk FOREIGN KEY (tenant_id, contact_id)
    REFERENCES crm.contacts (tenant_id, id) ON DELETE CASCADE,
  CONSTRAINT notes_deal_fk FOREIGN KEY (tenant_id, deal_id)
    REFERENCES crm.deals (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON crm.notes (tenant_id, company_id);
CREATE INDEX ON crm.notes (tenant_id, contact_id);
CREATE INDEX ON crm.notes (tenant_id, deal_id);

-- No tenant set: NULL, and a comparison with NULL matches no rows. Fails closed.
CREATE FUNCTION crm.current_tenant() RETURNS uuid
  LANGUAGE sql STABLE PARALLEL SAFE
  RETURN nullif(current_setting('app.tenant_id', true), '')::uuid;

-- Binds the current transaction to the caller's tenant and returns it. The settings are
-- transaction-local (third argument of set_config), so a pooled connection carries nothing
-- over to the next request.
CREATE FUNCTION crm.bind_subject(p_subject text)
  RETURNS TABLE (tenant_id uuid, name text, currency text, today date)
  LANGUAGE plpgsql
AS $$
DECLARE
  v_tenant uuid;
BEGIN
  PERFORM set_config('app.subject', p_subject, true);
  SELECT m.tenant_id INTO v_tenant FROM crm.members m WHERE m.subject = p_subject;
  PERFORM set_config('app.tenant_id', coalesce(v_tenant::text, ''), true);
  RETURN QUERY
    SELECT t.id, t.name, t.currency, coalesce(t.frozen_date, current_date)
    FROM crm.tenants t
    WHERE t.id = v_tenant AND (t.expires_at IS NULL OR t.expires_at > now());
END $$;

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['companies', 'contacts', 'deals', 'tasks', 'notes'] LOOP
    EXECUTE format('ALTER TABLE crm.%I ENABLE ROW LEVEL SECURITY', t);
    -- FORCE: without it the table owner is exempt.
    EXECUTE format('ALTER TABLE crm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON crm.%I
         USING (tenant_id = crm.current_tenant())
         WITH CHECK (tenant_id = crm.current_tenant())', t);
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON crm.%I TO crm_app', t);
  END LOOP;
END $$;

ALTER TABLE crm.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE crm.tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY own_tenant ON crm.tenants USING (id = crm.current_tenant());
ALTER TABLE crm.members ENABLE ROW LEVEL SECURITY;
ALTER TABLE crm.members FORCE ROW LEVEL SECURITY;
CREATE POLICY own_membership ON crm.members
  USING (subject = current_setting('app.subject', true));
GRANT SELECT ON crm.tenants, crm.members TO crm_app;

GRANT ALL ON ALL TABLES IN SCHEMA crm TO crm_admin;
