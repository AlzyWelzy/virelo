-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Cross-workspace isolation of custom agents, departments, bindings, approvals and invocation history.
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_agents.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-1111111111a1', 'rls-agents-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-2222222222b2', 'rls-agents-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-3333333333c3', 'rls-agents-v@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-4444444444d4', 'rls-agents-m@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- A owns workspace WA (V is a viewer and M a member of it); B owns workspace WB.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', 'WA', '11111111-1111-1111-1111-1111111111a1', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', '11111111-1111-1111-1111-1111111111a1', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', '33333333-3333-3333-3333-3333333333c3', 'viewer');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', '44444444-4444-4444-4444-4444444444d4', 'member');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'a');
INSERT INTO runs (id, workspace_id, conversation_id, kind, status, workflow_id, model, model_messages, usage, error,
                  created_by)
  VALUES ('dddddddd-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'cccccccc-0000-0000-0000-0000000000a1', 'chat', 'running', 'chat-x', 'm', '[]', '{}', '',
          '11111111-1111-1111-1111-1111111111a1');
INSERT INTO agents (id, workspace_id, slug, name, avatar, color, enabled, delegable, current_version)
  VALUES ('eeeeeeee-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'helper', 'Helper',
          '', '#5b3fe0', true, true, 1);
INSERT INTO agent_versions (id, workspace_id, agent_id, version, config, note)
  VALUES ('eeeeeeee-0000-0000-0000-0000000000a2', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'eeeeeeee-0000-0000-0000-0000000000a1', 1, '{"instructions": "secret"}', '');
INSERT INTO departments (id, workspace_id, slug, name, description, lead_agent_id, enabled)
  VALUES ('ffffffff-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'ops', 'Ops', '',
          'eeeeeeee-0000-0000-0000-0000000000a1', true);
INSERT INTO conversation_agents (conversation_id, workspace_id, agent_id)
  VALUES ('cccccccc-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'eeeeeeee-0000-0000-0000-0000000000a1');
INSERT INTO agent_tool_approvals (id, workspace_id, run_id, agent_id, agent_name, tool_call_id, tool_name, args,
                                  token, status, note, expires_at)
  VALUES ('abababab-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'dddddddd-0000-0000-0000-0000000000a1', 'eeeeeeee-0000-0000-0000-0000000000a1', 'Helper', 'c1',
          'http_request', '{}', 'chat-x:0123456789abcdef0123456789abcdef', 'pending', '', now() + interval '1 hour');
INSERT INTO agent_invocations (workspace_id, agent_id, agent_key, agent_name, agent_version, mode, run_id, status,
                               latency_ms, input_tokens, output_tokens, requests, tool_calls, error, created_by)
  VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', 'eeeeeeee-0000-0000-0000-0000000000a1', 'helper', 'Helper', 1,
          'chat', 'dddddddd-0000-0000-0000-0000000000a1', 'succeeded', 10, 1, 1, 1, 0, '',
          '11111111-1111-1111-1111-1111111111a1');
DO $$ BEGIN
  IF (SELECT count(*) FROM agents) <> 1 OR (SELECT count(*) FROM agent_versions) <> 1
     OR (SELECT count(*) FROM departments) <> 1 OR (SELECT count(*) FROM conversation_agents) <> 1
     OR (SELECT count(*) FROM agent_tool_approvals) <> 1 OR (SELECT count(*) FROM agent_invocations) <> 1 THEN
    RAISE EXCEPTION 'FAIL: owner cannot see own agent rows';
  END IF;
  -- versions are history: not even the owner may rewrite one
  UPDATE agent_versions SET config = '{}';
  IF (SELECT config->>'instructions' FROM agent_versions) <> 'secret' THEN
    RAISE EXCEPTION 'FAIL: an agent version was rewritten';
  END IF;
  DELETE FROM agent_versions;
  IF (SELECT count(*) FROM agent_versions) <> 1 THEN RAISE EXCEPTION 'FAIL: an agent version was deleted'; END IF;
END $$;

-- M (member of WA, did not start the run): can read the approval, but neither decide it nor plant one on
-- A's run, and cannot record history in someone else's name.
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-4444444444d4', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM agent_tool_approvals) <> 1 THEN RAISE EXCEPTION 'FAIL: member cannot read approvals'; END IF;
  UPDATE agent_tool_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member decided an approval on a run they did not start'; END IF;
  BEGIN
    INSERT INTO agent_tool_approvals (id, workspace_id, run_id, agent_name, tool_call_id, tool_name, args, token,
                                      status, note, expires_at)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'dddddddd-0000-0000-0000-0000000000a1',
              '', 'c8', 't', '{}', 'chat-x:0123456789abcdef0123456789abcdef', 'pending', '', now());
    RAISE EXCEPTION 'FAIL: a member planted an approval on a run they did not start';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO agent_invocations (workspace_id, agent_key, agent_name, agent_version, mode, status, latency_ms,
                                   input_tokens, output_tokens, requests, tool_calls, error, created_by)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', 'x', '', 0, 'chat', 'failed', 0, 0, 0, 0, 0, '',
              '11111111-1111-1111-1111-1111111111a1');
    RAISE EXCEPTION 'FAIL: a member recorded history as someone else';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);

-- B: sees nothing of WA, changes nothing, and cannot link WB rows to WA rows.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-2222222222b2', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-0000000000b1', 'WB', '22222222-2222-2222-2222-2222222222b2', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('bbbbbbbb-0000-0000-0000-0000000000b1', '22222222-2222-2222-2222-2222222222b2', 'owner');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-0000000000b1', 'bbbbbbbb-0000-0000-0000-0000000000b1', 'b');
INSERT INTO agents (id, workspace_id, slug, name, avatar, color, enabled, delegable, current_version)
  VALUES ('eeeeeeee-0000-0000-0000-0000000000b1', 'bbbbbbbb-0000-0000-0000-0000000000b1', 'mine', 'Mine',
          '', '#5b3fe0', true, true, 1);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM agents) <> 1 THEN RAISE EXCEPTION 'FAIL: B sees A agents'; END IF;
  IF (SELECT count(*) FROM agent_versions) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A agent versions'; END IF;
  IF (SELECT count(*) FROM departments) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A departments'; END IF;
  IF (SELECT count(*) FROM conversation_agents) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A bindings'; END IF;
  IF (SELECT count(*) FROM agent_tool_approvals) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A approvals'; END IF;
  IF (SELECT count(*) FROM agent_invocations) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A invocations'; END IF;
  UPDATE agents SET name = 'pwned' WHERE workspace_id = 'aaaaaaaa-0000-0000-0000-0000000000a1';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B renamed an A agent'; END IF;
  UPDATE agent_tool_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B approved an A tool call'; END IF;
  DELETE FROM departments; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted an A department'; END IF;
  -- writing into A's workspace is refused by row-level security
  BEGIN
    INSERT INTO agents (workspace_id, id, slug, name, avatar, color, enabled, delegable, current_version)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', gen_random_uuid(), 'planted', 'P', '', '#000000', true, true, 1);
    RAISE EXCEPTION 'FAIL: B created an agent in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- linking B's own rows to A's rows is refused by the composite foreign keys
  BEGIN
    INSERT INTO conversation_agents (conversation_id, workspace_id, agent_id)
      VALUES ('cccccccc-0000-0000-0000-0000000000b1', 'bbbbbbbb-0000-0000-0000-0000000000b1',
              'eeeeeeee-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: B bound a conversation to an A agent';
  EXCEPTION WHEN foreign_key_violation OR insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO departments (id, workspace_id, slug, name, description, lead_agent_id, enabled)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'steal', 'S', '',
              'eeeeeeee-0000-0000-0000-0000000000a1', true);
    RAISE EXCEPTION 'FAIL: B made an A agent lead a B department';
  EXCEPTION WHEN foreign_key_violation OR insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO agent_invocations (workspace_id, agent_id, agent_key, agent_name, agent_version, mode, status,
                                   latency_ms, input_tokens, output_tokens, requests, tool_calls, error)
      VALUES ('bbbbbbbb-0000-0000-0000-0000000000b1', 'eeeeeeee-0000-0000-0000-0000000000a1', 'x', '', 1, 'chat',
              'succeeded', 0, 0, 0, 0, 0, '');
    RAISE EXCEPTION 'FAIL: B recorded history for an A agent';
  EXCEPTION WHEN foreign_key_violation OR insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO agent_tool_approvals (id, workspace_id, run_id, agent_name, tool_call_id, tool_name, args, token,
                                      status, note, expires_at)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'dddddddd-0000-0000-0000-0000000000a1',
              '', 'c9', 't', '{}', 'x:0123456789abcdef0123456789abcdee', 'pending', '', now());
    RAISE EXCEPTION 'FAIL: B attached an approval to an A run';
  EXCEPTION WHEN foreign_key_violation OR insufficient_privilege THEN NULL;
  END;
END $$;

-- V (viewer of WA): reads, never writes.
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-3333333333c3', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM agents) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read agents'; END IF;
  UPDATE agents SET enabled = false; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed an agent'; END IF;
  UPDATE agent_tool_approvals SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer decided an approval'; END IF;
  DELETE FROM conversation_agents; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer unbound a conversation'; END IF;
  BEGIN
    INSERT INTO agents (workspace_id, id, slug, name, avatar, color, enabled, delegable, current_version)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', gen_random_uuid(), 'v', 'V', '', '#000000', true, true, 1);
    RAISE EXCEPTION 'FAIL: viewer created an agent';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- High-risk tool calls: a member cannot decide one even on a run they started; an owner can. Low-risk ones on
-- the member's own run stay theirs to decide.
RESET ROLE;
UPDATE workspace_members SET role = 'member'
  WHERE workspace_id = 'aaaaaaaa-0000-0000-0000-0000000000a1' AND user_id = '44444444-4444-4444-4444-4444444444d4';
UPDATE runs SET created_by = '44444444-4444-4444-4444-4444444444d4' WHERE id = 'dddddddd-0000-0000-0000-0000000000a1';
INSERT INTO agent_tool_approvals (id, workspace_id, run_id, agent_id, agent_name, tool_call_id, tool_name, args,
                                  token, status, note, expires_at, high_risk)
  VALUES ('abababab-0000-0000-0000-0000000000a2', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'dddddddd-0000-0000-0000-0000000000a1', 'eeeeeeee-0000-0000-0000-0000000000a1', 'Helper', 'c2',
          'read_url', '{}', 'chat-x:0123456789abcdef0123456789abcdef', 'pending', '', now() + interval '1 hour',
          false);
SET LOCAL ROLE virelo_app;
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-4444444444d4', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE agent_tool_approvals SET status = 'approved' WHERE high_risk; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member decided a high-risk tool call'; END IF;
  UPDATE agent_tool_approvals SET status = 'approved' WHERE NOT high_risk; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: a member cannot decide a low-risk call on their own run'; END IF;
END $$;
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE agent_tool_approvals SET status = 'denied' WHERE high_risk; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: the owner cannot decide a high-risk tool call'; END IF;
END $$;

-- An agent leading a department cannot be deleted on its own.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
DO $$ BEGIN
  BEGIN
    DELETE FROM agents WHERE id = 'eeeeeeee-0000-0000-0000-0000000000a1';
    RAISE EXCEPTION 'FAIL: deleted the lead of a department';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;

SELECT 'PASS';
ROLLBACK;
