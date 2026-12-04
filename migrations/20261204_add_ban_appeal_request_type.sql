-- Add 'ban-appeal' to user_requests.type (a11yhood.github.io#509)
-- 2026-12-04: Any signed-in user can appeal a product ban; moderators/admins review it,
-- and approving an appeal unbans the product.

ALTER TABLE public.user_requests
DROP CONSTRAINT IF EXISTS user_requests_type_check;

ALTER TABLE public.user_requests
ADD CONSTRAINT user_requests_type_check
CHECK (type IN ('moderator', 'admin', 'product-ownership', 'source-domain', 'collection-ownership', 'ban-appeal'));

-- Reviewers can explain a decision (e.g. why an appeal was rejected).
-- The column is in supabase-schema.sql but no earlier migration added it.
ALTER TABLE public.user_requests
ADD COLUMN IF NOT EXISTS reviewer_note TEXT;
