-- Prevent removing the last admin (#335)
-- Serializes admin role updates with a transaction-scoped advisory lock so
-- two simultaneous demotions cannot both succeed and leave zero admins.

CREATE OR REPLACE FUNCTION public.admin_update_user_role(
  admin_user_id UUID,
  target_user_id UUID,
  new_role TEXT
) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
  current_target_role TEXT;
  other_admin_count INTEGER;
  updated_user JSONB;
BEGIN
  -- Serialize concurrent admin role changes so two simultaneous demotions
  -- cannot both observe another admin and leave zero admins.
  PERFORM pg_advisory_xact_lock(hashtext('public.admin_update_user_role'));

  -- Verify the caller is an admin
  IF NOT EXISTS(SELECT 1 FROM users WHERE id = admin_user_id AND role = 'admin') THEN
    RAISE EXCEPTION 'Only admins can change roles';
  END IF;

  -- Verify the new role is valid
  IF new_role NOT IN ('user', 'moderator', 'admin') THEN
    RAISE EXCEPTION 'Invalid role: %', new_role;
  END IF;

  -- Look up target user's current role
  SELECT role INTO current_target_role FROM users WHERE id = target_user_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'User not found: %', target_user_id;
  END IF;

  -- Refuse any role change that would leave zero admins (including self-demotion)
  IF current_target_role = 'admin' AND new_role <> 'admin' THEN
    SELECT COUNT(*) INTO other_admin_count
    FROM users
    WHERE role = 'admin' AND id <> target_user_id;

    IF other_admin_count = 0 THEN
      RAISE EXCEPTION 'Cannot remove the last admin';
    END IF;
  END IF;

  -- Disable trigger for this transaction to avoid the role-change check
  -- (since we're doing the admin check ourselves)
  ALTER TABLE users DISABLE TRIGGER trg_prevent_role_change;

  -- Update the target user's role
  UPDATE users
  SET role = new_role, updated_at = NOW()
  WHERE id = target_user_id
  RETURNING to_jsonb(users.*) INTO updated_user;

  -- Re-enable trigger
  ALTER TABLE users ENABLE TRIGGER trg_prevent_role_change;

  IF updated_user IS NULL THEN
    RAISE EXCEPTION 'User not found: %', target_user_id;
  END IF;

  RETURN updated_user;
END;
$$;

-- Keep RPC restricted to service_role only (no anon/authenticated access)
REVOKE EXECUTE ON FUNCTION public.admin_update_user_role(UUID, UUID, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.admin_update_user_role(UUID, UUID, TEXT) TO service_role;
