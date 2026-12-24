-- Manga mode keeps its catalog and reading list in a second database file with this same
-- schema (kv "medium" = "manga"): a manga is an `anime` row and its chapters are `episodes`.
-- What has no anime counterpart lives here.
CREATE TABLE manga_extra (
    series_id     INTEGER PRIMARY KEY REFERENCES anime(id) ON DELETE CASCADE,
    volumes       REAL,
    has_anime     INTEGER NOT NULL DEFAULT 0,
    anime_start   TEXT,          -- where the anime starts and stops, as MangaUpdates words it:
    anime_end     TEXT,          -- "Vol 5, Chap 12 (S1) / Chap 46 (S2)"
    content       TEXT           -- safe | suggestive | erotica
);
CREATE INDEX idx_manga_extra_anime ON manga_extra(has_anime);
