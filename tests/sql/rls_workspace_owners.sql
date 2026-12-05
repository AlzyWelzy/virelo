-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Only owners manage owners (migration harden_identity_01): workspace admins manage other members but can't
-- add, promote, demote or remove an owner, even directly in the database. Runs in a transaction that is
-- rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_workspace_owners.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rlso-owner@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rlso-owner2@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rlso-admin@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-444444444444', 'rlso-member@test.invalid', 'active', false, false, '{}', '', ''),
  ('55555555-5555-5555-5555-555555555555', 'rlso-new@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000009', 'O', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000009', '11111111-1111-1111-1111-111111111111', 'owner');
-- an owner adds another owner, an admin and a member
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000009', '22222222-2222-2222-2222-222222222222', 'owner'),
  ('aaaaaaaa-0000-0000-0000-000000000009', '33333333-3333-3333-3333-333333333333', 'admin'),
  ('aaaaaaaa-0000-0000-0000-000000000009', '44444444-4444-4444-4444-444444444444', 'member');

DO $$
DECLARE n int;
BEGIN
  PERFORM set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
  -- the admin can't demote or remove an owner (the rows are invisible to UPDATE / DELETE) ...
  UPDATE workspace_members SET role = 'viewer' WHERE user_id = '11111111-1111-1111-1111-111111111111';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: admin demoted an owner'; END IF;
  DELETE FROM workspace_members WHERE user_id = '22222222-2222-2222-2222-222222222222';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: admin removed an owner'; END IF;
  -- ... nor promote anyone, itself included, to owner, nor add a new owner
  BEGIN
    UPDATE workspace_members SET role = 'owner' WHERE user_id = '44444444-4444-4444-4444-444444444444';
    RAISE EXCEPTION 'FAIL: admin promoted a member to owner';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE workspace_members SET role = 'owner' WHERE user_id = '33333333-3333-3333-3333-333333333333';
    RAISE EXCEPTION 'FAIL: admin promoted itself to owner';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO workspace_members (workspace_id, user_id, role)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000009', '55555555-5555-5555-5555-555555555555', 'owner');
    RAISE EXCEPTION 'FAIL: admin added an owner';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- what admins may still do: change and remove other members, add members
  UPDATE workspace_members SET role = 'viewer' WHERE user_id = '44444444-4444-4444-4444-444444444444';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: admin could not change a member''s role'; END IF;
  INSERT INTO workspace_members (workspace_id, user_id, role)
    VALUES ('aaaaaaaa-0000-0000-0000-000000000009', '55555555-5555-5555-5555-555555555555', 'member');
  DELETE FROM workspace_members WHERE user_id = '55555555-5555-5555-5555-555555555555';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: admin could not remove a member'; END IF;

  -- a plain member changes nothing, but may leave
  PERFORM set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
  UPDATE workspace_members SET role = 'admin'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed roles'; END IF;

  -- an owner manages owners, and an owner may leave
  PERFORM set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
  UPDATE workspace_members SET role = 'admin' WHERE user_id = '22222222-2222-2222-2222-222222222222';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner could not demote another owner'; END IF;
  UPDATE workspace_members SET role = 'owner' WHERE user_id = '33333333-3333-3333-3333-333333333333';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner could not promote an admin'; END IF;
  PERFORM set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
  DELETE FROM workspace_members WHERE user_id = '33333333-3333-3333-3333-333333333333';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: an owner could not leave'; END IF;
END $$;

SELECT 'PASS: only owners manage owners (workspace_members row-level security)';
ROLLBACK;
