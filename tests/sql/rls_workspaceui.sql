-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Invitations at the database layer: who sees them, who answers them, and who can join with them.
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_workspaceui.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rlsw-owner@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'RLSW-Invitee@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rlsw-other@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-444444444444', 'rlsw-admin@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- The owner creates workspace A with an admin (user 4) and invites user 2 as member and an unknown address.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '44444444-4444-4444-4444-444444444444', 'admin');
INSERT INTO workspace_invitations (id, workspace_id, workspace_name, email, role, status, invited_by, expires_at) VALUES
  ('eeeeeeee-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'A', 'rlsw-invitee@TEST.invalid',
   'member', 'pending', '11111111-1111-1111-1111-111111111111', now() + interval '1 day'),
  ('eeeeeeee-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000001', 'A', 'nobody@test.invalid',
   'viewer', 'pending', '11111111-1111-1111-1111-111111111111', now() + interval '1 day'),
  ('eeeeeeee-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0000-000000000001', 'A', 'rlsw-other@test.invalid',
   'member', 'pending', '11111111-1111-1111-1111-111111111111', now() - interval '1 minute');

DO $$
DECLARE n int;
BEGIN
  -- An admin may not invite an owner.
  PERFORM set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
  IF (SELECT count(*) FROM workspace_invitations) <> 3 THEN RAISE EXCEPTION 'FAIL: admin does not see invitations'; END IF;
  BEGIN
    INSERT INTO workspace_invitations (id, workspace_id, workspace_name, email, role, status, invited_by, expires_at)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'A', 'x@test.invalid', 'owner', 'pending',
              '44444444-4444-4444-4444-444444444444', now() + interval '1 day');
    RAISE EXCEPTION 'FAIL: admin invited an owner';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;

  -- A stranger (user 3) sees nothing: not the workspace's invitations, and its own one only because it is addressed
  -- to it; it cannot join with its expired invitation, nor add itself with any other role.
  PERFORM set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
  IF (SELECT count(*) FROM workspace_invitations) <> 1 THEN RAISE EXCEPTION 'FAIL: stranger sees other invitations'; END IF;
  BEGIN
    INSERT INTO workspace_members (workspace_id, user_id, role)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '33333333-3333-3333-3333-333333333333', 'member');
    RAISE EXCEPTION 'FAIL: stranger joined with an expired invitation';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  UPDATE workspace_invitations SET status = 'accepted'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: stranger answered an expired invitation'; END IF;
  BEGIN
    INSERT INTO workspace_invitations (id, workspace_id, workspace_name, email, role, status, invited_by, expires_at)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'A', 'rlsw-other@test.invalid', 'owner',
              'pending', '33333333-3333-3333-3333-333333333333', now() + interval '1 day');
    RAISE EXCEPTION 'FAIL: stranger created an invitation for itself';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  DELETE FROM workspace_invitations; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: stranger deleted invitations'; END IF;

  -- The invitee (user 2, email matched case-insensitively) sees only its invitation and cannot change the role.
  PERFORM set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
  IF (SELECT count(*) FROM workspace_invitations) <> 1 THEN RAISE EXCEPTION 'FAIL: invitee sees % invitations', (SELECT count(*) FROM workspace_invitations); END IF;
  BEGIN
    UPDATE workspace_invitations SET role = 'owner', status = 'accepted';
    RAISE EXCEPTION 'FAIL: invitee rewrote its role';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- joining with a different role than invited is refused
  BEGIN
    INSERT INTO workspace_members (workspace_id, user_id, role)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'owner');
    RAISE EXCEPTION 'FAIL: invitee joined as owner';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- adding someone else with the invitation is refused
  BEGIN
    INSERT INTO workspace_members (workspace_id, user_id, role)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '33333333-3333-3333-3333-333333333333', 'member');
    RAISE EXCEPTION 'FAIL: invitee added another user';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- the invited role works, then the invitation is closed
  INSERT INTO workspace_members (workspace_id, user_id, role)
    VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'member');
  UPDATE workspace_invitations SET status = 'accepted', responded_at = now()
    WHERE id = 'eeeeeeee-0000-0000-0000-000000000001'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: invitee could not accept'; END IF;
  -- once accepted it cannot be reopened by the invitee
  UPDATE workspace_invitations SET status = 'pending' WHERE id = 'eeeeeeee-0000-0000-0000-000000000001';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: invitee reopened an accepted invitation'; END IF;
  -- now a member (not a manager), it no longer sees the workspace's other invitations
  IF (SELECT count(*) FROM workspace_invitations) <> 1 THEN RAISE EXCEPTION 'FAIL: plain member sees all invitations'; END IF;
END $$;

SELECT 'PASS: workspace invitations row-level security';
ROLLBACK;
