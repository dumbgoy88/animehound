-- The offline database sometimes lists one work twice (e.g. an ANN-only orphan
-- next to the merged entry). Thin duplicates point at their canonical entry.
ALTER TABLE anime ADD COLUMN duplicate_of INTEGER REFERENCES anime(id) ON DELETE SET NULL;
CREATE INDEX idx_anime_duplicate ON anime(duplicate_of);
