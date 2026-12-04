-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Isolation of identity data (identity providers, linked identities, passkeys) at the database layer.
-- Runs in a transaction that is rolled back.
-- Usage: ./infrastructure/install/stack.sh exec -T postgres psql -U virelo -d virelo -v ON_ERROR_STOP=1 -tA < tests/sql/rls_auth.sql
BEGIN;
INSERT INTO users (id, email, status, is_superadmin, totp_enabled, quotas, signup_note, name) VALUES
  ('11111111-1111-1111-1111-111111111111', 'rls-a@test.invalid', 'active', false, false, '{}', '', ''),
  ('22222222-2222-2222-2222-222222222222', 'rls-b@test.invalid', 'active', false, false, '{}', '', '');
SET LOCAL ROLE virelo_app;

-- Providers: only administrators create or change them; disabled ones are hidden from everyone else.
SELECT set_config('virelo.user_id', '11111111-1111-1111-1111-111111111111', true);
DO $$ BEGIN
  BEGIN
    INSERT INTO identity_providers (id, slug, kind, display_name, enabled)
      VALUES ('99999999-0000-0000-0000-000000000001', 'evil', 'oidc', 'Evil', true);
    RAISE EXCEPTION 'FAIL: a user created an identity provider';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
END $$;
SELECT set_config('virelo.is_admin', 'on', true);
INSERT INTO identity_providers (id, slug, kind, display_name, enabled) VALUES
  ('99999999-0000-0000-0000-000000000001', 'acme', 'oidc', 'Acme', true),
  ('99999999-0000-0000-0000-000000000002', 'draft', 'github', 'Draft', false);
SELECT set_config('virelo.is_admin', 'off', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM identity_providers) <> 1 THEN RAISE EXCEPTION 'FAIL: user sees a disabled provider'; END IF;
  UPDATE identity_providers SET client_id = 'x'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: user changed a provider'; END IF;
  DELETE FROM identity_providers; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: user deleted a provider'; END IF;
END $$;

-- User A links an identity and registers a passkey.
INSERT INTO user_identities (id, user_id, provider_id, issuer, subject)
  VALUES ('eeeeeeee-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111',
          '99999999-0000-0000-0000-000000000001', 'https://idp.test.invalid', 'sub-a');
INSERT INTO passkeys (id, user_id, credential_id, public_key, name)
  VALUES ('ffffffff-0000-0000-0000-000000000001', '11111111-1111-1111-1111-111111111111', '\x01', '\x02', 'A key');
DO $$ BEGIN
  IF (SELECT count(*) FROM user_identities) <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot see own identity'; END IF;
  IF (SELECT count(*) FROM passkeys) <> 1 THEN RAISE EXCEPTION 'FAIL: A cannot see own passkey'; END IF;
END $$;

-- User B: sees nothing of A's, changes nothing, cannot plant rows for A.
SELECT set_config('virelo.user_id', '22222222-2222-2222-2222-222222222222', true);
DO $$
DECLARE n int;
BEGIN
  IF (SELECT count(*) FROM user_identities) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A identities'; END IF;
  IF (SELECT count(*) FROM passkeys) <> 0 THEN RAISE EXCEPTION 'FAIL: B sees A passkeys'; END IF;
  UPDATE passkeys SET name = 'pwned'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B renamed A passkey'; END IF;
  DELETE FROM passkeys; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B deleted A passkey'; END IF;
  DELETE FROM user_identities; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B unlinked A identity'; END IF;
  UPDATE user_identities SET user_id = '22222222-2222-2222-2222-222222222222'; GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> 0 THEN RAISE EXCEPTION 'FAIL: B took over A identity'; END IF;
  BEGIN
    INSERT INTO passkeys (user_id, credential_id, public_key, name)
      VALUES ('11111111-1111-1111-1111-111111111111', '\x03', '\x04', 'planted');
    RAISE EXCEPTION 'FAIL: B planted a passkey on A';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  BEGIN
    INSERT INTO user_identities (user_id, provider_id, subject)
      VALUES ('11111111-1111-1111-1111-111111111111', '99999999-0000-0000-0000-000000000001', 'planted');
    RAISE EXCEPTION 'FAIL: B linked an identity to A';
  EXCEPTION WHEN insufficient_privilege THEN NULL;
  END;
  -- The sign-in lookup reveals only the owner id for an exact (provider, issuer, subject).
  IF app_identity_user('99999999-0000-0000-0000-000000000001', 'https://idp.test.invalid', 'sub-a')
     IS DISTINCT FROM '11111111-1111-1111-1111-111111111111'::uuid THEN
    RAISE EXCEPTION 'FAIL: identity lookup';
  END IF;
  IF app_identity_user('99999999-0000-0000-0000-000000000001', 'https://idp.test.invalid', 'other') IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: identity lookup matched a wrong subject';
  END IF;
  -- The same subject from another issuer (e.g. another Entra tenant, or after the issuer changed) is not it.
  IF app_identity_user('99999999-0000-0000-0000-000000000001', 'https://other.test.invalid', 'sub-a') IS NOT NULL THEN
    RAISE EXCEPTION 'FAIL: identity lookup ignored the issuer';
  END IF;
END $$;

-- Nobody signed in: nothing per-user is visible.
SELECT set_config('virelo.user_id', '', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM user_identities) <> 0 OR (SELECT count(*) FROM passkeys) <> 0 THEN
    RAISE EXCEPTION 'FAIL: anonymous context sees identity data';
  END IF;
  IF (SELECT count(*) FROM identity_providers) <> 1 THEN RAISE EXCEPTION 'FAIL: anonymous provider list'; END IF;
END $$;

-- The SECURITY DEFINER lookup can't be redirected through the search path.
RESET ROLE;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_proc
                 WHERE proname = 'app_identity_user' AND prosecdef
                   AND proconfig @> ARRAY['search_path=public, pg_temp']) THEN
    RAISE EXCEPTION 'FAIL: app_identity_user search_path';
  END IF;
  IF has_function_privilege('public', 'app_identity_user(uuid, text, text)', 'EXECUTE') THEN
    RAISE EXCEPTION 'FAIL: app_identity_user is executable by PUBLIC';
  END IF;
END $$;

SELECT 'PASS: identity row-level security';
ROLLBACK;
