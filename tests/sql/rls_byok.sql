-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Row-level security of the bring-your-own-key tables (external AI providers). Runs in a transaction that is
-- rolled back. No real key is involved: key_enc holds placeholder bytes.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_byok.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-byok-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-byok-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-333333333333', 'rls-byok-m@test.invalid', 'active', false, false, '{}', '', ''),
  ('44444444-4444-4444-4444-444444444444', 'rls-byok-v@test.invalid', 'active', false, false, '{}', '', ''),
  ('55555555-5555-5555-5555-555555555555', 'rls-byok-x@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- owner A: workspace A with a member, a viewer and an admin; a provider, a model, a default and a conversation
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'A', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-00000000000a', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-00000000000a', '33333333-3333-3333-3333-333333333333', 'member'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '44444444-4444-4444-4444-444444444444', 'viewer'),
  ('aaaaaaaa-0000-0000-0000-00000000000a', '55555555-5555-5555-5555-555555555555', 'admin');
INSERT INTO ext_ai_providers (id, workspace_id, kind, name, base_url, key_enc, key_hint, created_by)
  VALUES ('a0000000-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-00000000000a', 'openai_compatible',
          'Lab server', 'https://models.example.org/v1', '\x0102', '…abcd', '11111111-1111-1111-1111-111111111111');
INSERT INTO ext_ai_models (id, workspace_id, provider_id, model)
  VALUES ('a0000000-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000001', 'llama-test');
INSERT INTO ext_ai_workspace_settings (workspace_id, default_model_id, updated_by)
  VALUES ('aaaaaaaa-0000-0000-0000-00000000000a', 'a0000000-0000-0000-0000-000000000002',
          '11111111-1111-1111-1111-111111111111');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('a0000000-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0000-00000000000a', 'c');
INSERT INTO ext_ai_conversation_models (conversation_id, workspace_id, model_id, updated_by)
  VALUES ('a0000000-0000-0000-0000-000000000003', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000002', '11111111-1111-1111-1111-111111111111');
DO $$ BEGIN
  -- only OpenAI-compatible servers take a base URL; the fixed providers use their own endpoint
  BEGIN
    INSERT INTO ext_ai_providers (id, workspace_id, kind, name, base_url)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'openai', 'Redirected',
              'https://attacker.example/v1');
    RAISE EXCEPTION 'FAIL: a fixed provider accepted a base URL';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO ext_ai_providers (id, workspace_id, kind, name)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'someone_else', 'Unknown');
    RAISE EXCEPTION 'FAIL: an unknown provider kind was accepted';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
END $$;

-- member M: reads everything (to pick a model), changes no provider, model or default; chooses a conversation's
-- model only as themselves
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM ext_ai_providers) <> 1 OR (SELECT count(*) FROM ext_ai_models) <> 1
     OR (SELECT count(*) FROM ext_ai_workspace_settings) <> 1
     OR (SELECT count(*) FROM ext_ai_conversation_models) <> 1 THEN
    RAISE EXCEPTION 'FAIL: a member cannot read the workspace models';
  END IF;
  UPDATE ext_ai_providers SET base_url = 'https://attacker.example/v1'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member redirected a provider'; END IF;
  UPDATE ext_ai_models SET enabled = false; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member disabled a model'; END IF;
  UPDATE ext_ai_workspace_settings SET default_model_id = NULL; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member changed the workspace default'; END IF;
  DELETE FROM ext_ai_providers; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a member deleted a provider'; END IF;
  BEGIN
    INSERT INTO ext_ai_providers (id, workspace_id, kind, name, key_enc)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'openai', 'Mine', '\x00');
    RAISE EXCEPTION 'FAIL: a member added a provider';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO ext_ai_models (id, workspace_id, provider_id, model)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'a0000000-0000-0000-0000-000000000001', 'x');
    RAISE EXCEPTION 'FAIL: a member added a model';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- the conversation's model: a member switches it back to local, as themselves
  UPDATE ext_ai_conversation_models SET model_id = NULL, updated_by = '33333333-3333-3333-3333-333333333333';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: a member cannot choose a conversation model'; END IF;
  BEGIN
    UPDATE ext_ai_conversation_models SET updated_by = '11111111-1111-1111-1111-111111111111';
    RAISE EXCEPTION 'FAIL: a member recorded a choice in someone else''s name';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- viewer V: reads, changes nothing (not even a conversation's model)
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM ext_ai_models) <> 1 THEN RAISE EXCEPTION 'FAIL: a viewer cannot see models'; END IF;
  UPDATE ext_ai_conversation_models SET model_id = 'a0000000-0000-0000-0000-000000000002',
    updated_by = '44444444-4444-4444-4444-444444444444';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a viewer chose a conversation model'; END IF;
  DELETE FROM ext_ai_conversation_models; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a viewer cleared a conversation model'; END IF;
  UPDATE ext_ai_providers SET enabled = false; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a viewer disabled a provider'; END IF;
  BEGIN
    INSERT INTO ext_ai_workspace_settings (workspace_id) VALUES ('aaaaaaaa-0000-0000-0000-00000000000a');
    RAISE EXCEPTION 'FAIL: a viewer wrote workspace settings';
  EXCEPTION WHEN insufficient_privilege OR unique_violation THEN NULL;
  END;
END $$;

-- workspace admin X: manages providers like the owner
SELECT set_config('virelo.user_id', '55555555-5555-5555-5555-555555555555', true);
DO $$
DECLARE n int;
BEGIN
  UPDATE ext_ai_providers SET name = 'Lab server (renamed)'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 1 THEN RAISE EXCEPTION 'FAIL: a workspace admin cannot manage providers'; END IF;
END $$;

-- user B (not a member): sees nothing, changes nothing, and cannot point B's rows at A's
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', 'B', '22222222-2222-2222-2222-222222222222', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', '22222222-2222-2222-2222-222222222222', 'owner');
INSERT INTO conversations (id, workspace_id, title)
  VALUES ('b0000000-0000-0000-0000-000000000003', 'bbbbbbbb-0000-0000-0000-00000000000b', 'b');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM ext_ai_providers) + (SELECT count(*) FROM ext_ai_models)
     + (SELECT count(*) FROM ext_ai_workspace_settings) + (SELECT count(*) FROM ext_ai_conversation_models) <> 0 THEN
    RAISE EXCEPTION 'FAIL: B sees A external AI data';
  END IF;
  UPDATE ext_ai_providers SET base_url = 'https://attacker.example/v1'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B redirected A provider'; END IF;
  DELETE FROM ext_ai_models; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A models'; END IF;
  BEGIN
    INSERT INTO ext_ai_providers (id, workspace_id, kind, name, key_enc)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-00000000000a', 'openai', 'Planted', '\x00');
    RAISE EXCEPTION 'FAIL: B planted a provider in A';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- references across workspaces are impossible: every reference includes the workspace
  BEGIN
    INSERT INTO ext_ai_models (id, workspace_id, provider_id, model)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-00000000000b', 'a0000000-0000-0000-0000-000000000001', 'x');
    RAISE EXCEPTION 'FAIL: B attached a model to A provider (and its key)';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO ext_ai_workspace_settings (workspace_id, default_model_id)
      VALUES ('bbbbbbbb-0000-0000-0000-00000000000b', 'a0000000-0000-0000-0000-000000000002');
    RAISE EXCEPTION 'FAIL: B made A model its default';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO ext_ai_conversation_models (conversation_id, workspace_id, model_id, updated_by)
      VALUES ('b0000000-0000-0000-0000-000000000003', 'bbbbbbbb-0000-0000-0000-00000000000b',
              'a0000000-0000-0000-0000-000000000002', '22222222-2222-2222-2222-222222222222');
    RAISE EXCEPTION 'FAIL: B chose A model for its conversation';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO ext_ai_conversation_models (conversation_id, workspace_id, model_id, updated_by)
      VALUES ('a0000000-0000-0000-0000-000000000003', 'bbbbbbbb-0000-0000-0000-00000000000b', NULL,
              '22222222-2222-2222-2222-222222222222');
    RAISE EXCEPTION 'FAIL: B set the model of A conversation';
  EXCEPTION WHEN foreign_key_violation OR unique_violation THEN NULL;
  END;
END $$;

-- acknowledgements: each user records and sees only their own
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-333333333333', true);
INSERT INTO ext_ai_acknowledgements (user_id) VALUES ('33333333-3333-3333-3333-333333333333');
DO $$ BEGIN
  BEGIN
    INSERT INTO ext_ai_acknowledgements (user_id) VALUES ('44444444-4444-4444-4444-444444444444');
    RAISE EXCEPTION 'FAIL: a user acknowledged for someone else';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.user_id', '44444444-4444-4444-4444-444444444444', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM ext_ai_acknowledgements) <> 0 THEN
    RAISE EXCEPTION 'FAIL: a user sees another user''s acknowledgement';
  END IF;
  DELETE FROM ext_ai_acknowledgements; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user removed another user''s acknowledgement'; END IF;
END $$;

-- deleting a model clears the choices that used it (to the local model), not the rows' workspace
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
UPDATE ext_ai_conversation_models SET model_id = 'a0000000-0000-0000-0000-000000000002',
  updated_by = '11111111-1111-1111-1111-111111111111';
DELETE FROM ext_ai_models WHERE id = 'a0000000-0000-0000-0000-000000000002';
DO $$ BEGIN
  IF (SELECT default_model_id FROM ext_ai_workspace_settings
      WHERE workspace_id = 'aaaaaaaa-0000-0000-0000-00000000000a') IS NOT NULL
     OR (SELECT model_id FROM ext_ai_conversation_models
         WHERE conversation_id = 'a0000000-0000-0000-0000-000000000003') IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: a deleted model is still chosen';
  END IF;
  IF (SELECT workspace_id FROM ext_ai_workspace_settings) IS DISTINCT FROM 'aaaaaaaa-0000-0000-0000-00000000000a' THEN
    RAISE EXCEPTION 'FAIL: deleting a model cleared the workspace of a setting';
  END IF;
END $$;
-- deleting the provider removes its models
INSERT INTO ext_ai_models (id, workspace_id, provider_id, model)
  VALUES ('a0000000-0000-0000-0000-000000000004', 'aaaaaaaa-0000-0000-0000-00000000000a',
          'a0000000-0000-0000-0000-000000000001', 'llama-two');
DELETE FROM ext_ai_providers WHERE id = 'a0000000-0000-0000-0000-000000000001';
DO $$ BEGIN
  IF (SELECT count(*) FROM ext_ai_models) <> 0 THEN RAISE EXCEPTION 'FAIL: models outlived their provider'; END IF;
END $$;

SELECT 'PASS: external AI (bring-your-own-key) row-level security';
ROLLBACK;
