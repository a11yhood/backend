-- Tighten row-level security. Safe to re-run. NOT yet applied to any database.
--
-- The backend uses the service role, which bypasses RLS, so none of the policies
-- dropped here are needed by it. They only widened what the anon and authenticated
-- keys could do directly.

-- 1) Users are readable by themselves and admins only (users_select_self_or_admin).
--    Earlier migrations already drop this policy; the base schema re-created it.
DROP POLICY IF EXISTS "Users are viewable by everyone" ON public.users;

-- 2) Only the backend writes activity and scraping logs.
DROP POLICY IF EXISTS "System can create user activities" ON public.user_activities;
DROP POLICY IF EXISTS "System can create scraping logs" ON public.scraping_logs;

-- 3) OAuth credentials are never readable through the client keys.
DROP POLICY IF EXISTS "Admins can view oauth configs" ON public.oauth_configs;

-- 4) Storage: changing or deleting an object requires owning it.
DO $$
BEGIN
  IF to_regclass('storage.objects') IS NOT NULL THEN
    DROP POLICY IF EXISTS "Users can update their own images" ON storage.objects;
    CREATE POLICY "Users can update their own images"
      ON storage.objects FOR UPDATE
      TO authenticated
      USING (bucket_id = 'product-images' AND owner = (select auth.uid()));

    DROP POLICY IF EXISTS "Users can delete their own images" ON storage.objects;
    CREATE POLICY "Users can delete their own images"
      ON storage.objects FOR DELETE
      TO authenticated
      USING (bucket_id = 'product-images' AND owner = (select auth.uid()));
  END IF;
END $$;
