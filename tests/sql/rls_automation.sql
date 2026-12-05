-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Row-level security of the automation tables. Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_automation.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-auto-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-auto-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rls-auto-m@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- user A: a workspace with an automation, a version, a run, a step, an approval and a secret
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO automations (id, workspace_id, name, description, version, enabled, run_as, webhook_token_hint, schedule_error)
  VALUES ('a0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'auto', '', 1, false,
          '11111111-1111-1111-1111-111111111111', '', '');
INSERT INTO automation_versions (id, workspace_id, automation_id, version, graph, note)
  VALUES ('a0000000-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000001', 1, '{"nodes": [], "edges": []}', '');
INSERT INTO automation_runs (id, workspace_id, automation_id, version, status, trigger, trigger_node_id,
                             trigger_payload, workflow_id, error)
  VALUES ('a0000000-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000001', 1, 'running', 'manual', '', '{}', 'automation-run-x', '');
-- steps and approval requests are written by the engine only (system context)
DO $$ BEGIN
  BEGIN
    INSERT INTO automation_steps (workspace_id, run_id, node_id, node_type, status, attempts, branch, input, output, error)
      VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'a0000000-0000-0000-0000-000000000003', 'ok', 'approval',
              'succeeded', 1, 'approved', '{}', '{}', '');
    RAISE EXCEPTION 'FAIL: a user planted a run step';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO automation_steps (workspace_id, run_id, node_id, node_type, status, attempts, branch, input, output, error)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'a0000000-0000-0000-0000-000000000003', 'n1', 'transform',
          'succeeded', 1, '', '{}', '{"text": "secret output"}', '');
INSERT INTO automation_approvals (id, workspace_id, run_id, automation_id, node_id, status, title, message, comment,
                                  expires_at, high_risk)
  VALUES ('a0000000-0000-0000-0000-000000000004', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000003', 'a0000000-0000-0000-0000-000000000001', 'ok', 'pending',
          'Approve?', '', '', now() + interval '1 day', false),
  -- leads to an HTTP request: only owners and admins decide it
         ('a0000000-0000-0000-0000-000000000006', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000003', 'a0000000-0000-0000-0000-000000000001', 'ok2', 'pending',
          'Call out?', '', '', now() + interval '1 day', true);
SELECT set_config('virelo.is_admin', 'off', true);
INSERT INTO automation_secrets (id, workspace_id, name, value_enc, allowed_hosts)
  VALUES ('a0000000-0000-0000-0000-000000000005', 'aaaaaaaa-0000-0000-0000-00000000000a', 'TOKEN', '\x00',
          '["api.example.com"]');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM automations) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own automation'; END IF;
  UPDATE automation_steps SET output = '{"text": "forged"}'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user rewrote a run step'; END IF;
  DELETE FROM automation_versions; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user deleted an automation version'; END IF;
  IF (SELECT count(*) FROM automation_secrets) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own secret'; END IF;
  UPDATE automation_versions SET note = 'rewritten';
  IF (SELECT note FROM automation_versions) = 'rewritten' THEN
    RAISE EXCEPTION 'FAIL: a user rewrote an automation version';
  END IF;
END $$;

-- user B (not a member): sees nothing, changes nothing, plants nothing
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM automations) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A automations'; END IF;
  IF (SELECT count(*) FROM automation_versions) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A versions'; END IF;
  IF (SELECT count(*) FROM automation_runs) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A runs'; END IF;
  IF (SELECT count(*) FROM automation_steps) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A steps'; END IF;
  IF (SELECT count(*) FROM automation_approvals) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A approvals'; END IF;
  IF (SELECT count(*) FROM automation_secrets) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A secrets'; END IF;
  UPDATE automations SET enabled = true; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B enabled A automation'; END IF;
  UPDATE automation_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B approved A run'; END IF;
  DELETE FROM automation_secrets; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A secrets'; END IF;
  BEGIN
    INSERT INTO automations (workspace_id, id, name, description, version, enabled, webhook_token_hint, schedule_error)
      VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'b0000000-0000-0000-0000-000000000001', 'x', '', 1, true, '', '');
    RAISE EXCEPTION 'FAIL: B created an automation in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO automation_secrets (id, workspace_id, name, value_enc)
      VALUES ('b0000000-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a', 'PLANTED', '\x00');
    RAISE EXCEPTION 'FAIL: B planted a secret in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- user B, in a workspace of their own, cannot attach rows to A's automation or run (composite foreign keys)
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', 'B', '22222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', '22222222-2222-2222-2222-222222222222', 'owner');
DO $$ BEGIN
  BEGIN
    INSERT INTO automation_runs (id, workspace_id, automation_id, version, status, trigger, trigger_node_id,
                                 trigger_payload, workflow_id, error)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-00000000000b', 'a0000000-0000-0000-0000-000000000001', 1, 'queued',
              'manual', '', '{}', 'automation-run-cross', '');
    RAISE EXCEPTION 'FAIL: B attached a run to A automation';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO automation_versions (id, workspace_id, automation_id, version, graph, note)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-00000000000b', 'a0000000-0000-0000-0000-000000000001', 2, '{}', '');
    RAISE EXCEPTION 'FAIL: B added a version to A automation';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;

-- no user context: sees nothing
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM automations) + (SELECT count(*) FROM automation_runs)
     + (SELECT count(*) FROM automation_secrets) <> 0 THEN
    RAISE EXCEPTION 'FAIL: anonymous sees automation data';
  END IF;
END $$;

-- viewer: reads definitions and history, cannot write, cannot read secrets
RESET ROLE;
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-00000000000a', '22222222-2222-2222-2222-222222222222', 'viewer'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '33333333-3333-3333-3333-333333333333', 'member');
SET LOCAL ROLE virelo_app;
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM automations) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read automations'; END IF;
  IF (SELECT count(*) FROM automation_steps) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read run history'; END IF;
  IF (SELECT count(*) FROM automation_secrets) <> 0 THEN RAISE EXCEPTION 'FAIL: viewer sees secrets'; END IF;
  UPDATE automation_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer approved a run'; END IF;
  UPDATE automations SET enabled = true; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer enabled an automation'; END IF;
  BEGIN
    INSERT INTO automation_runs (id, workspace_id, automation_id, version, status, trigger, trigger_node_id,
                                 trigger_payload, workflow_id, error)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'a0000000-0000-0000-0000-000000000001', 1,
              'queued', 'manual', '', '{}', 'automation-run-viewer', '');
    RAISE EXCEPTION 'FAIL: viewer started a run';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- member: can approve and edit, can use but not change secrets
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM automation_secrets) <> 1 THEN RAISE EXCEPTION 'FAIL: member cannot read secrets'; END IF;
  UPDATE automation_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: member cannot approve, or approved a high-risk step'; END IF;
  IF (SELECT status FROM automation_approvals WHERE high_risk) <> 'pending' THEN
    RAISE EXCEPTION 'FAIL: member decided a high-risk approval';
  END IF;
  UPDATE automation_secrets SET value_enc = '\x01'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: member changed a secret'; END IF;
  BEGIN
    INSERT INTO automation_secrets (id, workspace_id, name, value_enc)
      VALUES ('c0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'MINE', '\x00');
    RAISE EXCEPTION 'FAIL: member created a secret';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- the owner decides the high-risk request; then deletes the automation: versions, runs, steps and approvals
-- go with it (foreign keys)
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE automation_approvals SET status = 'rejected' WHERE high_risk; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot decide a high-risk approval'; END IF;
  DELETE FROM automations WHERE id = 'a0000000-0000-0000-0000-000000000001';
  IF (SELECT count(*) FROM automation_versions) + (SELECT count(*) FROM automation_runs)
     + (SELECT count(*) FROM automation_steps) + (SELECT count(*) FROM automation_approvals) <> 0 THEN
    RAISE EXCEPTION 'FAIL: deleting an automation left rows behind';
  END IF;
END $$;

SELECT 'PASS: automation row-level security';
ROLLBACK;
