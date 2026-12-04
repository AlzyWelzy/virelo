-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Cross-workspace isolation at the database layer. Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_isolation.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-b@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- user A creates a workspace with a conversation
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'secret');
DO $$ BEGIN
  IF (SELECT count(*) FROM conversations) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own conversation'; END IF;
END $$;

-- user B: must see nothing and change nothing
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM conversations) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A conversations'; END IF;
  IF (SELECT count(*) FROM workspaces) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A workspace'; END IF;
  IF (SELECT count(*) FROM workspace_members) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A members'; END IF;
  UPDATE conversations SET title = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A conversation'; END IF;
  DELETE FROM conversations; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A conversation'; END IF;
  BEGIN
    INSERT INTO workspace_members (workspace_id, user_id, role)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'owner');
    RAISE EXCEPTION 'FAIL: B added themselves to A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO conversations (workspace_id, title) VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'planted');
    RAISE EXCEPTION 'FAIL: B wrote into A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- no user context at all: sees nothing
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM conversations) <> 0 THEN RAISE EXCEPTION 'FAIL: anonymous sees conversations'; END IF;
END $$;

-- viewer can read but not write
RESET ROLE;
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'viewer');
SET LOCAL ROLE virelo_app;
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM conversations) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read'; END IF;
  BEGIN
    INSERT INTO conversations (workspace_id, title) VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'x');
    RAISE EXCEPTION 'FAIL: viewer could write';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

SELECT 'PASS: row-level security isolation';
ROLLBACK;
