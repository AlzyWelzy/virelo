-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Evaluation lab isolation at the database layer (migration admin_01). Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_evals.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-eval-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-eval-b@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- user A: two workspaces, a dataset with a case, and a run in the first
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspaces (id, name, created_by, settings) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', 'A1', '11111111-1111-1111-1111-111111111111', '{}'),
  ('aaaaaaaa-0000-0000-0000-000000000002', 'A2', '11111111-1111-1111-1111-111111111111', '{}');
INSERT INTO workspace_members (workspace_id, user_id, role) VALUES
  ('aaaaaaaa-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'owner'),
  ('aaaaaaaa-0000-0000-0000-000000000002', '11111111-1111-1111-1111-111111111111', 'owner');
INSERT INTO eval_datasets (id, workspace_id, name, description)
  VALUES ('dddddddd-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'secret set', '');
INSERT INTO eval_cases (id, workspace_id, dataset_id, seq, input, expected, rubric, checks, tags)
  VALUES ('cccccccc-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'dddddddd-0000-0000-0000-000000000001', 0, 'secret question', 'secret answer', '', '[]', '[]');
INSERT INTO eval_runs (id, workspace_id, dataset_id, name, target, judge, status, config, metrics, case_count, error)
  VALUES ('eeeeeeee-0000-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001',
          'dddddddd-0000-0000-0000-000000000001', 'r', '{"type": "chat"}', false, 'queued', '{}', '{}', 1, '');
DO $$ BEGIN
  IF (SELECT count(*) FROM eval_cases) <> 1 THEN RAISE EXCEPTION 'FAIL: owner cannot see own eval case'; END IF;
  -- Results are written by the system only: a member cannot forge a score.
  BEGIN
    INSERT INTO eval_results (workspace_id, run_id, case_id, seq, input, expected, tags, output, checks, score,
                              passed, latency_s, usage, trace, error)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'eeeeeeee-0000-0000-0000-000000000001',
              'cccccccc-0000-0000-0000-000000000001', 0, '', '', '[]', 'x', '[]', 1, true, 0, '{}', '[]', '');
    RAISE EXCEPTION 'FAIL: a member wrote an eval result';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- A child row can never point at a parent in another workspace, even for a member of both workspaces.
  BEGIN
    INSERT INTO eval_cases (id, workspace_id, dataset_id, seq, input, expected, rubric, checks, tags)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000002', 'dddddddd-0000-0000-0000-000000000001', 1, 'x', '', '',
              '[]', '[]');
    RAISE EXCEPTION 'FAIL: case attached to a dataset in another workspace';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO eval_runs (id, workspace_id, dataset_id, name, target, judge, status, config, metrics, case_count, error)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000002', 'dddddddd-0000-0000-0000-000000000001', 'x', '{}', false,
              'queued', '{}', '{}', 0, '');
    RAISE EXCEPTION 'FAIL: run attached to a dataset in another workspace';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
  -- A baseline must be a run of the same workspace.
  INSERT INTO eval_datasets (id, workspace_id, name, description)
    VALUES ('dddddddd-0000-0000-0000-000000000002', 'aaaaaaaa-0000-0000-0000-000000000002', 'other set', '');
  BEGIN
    INSERT INTO eval_runs (id, workspace_id, dataset_id, name, target, judge, status, config, metrics, case_count, error,
                           baseline_run_id)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000002', 'dddddddd-0000-0000-0000-000000000002', 'x', '{}',
              false, 'queued', '{}', '{}', 0, '', 'eeeeeeee-0000-0000-0000-000000000001');
    RAISE EXCEPTION 'FAIL: baseline run in another workspace';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;

-- the system (job context) writes a result
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO eval_results (workspace_id, run_id, case_id, seq, input, expected, tags, output, checks, score, passed,
                          latency_s, usage, trace, error)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', 'eeeeeeee-0000-0000-0000-000000000001',
          'cccccccc-0000-0000-0000-000000000001', 0, 'q', 'a', '[]', 'secret output', '[]', 1, true, 0, '{}', '[]', '');
DO $$ BEGIN
  BEGIN
    INSERT INTO eval_results (workspace_id, run_id, seq, input, expected, tags, output, checks, score, passed,
                              latency_s, usage, trace, error)
      VALUES ('aaaaaaaa-0000-0000-0000-000000000002', 'eeeeeeee-0000-0000-0000-000000000001', 1, '', '', '[]', '',
              '[]', 0, false, 0, '{}', '[]', '');
    RAISE EXCEPTION 'FAIL: result attached to a run in another workspace';
  EXCEPTION WHEN foreign_key_violation THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', 'off', true);

-- user B (not a member): sees nothing, changes nothing, cannot plant rows in A's workspace
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM eval_datasets) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A datasets'; END IF;
  IF (SELECT count(*) FROM eval_cases) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A cases'; END IF;
  IF (SELECT count(*) FROM eval_runs) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A runs'; END IF;
  IF (SELECT count(*) FROM eval_results) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A results'; END IF;
  UPDATE eval_cases SET expected = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B updated A case'; END IF;
  DELETE FROM eval_runs; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A run'; END IF;
  DELETE FROM eval_results; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A results'; END IF;
  BEGIN
    INSERT INTO eval_cases (id, workspace_id, dataset_id, seq, input, expected, rubric, checks, tags)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 9, 'planted', '', '',
              '[]', '[]');
    RAISE EXCEPTION 'FAIL: B wrote a case into A workspace';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- B as a viewer of A1: may read, may not write
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
INSERT INTO workspace_members (workspace_id, user_id, role)
  VALUES ('aaaaaaaa-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'viewer');
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM eval_results) <> 1 THEN RAISE EXCEPTION 'FAIL: viewer cannot read results'; END IF;
  UPDATE eval_cases SET expected = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer updated a case'; END IF;
  DELETE FROM eval_datasets; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: viewer deleted a dataset'; END IF;
  BEGIN
    INSERT INTO eval_runs (id, workspace_id, dataset_id, name, target, judge, status, config, metrics, case_count, error)
      VALUES (gen_random_uuid(), 'aaaaaaaa-0000-0000-0000-000000000001', 'dddddddd-0000-0000-0000-000000000001', 'v', '{}', false,
              'queued', '{}', '{}', 0, '');
    RAISE EXCEPTION 'FAIL: viewer started a run';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- deleting a case keeps the historical result but clears its case reference
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DELETE FROM eval_cases WHERE id = 'cccccccc-0000-0000-0000-000000000001';
DO $$ BEGIN
  IF (SELECT count(*) FROM eval_results WHERE case_id IS NULL) <> 1 THEN
    RAISE EXCEPTION 'FAIL: result not kept after its case was deleted';
  END IF;
END $$;

SELECT 'PASS: evaluation lab row-level security';
ROLLBACK;
