-- What the server keeps about requests: audit log, results of writes for safe retries, and the
-- per-tenant rate limit shared by all replicas.

CREATE TABLE crm.audit_log (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  at          timestamptz NOT NULL DEFAULT now(),
  subject     text NOT NULL,
  client_id   text NOT NULL,
  tool        text NOT NULL,
  outcome     text NOT NULL,
  -- Record ids and argument names only. Values of CRM fields never get here.
  details     jsonb NOT NULL DEFAULT '{}',
  trace_id    text,
  duration_ms integer NOT NULL
);
CREATE INDEX ON crm.audit_log (tenant_id, id DESC);

CREATE TABLE crm.write_results (
  tenant_id    uuid NOT NULL REFERENCES crm.tenants (id) ON DELETE CASCADE,
  subject      text NOT NULL,
  key          text NOT NULL,
  request_hash text NOT NULL,
  -- NULL while the first request is still running.
  response     jsonb,
  expires_at   timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, subject, key)
);
CREATE INDEX ON crm.write_results (tenant_id, expires_at);

-- Unlogged: after a crash every tenant simply starts with a full bucket.
CREATE UNLOGGED TABLE crm.rate_buckets (
  tenant_id  uuid PRIMARY KEY REFERENCES crm.tenants (id) ON DELETE CASCADE,
  tokens     double precision NOT NULL,
  updated_at timestamptz NOT NULL
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['audit_log', 'write_results', 'rate_buckets'] LOOP
    EXECUTE format('ALTER TABLE crm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE crm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON crm.%I
         USING (tenant_id = crm.current_tenant())
         WITH CHECK (tenant_id = crm.current_tenant())', t);
    EXECUTE format('GRANT ALL ON crm.%I TO crm_admin', t);
  END LOOP;
END $$;

-- Append-only for the server: it can add and read entries, not rewrite history.
GRANT SELECT, INSERT ON crm.audit_log TO crm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON crm.write_results TO crm_app;
GRANT SELECT, INSERT, UPDATE ON crm.rate_buckets TO crm_app;

-- Token bucket. Runs in its own short transaction: the row lock must not be held while the
-- request does its work, or requests of one tenant would run one after another.
CREATE FUNCTION crm.take_token(p_subject text, p_rate double precision, p_burst double precision)
  RETURNS boolean
  LANGUAGE plpgsql
AS $$
DECLARE
  v_tenant uuid;
BEGIN
  SELECT b.tenant_id INTO v_tenant FROM crm.bind_subject(p_subject) b;
  IF v_tenant IS NULL THEN
    RETURN true;  -- nothing to protect; the request itself is refused right after
  END IF;
  INSERT INTO crm.rate_buckets AS r (tenant_id, tokens, updated_at)
    VALUES (v_tenant, p_burst - 1, clock_timestamp())
  ON CONFLICT (tenant_id) DO UPDATE
    SET tokens = least(p_burst, r.tokens
          + extract(epoch FROM clock_timestamp() - r.updated_at) * p_rate) - 1,
        updated_at = clock_timestamp()
    WHERE least(p_burst, r.tokens
          + extract(epoch FROM clock_timestamp() - r.updated_at) * p_rate) >= 1;
  RETURN FOUND;
END $$;
