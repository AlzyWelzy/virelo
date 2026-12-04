-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Operations tables are visible and writable only in a verified administrator context.
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_ops.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('33333333-3333-3333-3333-333333333333', 'rls-ops@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- administrator context: create one row in every table
SELECT set_config('virelo.user_id', '', true), set_config('virelo.is_admin', 'on', true);
INSERT INTO ops_incidents (id, key, component, category, title, severity)
  VALUES ('99999999-0000-0000-0000-000000000001', 'service:rls-test', 'service:rls-test', 'service', 'API down', 'critical');
INSERT INTO ops_incident_events (incident_id, kind, message)
  VALUES ('99999999-0000-0000-0000-000000000001', 'opened', 'x');
INSERT INTO ops_components (component, category, status) VALUES ('service:rls-test', 'service', 'critical');
INSERT INTO ops_status_changes (component, new_status) VALUES ('service:rls-test', 'critical');
INSERT INTO ops_actions (id, service, requested_by, result)
  VALUES ('99999999-0000-0000-0000-000000000002', 'api', 'auto', 'restarted');
INSERT INTO ops_alerts (dedup_key, incident_id, severity)
  VALUES ('incident:x:critical', '99999999-0000-0000-0000-000000000001', 'critical');
INSERT INTO ops_maintenance_windows (id, starts_at, ends_at)
  VALUES ('99999999-0000-0000-0000-000000000003', now(), now() + interval '1 hour');
DO $$ BEGIN
  IF (SELECT count(*) FROM ops_incidents) < 1 THEN RAISE EXCEPTION 'FAIL: admin cannot see incidents'; END IF;
END $$;
-- a second open incident for the same key is impossible
DO $$ BEGIN
  BEGIN
    INSERT INTO ops_incidents (id, key, component, category, title, severity)
      VALUES (gen_random_uuid(), 'service:rls-test', 'service:rls-test', 'service', 'dup', 'warning');
    RAISE EXCEPTION 'FAIL: two open incidents for one key';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
END $$;

-- an ordinary signed-in user: sees nothing, changes nothing, inserts nothing
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true), set_config('virelo.is_admin', 'off', true);
DO $$
DECLARE n int; t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ops_incidents', 'ops_incident_events', 'ops_components', 'ops_status_changes',
                           'ops_actions', 'ops_alerts', 'ops_maintenance_windows'] LOOP
    EXECUTE format('SELECT count(*) FROM %I', t) INTO n;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: non-admin sees % rows of %', n, t; END IF;
    EXECUTE format('DELETE FROM %I', t); GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: non-admin deleted from %', t; END IF;
  END LOOP;
  UPDATE ops_incidents SET status = 'resolved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: non-admin resolved an incident'; END IF;
  BEGIN
    INSERT INTO ops_maintenance_windows (starts_at, ends_at, id) VALUES (now(), now() + interval '1 day', gen_random_uuid());
    RAISE EXCEPTION 'FAIL: non-admin created a maintenance window';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO ops_actions (id, service, requested_by, result) VALUES (gen_random_uuid(), 'api', 'x', 'restarted');
    RAISE EXCEPTION 'FAIL: non-admin forged a recovery action';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- no user at all (anonymous transaction): same
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM ops_incidents) <> 0 THEN RAISE EXCEPTION 'FAIL: anonymous sees incidents'; END IF;
END $$;

-- back to admin: the rows are still there
SELECT set_config('virelo.is_admin', 'on', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM ops_incident_events WHERE incident_id = '99999999-0000-0000-0000-000000000001') <> 1 THEN RAISE EXCEPTION 'FAIL: rows changed by non-admin'; END IF;
END $$;
SELECT 'PASS';
ROLLBACK;
