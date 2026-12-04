-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Cross-workspace isolation of brand kits, video templates and video projects, including file references
-- inside their JSON. Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_creative.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-1111111111a1', 'rls-creative-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-2222222222b2', 'rls-creative-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-3333333333c3', 'rls-creative-v@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- A owns workspace WA (V is a viewer of it) with two files; B owns WB with one file.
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
   '11111111-1111-1111-1111-1111111111a1', 'video', 'a.mp4', 'video/mp4', 1, '', 'rls-creative/a1', 'upload', '{}', '{}'),
  ('a5a5a5a5-0000-0000-0000-0000000000a2', 'aaaaaaaa-0000-0000-0000-0000000000a1',
   '11111111-1111-1111-1111-1111111111a1', 'image', 'logo.png', 'image/png', 1, '', 'rls-creative/a2', 'upload', '{}', '{}');
INSERT INTO brand_kits (id, workspace_id, name, is_default, style, fonts, logo_light_asset_id)
  VALUES ('b4b4b4b4-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'Acme', true, '{}',
          '[{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000a2", "family": "X", "role": "body", "format": "ttf"}]',
          'a5a5a5a5-0000-0000-0000-0000000000a2');
INSERT INTO video_templates (id, workspace_id, name, timeline)
  VALUES ('7e7e7e7e-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'T',
          '{"clips": [{"placeholder": "hero"}]}');
INSERT INTO video_projects (id, workspace_id, name, timeline, brand_kit_id)
  VALUES ('9a9a9a9a-0000-0000-0000-0000000000a1', 'aaaaaaaa-0000-0000-0000-0000000000a1', 'P',
          '{"clips": [{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000a1"}]}', 'b4b4b4b4-0000-0000-0000-0000000000a1');
DO $$ BEGIN
  IF (SELECT count(*) FROM brand_kits) <> 1 OR (SELECT count(*) FROM video_templates) <> 1
     OR (SELECT count(*) FROM video_projects) <> 1 THEN
    RAISE EXCEPTION 'FAIL: owner cannot see own creative rows';
  END IF;
  -- one default kit per workspace
  BEGIN
    INSERT INTO brand_kits (id, workspace_id, name, is_default)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'Second', true);
    RAISE EXCEPTION 'FAIL: two default brand kits';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
END $$;

-- B: sees nothing of WA, changes nothing, and cannot point its own rows at WA files or kits.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-2222222222b2', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('bbbbbbbb-0000-0000-0000-0000000000b1', 'WB', '22222222-2222-2222-2222-2222222222b2', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('bbbbbbbb-0000-0000-0000-0000000000b1', '22222222-2222-2222-2222-2222222222b2', 'owner');
INSERT INTO assets (id, workspace_id, created_by, kind, name, mime, size_bytes, sha256, storage_key, source,
                    provenance, meta) VALUES
  ('a5a5a5a5-0000-0000-0000-0000000000b1', 'bbbbbbbb-0000-0000-0000-0000000000b1',
   '22222222-2222-2222-2222-2222222222b2', 'video', 'b.mp4', 'video/mp4', 1, '', 'rls-creative/b1', 'upload', '{}', '{}');
INSERT INTO video_projects (id, workspace_id, name, timeline)
  VALUES ('9a9a9a9a-0000-0000-0000-0000000000b1', 'bbbbbbbb-0000-0000-0000-0000000000b1', 'Mine',
          '{"clips": [{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000b1"}]}');
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM brand_kits) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A brand kits'; END IF;
  IF (SELECT count(*) FROM video_templates) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A templates'; END IF;
  IF (SELECT count(*) FROM video_projects) <> 1 THEN RAISE EXCEPTION 'FAIL: B sees A projects'; END IF;
  UPDATE brand_kits SET name = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B renamed an A brand kit'; END IF;
  DELETE FROM video_projects WHERE workspace_id = 'aaaaaaaa-0000-0000-0000-0000000000a1'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted an A project'; END IF;
  BEGIN
    INSERT INTO brand_kits (id, workspace_id, name)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'Planted');
    RAISE EXCEPTION 'FAIL: B created a brand kit in A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- an A file inside a B timeline (JSON) is refused
  BEGIN
    UPDATE video_projects SET timeline = '{"clips": [{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000a1"}]}'
      WHERE id = '9a9a9a9a-0000-0000-0000-0000000000b1';
    RAISE EXCEPTION 'FAIL: B put an A file in its timeline';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO video_projects (id, workspace_id, name, timeline)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'Steal',
              '{"audio": [{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000a1"}], "captions": null}');
    RAISE EXCEPTION 'FAIL: B created a project with an A file';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- an A file as a B logo column, or in B fonts, is refused
  BEGIN
    INSERT INTO brand_kits (id, workspace_id, name, logo_dark_asset_id)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'Steal', 'a5a5a5a5-0000-0000-0000-0000000000a2');
    RAISE EXCEPTION 'FAIL: B used an A file as its logo';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO brand_kits (id, workspace_id, name, fonts)
      VALUES (gen_random_uuid(), 'bbbbbbbb-0000-0000-0000-0000000000b1', 'Steal',
              '[{"asset_id": "a5a5a5a5-0000-0000-0000-0000000000a2", "family": "X"}]');
    RAISE EXCEPTION 'FAIL: B used an A file as a font';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- an A brand kit on a B project is refused
  BEGIN
    UPDATE video_projects SET brand_kit_id = 'b4b4b4b4-0000-0000-0000-0000000000a1'
      WHERE id = '9a9a9a9a-0000-0000-0000-0000000000b1';
    RAISE EXCEPTION 'FAIL: B used an A brand kit';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- garbage where a file id belongs is refused too
  BEGIN
    UPDATE video_projects SET timeline = '{"clips": [{"asset_id": "not-a-uuid"}]}'
      WHERE id = '9a9a9a9a-0000-0000-0000-0000000000b1';
    RAISE EXCEPTION 'FAIL: B stored a malformed file id';
  EXCEPTION WHEN invalid_text_representation THEN NULL;
  END;
END $$;

-- V (viewer of WA): reads, never writes.
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-3333333333c3', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM brand_kits) <> 1 OR (SELECT count(*) FROM video_projects) <> 1 THEN
    RAISE EXCEPTION 'FAIL: viewer cannot read creative rows';
  END IF;
  UPDATE brand_kits SET name = 'v'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed a brand kit'; END IF;
  UPDATE video_projects SET name = 'v'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer changed a project'; END IF;
  DELETE FROM video_templates; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a template'; END IF;
  BEGIN
    INSERT INTO video_projects (id, workspace_id, name)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-0000000000a1', 'V');
    RAISE EXCEPTION 'FAIL: viewer created a project';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- A: deleting a file a project still uses keeps the project saveable (only new references are checked),
-- and deleting the logo clears the kit's column.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111a1', true);
DELETE FROM assets WHERE id IN ('a5a5a5a5-0000-0000-0000-0000000000a1', 'a5a5a5a5-0000-0000-0000-0000000000a2');
UPDATE video_projects SET name = 'Renamed' WHERE id = '9a9a9a9a-0000-0000-0000-0000000000a1';
UPDATE brand_kits SET name = 'Renamed' WHERE id = 'b4b4b4b4-0000-0000-0000-0000000000a1';
DO $$ BEGIN
  IF (SELECT name FROM video_projects WHERE id = '9a9a9a9a-0000-0000-0000-0000000000a1') <> 'Renamed' THEN
    RAISE EXCEPTION 'FAIL: a project with a deleted file could not be saved';
  END IF;
  IF (SELECT logo_light_asset_id FROM brand_kits) IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: deleting the logo file did not clear the kit';
  END IF;
  DELETE FROM brand_kits;
  IF (SELECT brand_kit_id FROM video_projects WHERE id = '9a9a9a9a-0000-0000-0000-0000000000a1') IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: deleting the brand kit did not clear the project';
  END IF;
END $$;

SELECT 'PASS';
ROLLBACK;
