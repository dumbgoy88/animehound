CREATE TABLE embeddings (
    anime_id INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    model    TEXT NOT NULL,
    dim      INTEGER NOT NULL,
    vec      BLOB NOT NULL,          -- float16 little-endian
    text_sig TEXT,                   -- hash of the embedded text (recompute when it changes)
    created_at REAL NOT NULL,
    PRIMARY KEY (anime_id, model)
);
