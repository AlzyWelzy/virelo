-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Voice profiles: cross-workspace isolation, viewers read-only, and the consent rules enforced by the database
-- (consent given by the inserting user, consent and recordings immutable, status set only by the system).
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_voice.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-1111111111a1', 'rls-voice-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-2222222222b2', 'rls-voice-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-3333333333c3', 'rls-voice-v@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- A owns WA (V is a viewer) with a reference recording; B owns WB with one.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-0000000000a1', 'WA', '11111111-1111-1111-1111-1111111111a1', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', '11111111-1111-1111-1111-1111111111a1', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000a1', '33333333-3333-3333-3333-3333333333c3', 'viewer');
INSERT INTO assets (id, workspace_id, created_by, kind, name, mime, size_bytes, sha256, storage_key, source,
                    provenance, meta) VALUES
  ('a5a5a5a5-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1',
   '11111111-1111-1111-1111-1111111111a1', 'audio', 'ref.wav', 'audio/wav', 1, '', 'rls-voice/a1', 'upload', '{}', '{}'),
  ('a5a5a5a5-0000-0000-0000-0000000000a2', 'aaaaaaaa-0000-0000-0000-0000000000a1',
   '11111111-1111-1111-1111-1111111111a1', 'audio', 'other.wav', 'audio/wav', 1, '', 'rls-voice/a2', 'upload', '{}', '{}');
INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement, consent_at,
                            consented_by, created_by, reference_asset_id, status, verification)
  VALUES ('7c7c7c7c-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'Narrator', 'Ada',
          'self', 'I confirm ...', '2000-01-01', '11111111-1111-1111-1111-1111111111a1',
          '11111111-1111-1111-1111-1111111111a1', 'a5a5a5a5-0000-0000-0000-0000000000a1', 'ready', '{"x": 1}');
DO $$
DECLARE n int;
BEGIN
  -- the database decides: consent time is now, status starts pending, results are empty
  IF (SELECT status FROM voice_profiles) <> 'pending' OR (SELECT verification FROM voice_profiles) <> '{}'
     OR (SELECT consent_at FROM voice_profiles) < now() - interval '1 minute' THEN
    RAISE EXCEPTION 'FAIL: a user set the status, results or consent time of a new profile';
  END IF;
  -- consent must come from the inserting user
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by, reference_asset_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'X', 'Ada', 'self', 'I confirm ...',
              '33333333-3333-3333-3333-3333333333c3', '11111111-1111-1111-1111-1111111111a1',
              'a5a5a5a5-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: consent recorded for another user';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- no consent statement, no profile
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by, reference_asset_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'X', 'Ada', 'self', '  ',
              '11111111-1111-1111-1111-1111111111a1', '11111111-1111-1111-1111-1111111111a1',
              'a5a5a5a5-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: profile without a consent statement';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  -- no reference recording, no profile
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'X', 'Ada', 'self', 'I confirm ...',
              '11111111-1111-1111-1111-1111111111a1', '11111111-1111-1111-1111-1111111111a1');
    RAISE EXCEPTION 'FAIL: profile without a reference recording';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  -- the owner can rename, but not change the speaker, the consent, the recording or the status
  UPDATE voice_profiles SET name = 'Host'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot rename'; END IF;
  BEGIN
    UPDATE voice_profiles SET speaker_name = 'Someone else';
    RAISE EXCEPTION 'FAIL: speaker changed';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE voice_profiles SET consent_statement = 'nothing';
    RAISE EXCEPTION 'FAIL: consent statement changed';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE voice_profiles SET reference_asset_id = 'a5a5a5a5-0000-0000-0000-0000000000a2';
    RAISE EXCEPTION 'FAIL: reference recording swapped';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    UPDATE voice_profiles SET status = 'ready';
    RAISE EXCEPTION 'FAIL: a user marked a profile ready';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- B: sees nothing of WA, changes nothing, cannot create a profile there or use a WA recording in WB.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-2222222222b2', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-0000000000b1', 'WB', '22222222-2222-2222-2222-2222222222b2', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('bbbbbbbb-0000-0000-0000-0000000000b1', '22222222-2222-2222-2222-2222222222b2', 'owner');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM voice_profiles) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A voice profiles'; END IF;
  UPDATE voice_profiles SET name = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B renamed an A profile'; END IF;
  DELETE FROM voice_profiles; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted an A profile'; END IF;
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by, reference_asset_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'Planted', 'Ada', 'self', 'I confirm ...',
              '22222222-2222-2222-2222-2222222222b2', '22222222-2222-2222-2222-2222222222b2',
              'a5a5a5a5-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: B created a profile in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by, reference_asset_id)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'Stolen', 'Ada', 'self', 'I confirm ...',
              '22222222-2222-2222-2222-2222222222b2', '22222222-2222-2222-2222-2222222222b2',
              'a5a5a5a5-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: B cloned a recording of A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- V (viewer of WA): reads, but cannot create, change or delete.
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-3333333333c3', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM voice_profiles) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read profiles'; END IF;
  UPDATE voice_profiles SET name = 'v'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer renamed a profile'; END IF;
  DELETE FROM voice_profiles; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a profile'; END IF;
  BEGIN
    INSERT INTO voice_profiles (id, workspace_id, name, speaker_name, consent_basis, consent_statement,
                                consented_by, created_by, reference_asset_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'V', 'Ada', 'self', 'I confirm ...',
              '33333333-3333-3333-3333-3333333333c3', '33333333-3333-3333-3333-3333333333c3',
              'a5a5a5a5-0000-0000-0000-0000000000a1');
    RAISE EXCEPTION 'FAIL: viewer created a profile';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- The system (administrative context, as jobs run) marks the profile ready; the consent still cannot change.
SELECT set_config('virelo.is_admin', 'on', true);
UPDATE voice_profiles SET status = 'ready', verification = '{"checked": true}';
DO $$ BEGIN
  IF (SELECT status FROM voice_profiles) <> 'ready' THEN RAISE EXCEPTION 'FAIL: system cannot mark ready'; END IF;
  BEGIN
    UPDATE voice_profiles SET consent_statement = 'nothing';
    RAISE EXCEPTION 'FAIL: consent statement changed by the system';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', '', true);

-- A: deleting the reference file leaves the profile without a recording (unusable), and deleting the profile
-- removes it for good.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
DELETE FROM assets WHERE id = 'a5a5a5a5-0000-0000-0000-0000000000a1';
DO $$ BEGIN
  IF (SELECT reference_asset_id FROM voice_profiles) IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: deleting the reference file did not clear the profile';
  END IF;
  DELETE FROM voice_profiles;
  IF (SELECT count(*) FROM voice_profiles) <> 0 THEN RAISE EXCEPTION 'FAIL: owner cannot delete'; END IF;
END $$;

SELECT 'PASS';
ROLLBACK;
