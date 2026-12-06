-- Add 'collection-add-product' to user_requests.type
-- 2026-12-06: lets a user ask for a product to be added to a collection they can't edit.
-- Uses the existing product_id and collection_id columns.

ALTER TABLE public.user_requests
DROP CONSTRAINT IF EXISTS user_requests_type_check;

ALTER TABLE public.user_requests
ADD CONSTRAINT user_requests_type_check
CHECK (type IN ('moderator', 'admin', 'product-ownership', 'source-domain', 'collection-ownership', 'collection-add-product'));
