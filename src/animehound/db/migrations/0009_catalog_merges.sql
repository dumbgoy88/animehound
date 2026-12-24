-- One show, several rows: the catalog has since recognized them as the same title.
-- Rewritten by every catalog import; compute_duplicates() turns it into anime.duplicate_of.
CREATE TABLE catalog_merges (
    anime_id INTEGER PRIMARY KEY REFERENCES anime(id) ON DELETE CASCADE,
    into_id  INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE
);
