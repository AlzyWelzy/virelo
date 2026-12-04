-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Row-level security for comments, notifications, exports and account deletions. Rolled back at the end.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_collab.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('a1111111-1111-1111-1111-111111111111', 'collab-a@test.invalid', 'active', false, false, '{}', '', 'A'),
  ('b2222222-2222-2222-2222-222222222222', 'collab-b@test.invalid', 'active', false, false, '{}', '', 'B'),
  ('c3333333-3333-3333-3333-333333333333', 'collab-v@test.invalid', 'active', false, false, '{}', '', 'V');
SET LOCAL ROLE virelo_app;

-- A: workspace with a viewer, a conversation, a message, an asset and a comment
SELECT set_config('virelo.user_id', 'a1111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', 'A', 'a1111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', 'a1111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', 'c3333333-3333-3333-3333-333333333333', 'viewer');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('cccccccc-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'secret');
INSERT INTO messages (id, workspace_id, conversation_id, role, content, parts)
  VALUES ('eeeeeeee-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'cccccccc-0000-0000-0000-0000000000a1', 'user', 'hi', '[]');
INSERT INTO comments (id, workspace_id, conversation_id, message_id, author_id, body, mentions)
  VALUES ('dddddddd-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
          'cccccccc-0000-0000-0000-0000000000a1', 'eeeeeeee-0000-0000-0000-0000000000a1',
          'a1111111-1111-1111-1111-111111111111', 'a secret comment', '[]');
INSERT INTO data_exports (id, user_id, kind, workspace_id, status, storage_key, size_bytes, sha256, error, stats, link_hash)
  VALUES (gen_random_uuid(), 'a1111111-1111-1111-1111-111111111111', 'workspace', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'queued',
          '', 0, '', '', '{}', '');
INSERT INTO account_deletions (user_id, status, purge_after, requested_by)
  VALUES ('a1111111-1111-1111-1111-111111111111', 'pending', now() + interval '7 days',
          'a1111111-1111-1111-1111-111111111111');
INSERT INTO notification_prefs (user_id, prefs) VALUES ('a1111111-1111-1111-1111-111111111111', '{}');
DO $$ BEGIN
  IF (SELECT count(*) FROM comments) <> 1 THEN RAISE EXCEPTION 'FAIL: author cannot see own comment'; END IF;
  -- users cannot create notifications (not even for themselves)
  BEGIN
    INSERT INTO notifications (id, user_id, type, title, body, link, data, email_state)
      VALUES (gen_random_uuid(), 'a1111111-1111-1111-1111-111111111111', 'mention', 'x', '', '', '{}', 'none');
    RAISE EXCEPTION 'FAIL: a user created a notification';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- you can only write comments as yourself
  BEGIN
    INSERT INTO comments (id, workspace_id, conversation_id, author_id, body, mentions)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'cccccccc-0000-0000-0000-0000000000a1',
              'c3333333-3333-3333-3333-333333333333', 'impersonated', '[]');
    RAISE EXCEPTION 'FAIL: A wrote a comment as V';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- a user cannot schedule someone else's deletion
  BEGIN
    INSERT INTO account_deletions (user_id, status, purge_after, requested_by)
      VALUES ('b2222222-2222-2222-2222-222222222222', 'pending', now(), 'a1111111-1111-1111-1111-111111111111');
    RAISE EXCEPTION 'FAIL: A scheduled B for deletion';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- and cannot mark their own as purged
  BEGIN
    UPDATE account_deletions SET status = 'purged' WHERE user_id = 'a1111111-1111-1111-1111-111111111111';
    RAISE EXCEPTION 'FAIL: A marked their deletion purged';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- the system (admin context) notifies A
SELECT set_config('virelo.user_id', '', true);
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO notifications (id, user_id, workspace_id, type, title, body, link, data, email_state)
  VALUES ('ffffffff-0000-0000-0000-0000000000a1', 'a1111111-1111-1111-1111-111111111111',
          'aaaaaaaa-0000-0000-0000-0000000000a1', 'mention', 'for A only', '', '', '{}', 'none');
SELECT set_config('virelo.is_admin', 'off', true);

-- V (viewer): reads comments, cannot write, edit or delete them
SELECT set_config('virelo.user_id', 'c3333333-3333-3333-3333-333333333333', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM comments) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read comments'; END IF;
  IF (SELECT count(*) FROM notifications) <> 0 THEN RAISE EXCEPTION 'FAIL: V sees A notifications'; END IF;
  IF (SELECT count(*) FROM data_exports) <> 0 THEN RAISE EXCEPTION 'FAIL: V sees A exports'; END IF;
  BEGIN
    INSERT INTO comments (id, workspace_id, conversation_id, author_id, body, mentions)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'cccccccc-0000-0000-0000-0000000000a1',
              'c3333333-3333-3333-3333-333333333333', 'viewer comment', '[]');
    RAISE EXCEPTION 'FAIL: a viewer wrote a comment';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  UPDATE comments SET body = 'defaced'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer edited a comment'; END IF;
  DELETE FROM comments; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a comment'; END IF;
  BEGIN
    INSERT INTO data_exports (id, user_id, kind, workspace_id, status, storage_key, size_bytes, sha256, error, stats, link_hash)
      VALUES (gen_random_uuid(), 'c3333333-3333-3333-3333-333333333333', 'workspace', 'aaaaaaaa-0000-0000-0000-0000000000a1',
              'queued', '', 0, '', '', '{}', '');
    RAISE EXCEPTION 'FAIL: a viewer started a workspace export';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- B (outsider, with a workspace of their own): sees and changes nothing of A's
SELECT set_config('virelo.user_id', 'b2222222-2222-2222-2222-222222222222', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-0000000000b2', 'B', 'b2222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('bbbbbbbb-0000-0000-0000-0000000000b2', 'b2222222-2222-2222-2222-222222222222', 'owner');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM comments) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A comments'; END IF;
  IF (SELECT count(*) FROM notifications) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A notifications'; END IF;
  IF (SELECT count(*) FROM notification_prefs) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A preferences'; END IF;
  IF (SELECT count(*) FROM data_exports) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A exports'; END IF;
  IF (SELECT count(*) FROM account_deletions) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A deletion'; END IF;
  UPDATE notifications SET read_at = now(); GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B marked A notification read'; END IF;
  UPDATE account_deletions SET status = 'cancelled'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B cancelled A deletion'; END IF;
  DELETE FROM comments; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A comment'; END IF;
  BEGIN
    INSERT INTO comments (id, workspace_id, conversation_id, author_id, body, mentions)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'cccccccc-0000-0000-0000-0000000000a1',
              'b2222222-2222-2222-2222-222222222222', 'planted', '[]');
    RAISE EXCEPTION 'FAIL: B commented in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- a comment in B's own workspace pointing at A's conversation is refused by the target check
  BEGIN
    INSERT INTO comments (id, workspace_id, conversation_id, author_id, body, mentions)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b2', 'cccccccc-0000-0000-0000-0000000000a1',
              'b2222222-2222-2222-2222-222222222222', 'cross-workspace', '[]');
    RAISE EXCEPTION 'FAIL: B attached a comment to A conversation';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO data_exports (id, user_id, kind, workspace_id, status, storage_key, size_bytes, sha256, error, stats, link_hash)
      VALUES (gen_random_uuid(), 'b2222222-2222-2222-2222-222222222222', 'workspace', 'aaaaaaaa-0000-0000-0000-0000000000a1',
              'queued', '', 0, '', '', '{}', '');
    RAISE EXCEPTION 'FAIL: B exported A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- A: the comment survived, the notification is readable and can be marked read
SELECT set_config('virelo.user_id', 'a1111111-1111-1111-1111-111111111111', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT body FROM comments WHERE id = 'dddddddd-0000-0000-0000-0000000000a1') <> 'a secret comment' THEN
    RAISE EXCEPTION 'FAIL: comment was changed';
  END IF;
  UPDATE notifications SET read_at = now(); GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot mark own notification read'; END IF;
  UPDATE account_deletions SET status = 'cancelled'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot cancel own deletion'; END IF;
  -- a deletion request always carries the grace period
  BEGIN
    UPDATE account_deletions SET status = 'pending', purge_after = now();
    RAISE EXCEPTION 'FAIL: A skipped the grace period';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- exports: only the system records the archive; users cannot point an export at another object
  BEGIN
    UPDATE data_exports SET storage_key = 'ws/bbbbbbbb-0000-0000-0000-0000000000b2/x/secret.pdf';
    RAISE EXCEPTION 'FAIL: A pointed an export at another object';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE data_exports SET status = 'ready';
    RAISE EXCEPTION 'FAIL: A marked an export ready';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO data_exports (id, user_id, kind, status, storage_key, size_bytes, sha256, error, stats, link_hash)
      VALUES (gen_random_uuid(), 'a1111111-1111-1111-1111-111111111111', 'personal', 'ready',
              'ws/bbbbbbbb-0000-0000-0000-0000000000b2/x/secret.pdf', 0, '', '', '{}', '');
    RAISE EXCEPTION 'FAIL: A created a ready export';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  UPDATE data_exports SET link_hash = 'h', link_expires_at = now() + interval '15 minutes';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot make a download link'; END IF;
  UPDATE data_exports SET status = 'failed', error = 'could not start'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot mark a queued export failed'; END IF;
  -- authorship of a comment is fixed
  BEGIN
    UPDATE comments SET author_id = 'c3333333-3333-3333-3333-333333333333';
    RAISE EXCEPTION 'FAIL: A re-attributed a comment';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- a message from another conversation cannot anchor a comment
  BEGIN
    INSERT INTO conversations (id, workspace_id, title)
      VALUES ('cccccccc-0000-0000-0000-0000000000a2', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'other');
    INSERT INTO comments (id, workspace_id, conversation_id, message_id, author_id, body, mentions)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'cccccccc-0000-0000-0000-0000000000a2',
              'eeeeeeee-0000-0000-0000-0000000000a1', 'a1111111-1111-1111-1111-111111111111', 'x', '[]');
    RAISE EXCEPTION 'FAIL: message anchored in the wrong conversation';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

SELECT 'PASS';
ROLLBACK;
