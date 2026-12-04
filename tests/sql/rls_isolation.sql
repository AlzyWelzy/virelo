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

-- M2 tables: assets, jobs, knowledge base, usage, model registry
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO assets (id, workspace_id, kind, name, mime, size_bytes, sha256, storage_key, source, provenance, meta)
  VALUES ('dddddddd-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'document', 'a.md',
          'text/markdown', 1, '', 'ws/a/a.md', 'upload', '{}', '{}');
INSERT INTO jobs (id, workspace_id, kind, status, priority, queue, input, output, progress, error, workflow_id, usage)
  VALUES ('eeeeeeee-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'knowledge.ingest',
          'queued', 3, 'cpu-default', '{}', '{}', 0, '', 'job-x', '{}');
INSERT INTO knowledge_collections (id, workspace_id, name, description)
  VALUES ('ffffffff-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'K', '');
INSERT INTO knowledge_documents (id, workspace_id, collection_id, title, source_url, status, error, chunk_count, version, meta)
  VALUES ('ffffffff-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000001',
          'ffffffff-0000-0000-0000-000000000001', 'D', '', 'ready', '', 1, 1, '{}');
INSERT INTO knowledge_chunks (workspace_id, collection_id, document_id, seq, text, meta, embedding)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'ffffffff-0000-0000-0000-000000000001',
          'ffffffff-0000-0000-0000-000000000002', 0, 'secret chunk', '{}', array_fill(0.1, ARRAY[1024])::vector);
DO $$ BEGIN
  IF (SELECT count(*) FROM knowledge_chunks) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own chunk'; END IF;
  BEGIN
    INSERT INTO usage_events (workspace_id, kind, quantity, unit, gpu_seconds, model)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'x', 1, 'x', 0, '');
    RAISE EXCEPTION 'FAIL: a user wrote a usage event';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO ai_models (id, task, repo, revision, include, exclude, backend, license, commercial_use, size_gb,
                           vram_gb, status, default_for_task, notes, benchmark, error)
      VALUES ('evil', 'chat', 'x/y', 'main', '[]', '[]', 'vllm', 'x', true, 0, 0, 'installed', true, '', '{}', '');
    RAISE EXCEPTION 'FAIL: a user changed the model registry';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM assets) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A assets'; END IF;
  IF (SELECT count(*) FROM jobs) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A jobs'; END IF;
  IF (SELECT count(*) FROM knowledge_collections) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A collections'; END IF;
  IF (SELECT count(*) FROM knowledge_documents) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A documents'; END IF;
  IF (SELECT count(*) FROM knowledge_chunks) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A chunks'; END IF;
  UPDATE knowledge_chunks SET text = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A chunks'; END IF;
  DELETE FROM assets; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A assets'; END IF;
  BEGIN
    INSERT INTO knowledge_chunks (workspace_id, collection_id, document_id, seq, text, meta, embedding)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'ffffffff-0000-0000-0000-000000000001',
              'ffffffff-0000-0000-0000-000000000002', 1, 'planted', '{}', array_fill(0.1, ARRAY[1024])::vector);
    RAISE EXCEPTION 'FAIL: B planted a chunk in A knowledge base';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- no user context at all: sees nothing
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM conversations) <> 0 THEN RAISE EXCEPTION 'FAIL: anonymous sees conversations'; END IF;
  IF (SELECT count(*) FROM knowledge_chunks) <> 0 THEN RAISE EXCEPTION 'FAIL: anonymous sees chunks'; END IF;
  IF (SELECT count(*) FROM ai_models) = 0 THEN RAISE EXCEPTION 'FAIL: model registry not readable'; END IF;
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
