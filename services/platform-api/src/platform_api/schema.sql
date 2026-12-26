CREATE TABLE IF NOT EXISTS business_unit (id uuid PRIMARY KEY, name text NOT NULL);
CREATE TABLE IF NOT EXISTS team (
  id uuid PRIMARY KEY, bu_id uuid NOT NULL REFERENCES business_unit, name text NOT NULL);
CREATE TABLE IF NOT EXISTS app_user (
  id uuid PRIMARY KEY, team_id uuid NOT NULL REFERENCES team, email text NOT NULL UNIQUE);
-- Rates are micro-units of currency per million tokens.
CREATE TABLE IF NOT EXISTS model (
  id text PRIMARY KEY, input_rate bigint NOT NULL, output_rate bigint NOT NULL);
CREATE TABLE IF NOT EXISTS budget_limit (
  scope text NOT NULL, scope_id uuid NOT NULL, amount bigint NOT NULL,
  PRIMARY KEY (scope, scope_id));
CREATE TABLE IF NOT EXISTS counter (
  scope text NOT NULL, scope_id uuid NOT NULL, month date NOT NULL,
  used bigint NOT NULL DEFAULT 0, reserved bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (scope, scope_id, month));
CREATE TABLE IF NOT EXISTS reservation (
  id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES app_user, idempotency_key text NOT NULL,
  model text NOT NULL, max_input_tokens int NOT NULL, max_output_tokens int NOT NULL,
  amount bigint NOT NULL, input_rate bigint NOT NULL, output_rate bigint NOT NULL,
  month date NOT NULL, expires_at timestamptz NOT NULL, state text NOT NULL DEFAULT 'held',
  team_id uuid NOT NULL, bu_id uuid NOT NULL,  -- membership when the hold was taken
  UNIQUE (user_id, idempotency_key));
CREATE TABLE IF NOT EXISTS ledger (
  reservation_id uuid PRIMARY KEY REFERENCES reservation, user_id uuid NOT NULL,
  team_id uuid NOT NULL, bu_id uuid NOT NULL, model text NOT NULL,
  input_tokens bigint NOT NULL, output_tokens bigint NOT NULL, cost bigint NOT NULL,
  estimated boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS audit (
  id bigserial PRIMARY KEY, action text NOT NULL, user_id uuid, detail text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());

-- Invented demo organisation.
INSERT INTO business_unit VALUES ('00000000-0000-4000-a000-000000000001', 'Engineering')
  ON CONFLICT DO NOTHING;
INSERT INTO team VALUES
  ('00000000-0000-4000-9000-000000000001', '00000000-0000-4000-a000-000000000001', 'Orion'),
  ('00000000-0000-4000-9000-000000000002', '00000000-0000-4000-a000-000000000001', 'Vega')
  ON CONFLICT DO NOTHING;
INSERT INTO app_user VALUES
  ('00000000-0000-4000-8000-000000000001', '00000000-0000-4000-9000-000000000001', 'alice@example.test'),
  ('00000000-0000-4000-8000-000000000002', '00000000-0000-4000-9000-000000000002', 'bob@example.test'),
  ('00000000-0000-4000-8000-000000000003', '00000000-0000-4000-9000-000000000001', 'admin@example.test'),
  ('00000000-0000-4000-8000-000000000004', '00000000-0000-4000-9000-000000000001', 'carol@example.test')
  ON CONFLICT DO NOTHING;
INSERT INTO model VALUES ('demo-small', 150000, 600000), ('demo-large', 2500000, 10000000)
  ON CONFLICT DO NOTHING;
INSERT INTO budget_limit
  SELECT 'bu', id, 100000000 FROM business_unit
  UNION ALL SELECT 'team', id, 50000000 FROM team
  UNION ALL SELECT 'user', id, 5000000 FROM app_user
  ON CONFLICT DO NOTHING;
