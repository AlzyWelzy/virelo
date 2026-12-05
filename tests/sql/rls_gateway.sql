-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Row-level security of the model gateway tables: model aliases (everyone reads, administrators write) and the
-- request log (a user reads their own rows, administrators read all; only the gateway, as administrator, writes).
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_gateway.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-gw-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-gw-b@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- the gateway (administrator context) records a request for each user
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO gateway_requests (id, user_id, protocol, alias, status_code, prompt_tokens, completion_tokens) VALUES
  ('a0000000-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', 'anthropic', 'virelo-coder', 200, 10, 5),
  ('b0000000-0000-0000-0000-000000000001', '22222222-2222-2222-2222-222222222222', 'openai_chat', 'virelo-general', 200, 7, 3);
INSERT INTO model_aliases (alias, upstream, served_model) VALUES ('rls-test-alias', 'llm', 'virelo-chat');
DO $$ BEGIN
  IF (SELECT count(*) FROM gateway_requests WHERE id IN ('a0000000-0000-0000-0000-000000000001',
      'b0000000-0000-0000-0000-000000000001')) <> 2 THEN
    RAISE EXCEPTION 'FAIL: an administrator cannot read the request log';
  END IF;
  BEGIN
    INSERT INTO model_aliases (alias, upstream, served_model) VALUES ('Bad Alias!', 'llm', 'x');
    RAISE EXCEPTION 'FAIL: an invalid alias name was accepted';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  BEGIN
    INSERT INTO model_aliases (alias, upstream, served_model) VALUES ('rls-other', 'somewhere', 'x');
    RAISE EXCEPTION 'FAIL: an unknown upstream was accepted';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', 'off', true);

-- user A: reads only their own requests, every alias, and changes nothing
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM gateway_requests) <> 1
     OR (SELECT user_id FROM gateway_requests) <> '11111111-1111-1111-1111-111111111111' THEN
    RAISE EXCEPTION 'FAIL: a user sees requests that are not theirs';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM model_aliases WHERE alias = 'rls-test-alias') THEN
    RAISE EXCEPTION 'FAIL: a user cannot read model aliases';
  END IF;
  UPDATE gateway_requests SET prompt_tokens = 0; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user changed their request log (and so their token usage)'; END IF;
  DELETE FROM gateway_requests; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user deleted their request log'; END IF;
  UPDATE model_aliases SET served_model = 'elsewhere'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user repointed a model alias'; END IF;
  DELETE FROM model_aliases; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: a user deleted a model alias'; END IF;
  BEGIN
    INSERT INTO gateway_requests (id, user_id, protocol, status_code)
      VALUES (gen_random_uuid(), '11111111-1111-1111-1111-111111111111', 'anthropic', 200);
    RAISE EXCEPTION 'FAIL: a user wrote to the request log';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO model_aliases (alias, upstream, served_model) VALUES ('rls-mine', 'llm', 'x');
    RAISE EXCEPTION 'FAIL: a user added a model alias';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;

-- user B: sees only B's row
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM gateway_requests) <> 1
     OR (SELECT user_id FROM gateway_requests) <> '22222222-2222-2222-2222-222222222222' THEN
    RAISE EXCEPTION 'FAIL: user B sees requests that are not theirs';
  END IF;
END $$;

SELECT 'PASS: model gateway row-level security';
ROLLBACK;
