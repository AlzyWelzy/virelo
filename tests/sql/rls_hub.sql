-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Community Hub: workspace isolation of installed packages, imports and library items; viewers read only;
-- installation-wide sources and publisher keys are readable by every signed-in user and changed only by
-- administrators, except that a user may record an unknown key as first seen (trust on first use).
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_hub.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-1111111111e1', 'rls-hub-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-2222222222e2', 'rls-hub-b@test.invalid', 'active', false, false, '{}', '', ''),
  ('33333333-3333-3333-3333-3333333333e3', 'rls-hub-v@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- A owns WA (V is a viewer of it); B owns WB.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-1111111111e1', true), set_config('virelo.is_admin', 'off', true);
INSERT INTO workspaces (id, name, created_by, settings)
  VALUES ('aaaaaaaa-0000-0000-0000-0000000000e1', 'WA', '11111111-1111-1111-1111-1111111111e1', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000e1', '11111111-1111-1111-1111-1111111111e1', 'owner');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-0000000000e1', '33333333-3333-3333-3333-3333333333e3', 'viewer');
INSERT INTO hub_installed_packages (id, workspace_id, name, version, licence, author)
  VALUES ('a0a0a0a0-0000-0000-0000-0000000000e1', 'aaaaaaaa-0000-0000-0000-0000000000e1', 'pack-a', '1.0.0', 'MIT', 'A');
INSERT INTO hub_imports (id, workspace_id, created_by, package_name)
  VALUES ('a1a1a1a1-0000-0000-0000-0000000000e1', 'aaaaaaaa-0000-0000-0000-0000000000e1',
          '11111111-1111-1111-1111-1111111111e1', 'pack-a');
INSERT INTO hub_library_items (id, workspace_id, kind, slug, name, data)
  VALUES ('a2a2a2a2-0000-0000-0000-0000000000e1', 'aaaaaaaa-0000-0000-0000-0000000000e1', 'prompt_library', 'p', 'P',
          '{"prompts": [{"title": "t", "text": "x", "tags": []}]}');
DO $$ BEGIN
  IF (SELECT count(*) FROM hub_installed_packages) <> 1 OR (SELECT count(*) FROM hub_imports) <> 1
     OR (SELECT count(*) FROM hub_library_items) <> 1 THEN
    RAISE EXCEPTION 'FAIL: owner cannot see own hub rows';
  END IF;
  -- an import created in someone else's name is refused
  BEGIN
    INSERT INTO hub_imports (workspace_id, created_by, id)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000e1', '22222222-2222-2222-2222-2222222222e2', gen_random_uuid());
    RAISE EXCEPTION 'FAIL: import recorded as another user';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- sources are administrator-only
  BEGIN
    INSERT INTO hub_sources (id, url) VALUES (gen_random_uuid(), 'https://hub.example.org/index.json');
    RAISE EXCEPTION 'FAIL: non-admin added a hub source';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- a user may record an unknown key only as first seen by themselves, never as trusted
  INSERT INTO hub_publishers (fingerprint, public_key, trust, first_seen_by)
    VALUES (repeat('ab', 32), 'x', 'tofu', '11111111-1111-1111-1111-1111111111e1');
  BEGIN
    INSERT INTO hub_publishers (fingerprint, public_key, trust, first_seen_by)
      VALUES (repeat('cd', 32), 'x', 'trusted', '11111111-1111-1111-1111-1111111111e1');
    RAISE EXCEPTION 'FAIL: non-admin trusted a publisher key';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO hub_publishers (fingerprint, public_key, trust, first_seen_by)
      VALUES (repeat('ef', 32), 'x', 'tofu', '22222222-2222-2222-2222-2222222222e2');
    RAISE EXCEPTION 'FAIL: key recorded as seen by another user';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
DO $$ DECLARE n int; BEGIN
  UPDATE hub_publishers SET trust = 'trusted'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: non-admin changed a publisher''s trust'; END IF;
  DELETE FROM hub_publishers; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: non-admin forgot a publisher'; END IF;
END $$;

-- administrator context: add a source
SELECT set_config('virelo.user_id', '', true), set_config('virelo.is_admin', 'on', true);
INSERT INTO hub_sources (id, url) VALUES ('a3a3a3a3-0000-0000-0000-0000000000e1', 'https://rls-hub.example.org/index.json');
UPDATE hub_publishers SET trust = 'trusted' WHERE fingerprint = repeat('ab', 32);

-- V (viewer of WA): reads everything, changes nothing
SELECT set_config('virelo.user_id', '33333333-3333-3333-3333-3333333333e3', true), set_config('virelo.is_admin', 'off', true);
DO $$
DECLARE n int; t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['hub_installed_packages', 'hub_imports', 'hub_library_items'] LOOP
    EXECUTE format('SELECT count(*) FROM %I', t) INTO n;
    IF n <> 1 THEN RAISE EXCEPTION 'FAIL: viewer sees % rows of %', n, t; END IF;
  END LOOP;
  -- installation-wide rows (other rows may exist on a used installation; only this test's rows are counted)
  IF (SELECT count(*) FROM hub_sources WHERE id = 'a3a3a3a3-0000-0000-0000-0000000000e1') <> 1
     OR (SELECT count(*) FROM hub_publishers WHERE fingerprint = repeat('ab', 32) AND trust = 'trusted') <> 1 THEN
    RAISE EXCEPTION 'FAIL: viewer cannot read the test source or publisher';
  END IF;
  FOREACH t IN ARRAY ARRAY['hub_installed_packages', 'hub_imports', 'hub_library_items'] LOOP
    EXECUTE format('DELETE FROM %I', t); GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted from %', t; END IF;
  END LOOP;
  UPDATE hub_library_items SET name = 'x'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer renamed a library item'; END IF;
  BEGIN
    INSERT INTO hub_imports (workspace_id, created_by, id)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000e1', '33333333-3333-3333-3333-3333333333e3', gen_random_uuid());
    RAISE EXCEPTION 'FAIL: viewer started an import';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO hub_library_items (workspace_id, kind, slug, name, id)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000e1', 'prompt_library', 'v', 'V', gen_random_uuid());
    RAISE EXCEPTION 'FAIL: viewer created a library item';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- B (other workspace): sees no workspace rows of WA and cannot write into it
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-2222222222e2', true);
DO $$
DECLARE n int; t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['hub_installed_packages', 'hub_imports', 'hub_library_items'] LOOP
    EXECUTE format('SELECT count(*) FROM %I', t) INTO n;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: outsider sees % rows of %', n, t; END IF;
    EXECUTE format('DELETE FROM %I', t); GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 0 THEN RAISE EXCEPTION 'FAIL: outsider deleted from %', t; END IF;
  END LOOP;
  BEGIN
    INSERT INTO hub_installed_packages (workspace_id, name, version, licence, author, id)
      VALUES ('aaaaaaaa-0000-0000-0000-0000000000e1', 'evil', '1.0.0', 'MIT', 'B', gen_random_uuid());
    RAISE EXCEPTION 'FAIL: outsider installed into another workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- installation-wide rows stay readable
  IF (SELECT count(*) FROM hub_sources WHERE id = 'a3a3a3a3-0000-0000-0000-0000000000e1') <> 1
     OR (SELECT count(*) FROM hub_publishers WHERE fingerprint = repeat('ab', 32)) <> 1 THEN
    RAISE EXCEPTION 'FAIL: signed-in user cannot read sources or publishers';
  END IF;
END $$;

-- signed out: nothing
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM hub_sources) <> 0 OR (SELECT count(*) FROM hub_publishers) <> 0 THEN
    RAISE EXCEPTION 'FAIL: anonymous context reads hub tables';
  END IF;
END $$;

SELECT 'PASS: hub row-level security';
ROLLBACK;
