-- Downloads the user explicitly started (nyaa -> torrent client, XDCC).
CREATE TABLE downloads (
    id         INTEGER PRIMARY KEY,
    source     TEXT NOT NULL,      -- nyaa | xdcc
    title      TEXT NOT NULL,
    anime_id   INTEGER REFERENCES anime(id) ON DELETE SET NULL,
    detail     TEXT,               -- JSON (info hash / bot+pack+network ...)
    status     TEXT NOT NULL,      -- sent | queued | connecting | downloading | done | failed | cancelled
    message    TEXT,
    received   INTEGER NOT NULL DEFAULT 0,
    total      INTEGER,
    path       TEXT,
    owner_pid  INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
