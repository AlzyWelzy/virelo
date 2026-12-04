-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Row-level security of the social tables. Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_social.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-social-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-social-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rls-social-m@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-444444444444', 'rls-social-v@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- owner A: workspace, settings (approval required), an account, a draft post with one target
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO social_settings (workspace_id, require_approval)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', true);
INSERT INTO social_accounts (id, workspace_id, platform, external_id, handle)
  VALUES ('a0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'mastodon', '42',
          '@a@masto.example');
INSERT INTO social_posts (id, workspace_id, body, status)
  VALUES ('a0000000-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a', 'hello', 'draft');
INSERT INTO social_post_targets (id, workspace_id, post_id, account_id)
  VALUES ('a0000000-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000002', 'a0000000-0000-0000-0000-000000000001');
-- credentials are written and read by the system only
DO $$ BEGIN
  BEGIN
    INSERT INTO social_credentials (account_id, workspace_id, secret_enc)
      VALUES ('a0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', '\x00');
    RAISE EXCEPTION 'FAIL: an owner wrote credentials directly';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO social_credentials (account_id, workspace_id, secret_enc)
  VALUES ('a0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', '\x0102');
SELECT set_config('virelo.is_admin', 'off', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM social_accounts) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own account'; END IF;
  IF (SELECT count(*) FROM social_credentials) <> 0 THEN RAISE EXCEPTION 'FAIL: a user can read credentials'; END IF;
  UPDATE social_credentials SET secret_enc = '\x00'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user rewrote credentials'; END IF;
  IF NOT social_requires_approval('aaaaaaaa-0000-0000-0000-00000000000a') THEN
    RAISE EXCEPTION 'FAIL: approval setting not visible to the policy function';
  END IF;
  -- people never record publishing outcomes
  BEGIN
    UPDATE social_posts SET status = 'published' WHERE id = 'a0000000-0000-0000-0000-000000000002';
    RAISE EXCEPTION 'FAIL: an owner marked a post published';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE social_post_targets SET status = 'published', url = 'https://forged.example';
    RAISE EXCEPTION 'FAIL: an owner forged a publishing outcome';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- an owner schedules directly even when approval is required
  UPDATE social_posts SET status = 'scheduled', scheduled_at = now() + interval '1 day'
    WHERE id = 'a0000000-0000-0000-0000-000000000002';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot schedule'; END IF;
END $$;

-- user B (not a member): sees nothing, changes nothing, plants nothing
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM social_accounts) + (SELECT count(*) FROM social_posts)
     + (SELECT count(*) FROM social_post_targets) + (SELECT count(*) FROM social_settings)
     + (SELECT count(*) FROM social_credentials) <> 0 THEN
    RAISE EXCEPTION 'FAIL: B sees A social data';
  END IF;
  UPDATE social_posts SET body = 'defaced'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B edited A post'; END IF;
  UPDATE social_settings SET paused = true; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B paused A publishing'; END IF;
  DELETE FROM social_accounts; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A account'; END IF;
  BEGIN
    INSERT INTO social_posts (id, workspace_id, body, status)
      VALUES ('b0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'spam', 'scheduled');
    RAISE EXCEPTION 'FAIL: B created a post in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO social_accounts (id, workspace_id, platform, external_id)
      VALUES ('b0000000-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a', 'bluesky', 'did:x');
    RAISE EXCEPTION 'FAIL: B connected an account in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- user B, in a workspace of their own, cannot publish to A's account or attach to A's post (composite keys)
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', 'B', '22222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', '22222222-2222-2222-2222-222222222222', 'owner');
INSERT INTO social_posts (id, workspace_id, body, status)
  VALUES ('b0000000-0000-0000-0000-000000000003', 'bbbbbbbb-0000-0000-0000-00000000000b', 'mine', 'draft');
INSERT INTO social_accounts (id, workspace_id, platform, external_id)
  VALUES ('b0000000-0000-0000-0000-000000000004', 'bbbbbbbb-0000-0000-0000-00000000000b', 'bluesky', 'did:b');
DO $$ BEGIN
  BEGIN
    INSERT INTO social_post_targets (id, workspace_id, post_id, account_id)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-00000000000b', 'b0000000-0000-0000-0000-000000000003',
              'a0000000-0000-0000-0000-000000000001');
    RAISE EXCEPTION 'FAIL: B targeted A account';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO social_post_targets (id, workspace_id, post_id, account_id)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-00000000000b', 'a0000000-0000-0000-0000-000000000002',
              'b0000000-0000-0000-0000-000000000004');
    RAISE EXCEPTION 'FAIL: B attached a target to A post';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  IF (SELECT count(*) FROM social_posts) <> 1 THEN RAISE EXCEPTION 'FAIL: B cannot see own post'; END IF;
  IF (SELECT count(*) FROM social_accounts) <> 1 THEN RAISE EXCEPTION 'FAIL: B sees accounts not their own'; END IF;
END $$;

-- no user context: sees nothing
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM social_accounts) + (SELECT count(*) FROM social_posts) <> 0 THEN
    RAISE EXCEPTION 'FAIL: anonymous sees social data';
  END IF;
END $$;

-- member and viewer of A
RESET ROLE;
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-00000000000a', '33333333-3333-3333-3333-333333333333', 'member'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '44444444-4444-4444-4444-444444444444', 'viewer');
SET LOCAL ROLE virelo_app;

-- member: composes and submits for approval, but cannot schedule while approval is required,
-- cannot connect accounts and cannot change workspace settings
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
INSERT INTO social_posts (id, workspace_id, body, status)
  VALUES ('c0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'member draft', 'draft');
DO $$
DECLARE n int;
BEGIN
  UPDATE social_posts SET status = 'pending_approval' WHERE id = 'c0000000-0000-0000-0000-000000000001';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: member cannot submit for approval'; END IF;
  BEGIN
    UPDATE social_posts SET status = 'scheduled' WHERE id = 'c0000000-0000-0000-0000-000000000001';
    RAISE EXCEPTION 'FAIL: member scheduled around the approval requirement';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO social_posts (id, workspace_id, body, status)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'sneaky', 'scheduled');
    RAISE EXCEPTION 'FAIL: member created a scheduled post around the approval requirement';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO social_accounts (id, workspace_id, platform, external_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'bluesky', 'did:m');
    RAISE EXCEPTION 'FAIL: member connected an account';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  UPDATE social_settings SET require_approval = false; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: member switched approvals off'; END IF;
  UPDATE social_accounts SET policy = '{"autonomous": true}'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: member changed an account policy'; END IF;
END $$;

-- viewer: reads, never writes
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM social_posts) <> 2 THEN RAISE EXCEPTION 'FAIL: viewer cannot read posts'; END IF;
  IF (SELECT count(*) FROM social_accounts) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read accounts'; END IF;
  IF (SELECT count(*) FROM social_credentials) <> 0 THEN RAISE EXCEPTION 'FAIL: viewer reads credentials'; END IF;
  UPDATE social_posts SET body = 'viewer edit'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer edited a post'; END IF;
  DELETE FROM social_posts; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a post'; END IF;
  BEGIN
    INSERT INTO social_posts (id, workspace_id, body, status)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'viewer', 'draft');
    RAISE EXCEPTION 'FAIL: viewer created a post';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- the system starts publishing; while it runs nobody else may change or delete the post
SELECT set_config('virelo.is_admin', 'on', true);
UPDATE social_posts SET status = 'publishing' WHERE id = 'a0000000-0000-0000-0000-000000000002';
UPDATE social_post_targets SET status = 'publishing' WHERE id = 'a0000000-0000-0000-0000-000000000003';
SELECT set_config('virelo.is_admin', 'off', true);
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE social_posts SET body = 'changed mid-publish' WHERE id = 'a0000000-0000-0000-0000-000000000002';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a post was edited while publishing'; END IF;
  DELETE FROM social_posts WHERE id = 'a0000000-0000-0000-0000-000000000002'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a post was deleted while publishing'; END IF;
  DELETE FROM social_post_targets; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a publishing target was deleted'; END IF;
  -- deleting the account takes its credentials and targets with it (foreign keys)
  DELETE FROM social_accounts WHERE id = 'a0000000-0000-0000-0000-000000000001'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot remove an account'; END IF;
END $$;
SELECT set_config('virelo.is_admin', 'on', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM social_credentials) + (SELECT count(*) FROM social_post_targets
      WHERE workspace_id = 'aaaaaaaa-0000-0000-0000-00000000000a') <> 0 THEN
    RAISE EXCEPTION 'FAIL: removing an account left credentials or targets behind';
  END IF;
END $$;

SELECT 'PASS: social row-level security';
ROLLBACK;
