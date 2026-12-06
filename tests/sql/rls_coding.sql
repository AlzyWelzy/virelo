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
INSERT INTO code_chunks (workspace_id, project_id, path, file_sha, start_line, end_line, kind, name)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 'a.py', 's', 1, 2,
          'function', 'f');
INSERT INTO code_sessions (id, workspace_id, project_id, conversation_id, title, branch, base_branch, base_commit)
  VALUES ('ffffffff-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'dddddddd-0000-0000-0000-000000000001', 'cccccccc-0000-0000-0000-000000000001', 's', 'virelo/s', 'main',
          'abc');
INSERT INTO code_project_env (id, workspace_id, project_id, name, value_enc)
  VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
          'API_TOKEN', '\x00');
INSERT INTO code_teams (id, workspace_id, project_id, title, goal, base_branch, branch, integration_session_id)
  VALUES ('abababab-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'dddddddd-0000-0000-0000-000000000001', 't', 'g', 'main', 'virelo/team', 'ffffffff-0000-0000-0000-000000000001');
INSERT INTO code_team_tasks (id, workspace_id, team_id, position, key, role, title, instructions, session_id)
  VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'abababab-0000-0000-0000-000000000001', 0,
          'api', 'backend', 'x', 'y', 'ffffffff-0000-0000-0000-000000000001');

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
  IF (SELECT count(*) FROM code_chunks) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A code chunks'; END IF;
  DELETE FROM code_chunks; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A code chunks'; END IF;
  BEGIN
    INSERT INTO code_chunks (workspace_id, project_id, path, file_sha, start_line, end_line, kind, name)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 'x.py', 's', 1, 1,
              'function', 'x');
    RAISE EXCEPTION 'FAIL: B added a code chunk to A project';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- B names its own workspace but A's project: the composite key refuses it.
  BEGIN
    INSERT INTO code_chunks (workspace_id, project_id, path, file_sha, start_line, end_line, kind, name)
      VALUES ('bbbbbbbb-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 'x.py', 's', 1, 1,
              'function', 'x');
    RAISE EXCEPTION 'FAIL: B attached a code chunk to A project';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  -- Sessions and project variables of A are invisible and untouchable for B.
  IF (SELECT count(*) FROM code_sessions) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A sessions'; END IF;
  IF (SELECT count(*) FROM code_project_env) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A project variables'; END IF;
  UPDATE code_sessions SET status = 'archived'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A session'; END IF;
  DELETE FROM code_sessions; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A session'; END IF;
  UPDATE code_project_env SET value_enc = '\x01'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B changed A project variable'; END IF;
  DELETE FROM code_project_env; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A project variable'; END IF;
  BEGIN
    INSERT INTO code_project_env (id, workspace_id, project_id, name, value_enc)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              'X', '\x00');
    RAISE EXCEPTION 'FAIL: B set a variable on A project';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A session in B's own workspace on A's project: the composite key refuses it.
  BEGIN
    INSERT INTO code_sessions (id, workspace_id, project_id, conversation_id, title, branch, base_branch, base_commit)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              'cccccccc-0000-0000-0000-000000000002', 'x', 'x', 'main', 'abc');
    RAISE EXCEPTION 'FAIL: B started a session on A project';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  -- Teams and their tasks of A are invisible and untouchable for B.
  IF (SELECT count(*) FROM code_teams) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A teams'; END IF;
  IF (SELECT count(*) FROM code_team_tasks) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A team tasks'; END IF;
  UPDATE code_teams SET status = 'cancelled'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B cancelled A team'; END IF;
  UPDATE code_team_tasks SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B approved A task'; END IF;
  DELETE FROM code_teams; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A team'; END IF;
  BEGIN
    INSERT INTO code_team_tasks (id, workspace_id, team_id, position, key, role, title, instructions)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'abababab-0000-0000-0000-000000000001', 1,
              'evil', 'backend', 'x', 'y');
    RAISE EXCEPTION 'FAIL: B added a task to A team';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A team in B's own workspace on A's project, or a task of B's on A's team: the composite keys refuse them.
  BEGIN
    INSERT INTO code_teams (id, workspace_id, project_id, title, goal, base_branch, branch)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              't', 'g', 'main', 'virelo/x');
    RAISE EXCEPTION 'FAIL: B made a team on A project';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO code_team_tasks (id, workspace_id, team_id, position, key, role, title, instructions)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-000000000001', 'abababab-0000-0000-0000-000000000001', 1,
              'evil', 'backend', 'x', 'y');
    RAISE EXCEPTION 'FAIL: B attached a task to A team';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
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

-- A cannot link its project to a conversation of another workspace (even naming its own workspace), nor make a
-- session out of one.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
BEGIN
  BEGIN
    INSERT INTO code_sessions (id, workspace_id, project_id, conversation_id, title, branch, base_branch, base_commit)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              'cccccccc-0000-0000-0000-000000000002', 'x', 'x', 'main', 'abc');
    RAISE EXCEPTION 'FAIL: A made a session of a workspace B conversation';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A task or a team of A cannot point at a session of another workspace.
  BEGIN
    UPDATE code_team_tasks SET session_id = gen_random_uuid();
    RAISE EXCEPTION 'FAIL: a task points at a session that does not exist in its workspace';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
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
  -- The code index is derived data: a viewer's search may bring it up to date.
  IF (SELECT count(*) FROM code_chunks) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read code chunks'; END IF;
  DELETE FROM code_chunks; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot refresh code chunks'; END IF;
  INSERT INTO code_chunks (workspace_id, project_id, path, file_sha, start_line, end_line, kind, name)
    VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 'a.py', 's', 1, 2,
            'function', 'f');
  BEGIN
    UPDATE code_chunks SET name = 'changed'; GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: code chunks can be updated'; END IF;
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A viewer follows sessions and sees variable names, but changes neither.
  IF (SELECT count(*) FROM code_sessions) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read sessions'; END IF;
  IF (SELECT count(*) FROM code_project_env) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot list variables'; END IF;
  UPDATE code_sessions SET status = 'archived'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer archived a session'; END IF;
  DELETE FROM code_sessions; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a session'; END IF;
  UPDATE code_project_env SET value_enc = '\x01'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed a variable'; END IF;
  DELETE FROM code_project_env; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a variable'; END IF;
  BEGIN
    INSERT INTO code_project_env (id, workspace_id, project_id, name, value_enc)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              'Y', '\x00');
    RAISE EXCEPTION 'FAIL: viewer set a variable';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A viewer follows teams but changes nothing about them.
  IF (SELECT count(*) FROM code_teams) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read teams'; END IF;
  IF (SELECT count(*) FROM code_team_tasks) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read tasks'; END IF;
  UPDATE code_teams SET status = 'cancelled'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer cancelled a team'; END IF;
  UPDATE code_team_tasks SET status = 'approved'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer approved a task'; END IF;
  DELETE FROM code_team_tasks; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a task'; END IF;
  BEGIN
    INSERT INTO code_teams (id, workspace_id, project_id, title, goal, base_branch, branch)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001',
              't', 'g', 'main', 'virelo/v');
    RAISE EXCEPTION 'FAIL: viewer made a team';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  UPDATE code_projects SET settings = '{"network": true}'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed project settings'; END IF;
  DELETE FROM code_projects; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted project'; END IF;
END $$;

SELECT 'PASS';
ROLLBACK;
