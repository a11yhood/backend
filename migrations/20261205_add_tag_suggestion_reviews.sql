-- Suggested tags with human review (a11yhood.github.io#510). Safe to re-run.
-- NOT yet applied to any database; apply before deploying the backend that uses it.
--
-- Suggestions themselves are computed on request and not stored. This table
-- keeps each person's decision: one per product and tag, so a suggestion is
-- reviewed once and a rejected tag is not suggested again.

CREATE TABLE IF NOT EXISTS public.tag_suggestion_reviews (
  id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  product_id UUID NOT NULL REFERENCES public.products(id) ON DELETE CASCADE,
  tag_name TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('accepted', 'rejected')),
  method TEXT NOT NULL DEFAULT 'lexicon',
  field TEXT,
  matched_text TEXT,
  reviewed_by UUID REFERENCES public.users(id) ON DELETE SET NULL,
  reviewed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (product_id, tag_name)
);

CREATE INDEX IF NOT EXISTS idx_tag_suggestion_reviews_reviewed_by
  ON public.tag_suggestion_reviews (reviewed_by);

-- Only the backend (service role) reads and writes it; no client-key policies.
ALTER TABLE public.tag_suggestion_reviews ENABLE ROW LEVEL SECURITY;
