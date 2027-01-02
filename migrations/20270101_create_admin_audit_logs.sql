-- Persistent audit log for account administration (#333)
-- Records role changes, bans, unbans, and account deletions in the database.
-- No ON DELETE CASCADE on actor/target IDs so entries persist even after an account is deleted.

CREATE TABLE IF NOT EXISTS public.admin_audit_logs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actor_user_id UUID,
  actor_username TEXT,
  target_user_id UUID,
  target_username TEXT,
  action TEXT NOT NULL CHECK (action IN ('role_change', 'ban', 'unban', 'delete')),
  old_value TEXT,
  new_value TEXT,
  reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_logs_created_at
  ON public.admin_audit_logs (created_at DESC);

ALTER TABLE public.admin_audit_logs ENABLE ROW LEVEL SECURITY;

-- Readable by admins only; clients cannot insert, update, or delete entries.
-- The backend writes using service_role (which bypasses RLS).
REVOKE ALL ON public.admin_audit_logs FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.admin_audit_logs TO authenticated;
GRANT ALL ON public.admin_audit_logs TO service_role;

DROP POLICY IF EXISTS admin_audit_logs_select_admin ON public.admin_audit_logs;
CREATE POLICY admin_audit_logs_select_admin
  ON public.admin_audit_logs
  FOR SELECT
  TO authenticated
  USING (public.is_admin());
