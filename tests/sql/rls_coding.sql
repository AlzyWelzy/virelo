-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Cross-workspace isolation of the coding tables at the database layer. Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_coding.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rlsc-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rlsc-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rlsc-v@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- A owns workspace WA (C is a viewer there) with a project, a conversation and a link; A stores a git token.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '33333333-3333-3333-3333-333333333333', 'viewer');
INSERT INTO code_projects (id, workspace_id, name, description, source, status, error, default_branch, github_repo, settings)
  VALUES ('dddddddd-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'proj', '', '{}', 'ready', '',
          'main', '', '{}');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'c');
INSERT INTO code_conversation_projects (conversation_id, workspace_id, project_id)
  VALUES ('cccccccc-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'dddddddd-0000-0000-0000-000000000001');
INSERT INTO git_credentials (id, user_id, provider, login, token_enc, token_hint)
  VALUES ('eeeeeeee-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'github', 'a', '\x00', 'x');

-- B owns workspace WB with its own conversation.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-000000000001', 'B', '22222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('bbbbbbbb-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'owner');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000001', 'b');

DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM code_projects) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A projects'; END IF;
  IF (SELECT count(*) FROM code_conversation_projects) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A links'; END IF;
  IF (SELECT count(*) FROM git_credentials) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A git credentials'; END IF;
  UPDATE code_projects SET name = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A project'; END IF;
  DELETE FROM code_projects; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A project'; END IF;
  DELETE FROM git_credentials; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A git credential'; END IF;
  BEGIN
    INSERT INTO code_projects (id, workspace_id, name, description, source, status, error, default_branch, github_repo, settings)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'x', '', '{}', 'ready', '', 'main', '', '{}');
    RAISE EXCEPTION 'FAIL: B created a project in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- B links its own conversation to A's project: the composite key requires the same workspace, and the
  -- policy requires B to be a writer there.
  BEGIN
    INSERT INTO code_conversation_projects (conversation_id, workspace_id, project_id)
      VALUES ('cccccccc-0000-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000001',
              'dddddddd-0000-0000-0000-000000000001');
    RAISE EXCEPTION 'FAIL: B linked a conversation to A project';
  EXCEPTION WHEN foreign_key_violation OR insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO code_conversation_projects (conversation_id, workspace_id, project_id)
      VALUES ('cccccccc-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000001',
              'dddddddd-0000-0000-0000-000000000001');
    RAISE EXCEPTION 'FAIL: B linked its conversation into A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO git_credentials (id, user_id, provider, login, token_enc, token_hint)
      VALUES (gen_random_uuid(), '11111111-1111-1111-1111-111111111111', 'gitlab', 'b', '\x00', 'x');
    RAISE EXCEPTION 'FAIL: B stored a credential for A';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- A cannot link its project to a conversation of another workspace (even naming its own workspace).
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
BEGIN
  DELETE FROM code_conversation_projects;
  BEGIN
    INSERT INTO code_conversation_projects (conversation_id, workspace_id, project_id)
      VALUES ('cccccccc-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000001',
              'dddddddd-0000-0000-0000-000000000001');
    RAISE EXCEPTION 'FAIL: A linked a conversation of workspace B';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- C (viewer in WA) can read the project but not change it, and cannot see A's credential.
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM code_projects) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read project'; END IF;
  IF (SELECT count(*) FROM git_credentials) <> 0 THEN RAISE EXCEPTION 'FAIL: viewer sees A credential'; END IF;
  UPDATE code_projects SET settings = '{"network": true}'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed project settings'; END IF;
  DELETE FROM code_projects; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted project'; END IF;
END $$;

SELECT 'PASS';
ROLLBACK;
