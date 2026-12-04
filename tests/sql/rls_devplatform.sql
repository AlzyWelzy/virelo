-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Isolation of the developer-platform tables (workspace_events, webhooks, webhook_deliveries).
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_devplatform.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-owner@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-outsider@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rls-member@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-444444444444', 'rls-viewer@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- Owner A: workspace A with a member and a viewer, and a webhook.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '33333333-3333-3333-3333-333333333333', 'member'),
  ('aaaaaaaa-0000-0000-0000-000000000001', '44444444-4444-4444-4444-444444444444', 'viewer');
INSERT INTO webhooks (id, workspace_id, name, url, events, secret_enc, secret_hint, active, disabled_reason, failure_count)
  VALUES ('a0a0a0a0-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'hook A',
          'https://example.com/a', '["*"]', '\x00', 'whsec_x…', true, '', 0);
INSERT INTO webhook_deliveries (id, workspace_id, webhook_id, event_type, payload, status, attempts, max_attempts,
                                response_body, error)
  VALUES ('d0d0d0d0-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'a0a0a0a0-0000-0000-0000-000000000001', 'webhook.ping', '{}', 'pending', 0, 1, '', '');
DO $$ BEGIN
  IF (SELECT count(*) FROM webhooks) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own webhook'; END IF;
  IF (SELECT count(*) FROM webhook_deliveries) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see deliveries'; END IF;
  -- Only the system writes events, so users cannot forge one that would then be signed and delivered.
  BEGIN
    INSERT INTO workspace_events (id, workspace_id, type, data)
      VALUES ('e0e0e0e0-0000-0000-0000-000000000009', 'aaaaaaaa-0000-0000-0000-000000000001', 'job.succeeded', '{}');
    RAISE EXCEPTION 'FAIL: owner forged an event';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- The system (admin context) records an event in A.
SELECT set_config('virelo.user_id', '', true), set_config('virelo.is_admin', 'on', true);
INSERT INTO workspace_events (id, workspace_id, type, data)
  VALUES ('e0e0e0e0-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'job.succeeded', '{}');
SELECT set_config('virelo.is_admin', 'off', true);

-- The event log is append-only for the application role (there is no UPDATE policy), even for the owner.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE workspace_events SET type = 'x'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: app role updated an event'; END IF;
  DELETE FROM workspace_events; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: owner deleted an event'; END IF;
END $$;

-- Member and viewer of A: see events, never webhooks or deliveries, cannot create webhooks.
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM workspace_events) <> 1 THEN RAISE EXCEPTION 'FAIL: member cannot see events'; END IF;
  IF (SELECT count(*) FROM webhooks) <> 0 THEN RAISE EXCEPTION 'FAIL: member sees webhooks'; END IF;
  IF (SELECT count(*) FROM webhook_deliveries) <> 0 THEN RAISE EXCEPTION 'FAIL: member sees deliveries'; END IF;
  UPDATE webhooks SET url = 'https://evil.example/'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: member updated a webhook'; END IF;
  BEGIN
    INSERT INTO webhooks (workspace_id, id, name, url, events, secret_enc, secret_hint, active, disabled_reason, failure_count)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'a0a0a0a0-0000-0000-0000-000000000002', '', 'https://e.x/',
              '["*"]', '\x00', '', true, '', 0);
    RAISE EXCEPTION 'FAIL: member created a webhook';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM workspace_events) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot see events'; END IF;
  IF (SELECT count(*) FROM webhooks) <> 0 THEN RAISE EXCEPTION 'FAIL: viewer sees webhooks'; END IF;
  DELETE FROM webhook_deliveries;
  IF (SELECT count(*) FROM webhook_deliveries) <> 0 THEN RAISE EXCEPTION 'FAIL: viewer sees deliveries'; END IF;
END $$;

-- Outsider B: owns workspace B; sees nothing of A and cannot reach A's webhook from B.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-000000000001', 'B', '22222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('bbbbbbbb-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'owner');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM workspace_events) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A events'; END IF;
  IF (SELECT count(*) FROM webhooks) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A webhooks'; END IF;
  IF (SELECT count(*) FROM webhook_deliveries) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A deliveries'; END IF;
  UPDATE webhooks SET active = false; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A webhook'; END IF;
  DELETE FROM webhooks; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A webhook'; END IF;
  DELETE FROM workspace_events; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A events'; END IF;
  BEGIN
    INSERT INTO webhooks (workspace_id, id, name, url, events, secret_enc, secret_hint, active, disabled_reason, failure_count)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'a0a0a0a0-0000-0000-0000-000000000003', '', 'https://e.x/',
              '["*"]', '\x00', '', true, '', 0);
    RAISE EXCEPTION 'FAIL: B created a webhook in A';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A delivery row in B's own workspace that points at A's webhook (which would make Virelo sign B's
  -- payload with A's secret and send it to A's URL) is refused by the composite foreign key.
  BEGIN
    INSERT INTO webhook_deliveries (workspace_id, id, webhook_id, event_type, payload, status, attempts,
                                    max_attempts, response_body, error)
      VALUES ('bbbbbbbb-0000-0000-0000-000000000001', 'd0d0d0d0-0000-0000-0000-000000000002',
              'a0a0a0a0-0000-0000-0000-000000000001', 'webhook.ping', '{}', 'pending', 0, 1, '', '');
    RAISE EXCEPTION 'FAIL: B pointed a delivery at A webhook';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;

-- Nothing of A was changed by anyone.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM webhooks WHERE active AND url = 'https://example.com/a') <> 1 THEN
    RAISE EXCEPTION 'FAIL: A webhook was modified';
  END IF;
  IF (SELECT count(*) FROM webhook_deliveries) <> 1 THEN RAISE EXCEPTION 'FAIL: A deliveries changed'; END IF;
  IF (SELECT count(*) FROM workspace_events) <> 1 THEN RAISE EXCEPTION 'FAIL: A events changed'; END IF;
END $$;

SELECT 'PASS: developer platform row-level security';
ROLLBACK;
