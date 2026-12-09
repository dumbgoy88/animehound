-- AnimeHound initial schema.
-- Conventions: timestamps are unix epoch seconds (REAL); JSON columns are TEXT.

-- ===================================================================
-- Catalog (canonical anime works, from offline DB + providers)
-- ===================================================================
CREATE TABLE anime (
    id              INTEGER PRIMARY KEY,
    title           TEXT NOT NULL,           -- canonical (romanized) title
    title_english   TEXT,
    title_japanese  TEXT,
    format          TEXT NOT NULL DEFAULT 'UNKNOWN',  -- TV MOVIE OVA ONA SPECIAL MUSIC UNKNOWN
    episodes        INTEGER,
    status          TEXT,                    -- FINISHED ONGOING UPCOMING UNKNOWN
    year            INTEGER,
    season          TEXT,
    duration_s      INTEGER,                 -- per-episode duration
    synopsis        TEXT,
    picture_url     TEXT,
    thumbnail_url   TEXT,
    origin_country  TEXT,                    -- JP CN KR US ... (NULL unknown)
    is_adult        INTEGER NOT NULL DEFAULT 0,
    source_material TEXT,
    score           REAL,                    -- aggregate 1..10 (offline db mean) for ranking only
    popularity      INTEGER,                 -- member count if known (AniList popularity / MAL members)
    popularity_rank REAL,                    -- 0 (most popular) .. 1 (least), estimated
    franchise_id    INTEGER,                 -- connected component over sequel/prequel/etc
    metadata_confidence REAL NOT NULL DEFAULT 0.5,
    created_at      REAL NOT NULL DEFAULT (unixepoch('subsec')),
    updated_at      REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX idx_anime_year ON anime(year);
CREATE INDEX idx_anime_format ON anime(format);
CREATE INDEX idx_anime_franchise ON anime(franchise_id);

CREATE TABLE anime_titles (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    norm       TEXT NOT NULL,                -- normalized for matching
    kind       TEXT NOT NULL DEFAULT 'synonym',  -- main english japanese synonym user
    PRIMARY KEY (anime_id, title)
);
CREATE INDEX idx_titles_norm ON anime_titles(norm);

CREATE VIRTUAL TABLE anime_titles_fts USING fts5(
    norm, anime_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);

-- Cross-provider identifiers. provider: mal anilist kitsu anidb ann animeplanet tmdb wikidata ...
CREATE TABLE anime_ids (
    anime_id    INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    provider    TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    url         TEXT,
    PRIMARY KEY (provider, provider_id)
);
CREATE INDEX idx_ids_anime ON anime_ids(anime_id);

CREATE TABLE anime_relations (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    related_id INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    relation   TEXT NOT NULL DEFAULT 'RELATED',   -- SEQUEL PREQUEL SIDE_STORY PARENT ALTERNATIVE SPIN_OFF RELATED ...
    source     TEXT NOT NULL DEFAULT 'offline_db',
    PRIMARY KEY (anime_id, related_id, relation)
);
CREATE INDEX idx_rel_related ON anime_relations(related_id);

-- Community recommendation graph (directed, weighted).
CREATE TABLE anime_recs (
    anime_id     INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    rec_anime_id INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    weight       REAL NOT NULL DEFAULT 1,
    source       TEXT NOT NULL,
    PRIMARY KEY (anime_id, rec_anime_id, source)
);
CREATE INDEX idx_recs_target ON anime_recs(rec_anime_id);

-- Tags: both provider vocabulary and personal tags.
CREATE TABLE tags (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    norm        TEXT NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'provider',  -- provider | personal
    group_name  TEXT,
    weight      REAL NOT NULL DEFAULT 1.0,         -- user importance weight
    description TEXT,
    merged_into INTEGER REFERENCES tags(id),
    is_genre    INTEGER NOT NULL DEFAULT 0,
    doc_freq    INTEGER NOT NULL DEFAULT 0,        -- # catalog entries carrying it (for IDF)
    created_at  REAL NOT NULL DEFAULT (unixepoch('subsec')),
    UNIQUE (norm, origin)
);

-- Provider-supplied tags on catalog entries.
CREATE TABLE anime_tags (
    anime_id INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    source   TEXT NOT NULL DEFAULT 'offline_db',
    score    REAL NOT NULL DEFAULT 1.0,     -- relevance (AniList rank/100 etc)
    PRIMARY KEY (anime_id, tag_id, source)
);
CREATE INDEX idx_anime_tags_tag ON anime_tags(tag_id);

CREATE TABLE studios (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    norm TEXT NOT NULL UNIQUE
);
CREATE TABLE anime_studios (
    anime_id  INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    studio_id INTEGER NOT NULL REFERENCES studios(id) ON DELETE CASCADE,
    role      TEXT NOT NULL DEFAULT 'studio',   -- studio | producer
    PRIMARY KEY (anime_id, studio_id, role)
);
CREATE INDEX idx_anime_studios_studio ON anime_studios(studio_id);

CREATE TABLE staff (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    name_native TEXT,
    norm        TEXT NOT NULL,
    provider    TEXT,
    provider_id TEXT,
    UNIQUE (provider, provider_id)
);
CREATE TABLE anime_staff (
    anime_id INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    staff_id INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    role     TEXT NOT NULL,            -- normalized: director writer composer character_design ...
    raw_role TEXT,
    PRIMARY KEY (anime_id, staff_id, role)
);
CREATE INDEX idx_anime_staff_staff ON anime_staff(staff_id);

-- Per-field provenance and provider-specific ratings.
CREATE TABLE field_provenance (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    field      TEXT NOT NULL,
    provider   TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (anime_id, field)
);
CREATE TABLE provider_ratings (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    provider   TEXT NOT NULL,
    score      REAL,
    scale_max  REAL,
    votes      INTEGER,
    popularity INTEGER,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (anime_id, provider)
);
CREATE TABLE anime_enrichment (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    provider   TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    status     TEXT NOT NULL,   -- ok | not_found | error
    PRIMARY KEY (anime_id, provider)
);

-- ===================================================================
-- Providers: cache + health
-- ===================================================================
CREATE TABLE provider_cache (
    provider   TEXT NOT NULL,
    key        TEXT NOT NULL,
    status     INTEGER NOT NULL,
    body       TEXT,
    fetched_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (provider, key)
);
CREATE TABLE provider_health (
    provider      TEXT PRIMARY KEY,
    last_ok       REAL,
    last_error    REAL,
    last_error_msg TEXT,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    requests      INTEGER NOT NULL DEFAULT 0,
    disabled_until REAL
);

-- ===================================================================
-- Local library: roots, scans, files, releases
-- ===================================================================
CREATE TABLE library_roots (
    id        INTEGER PRIMARY KEY,
    path      TEXT NOT NULL UNIQUE,
    kind      TEXT NOT NULL DEFAULT 'torrent',  -- torrent | media | incoming | library(destination)
    enabled   INTEGER NOT NULL DEFAULT 1,
    follow_symlinks INTEGER NOT NULL DEFAULT 0,
    cross_mounts    INTEGER NOT NULL DEFAULT 0,
    device_id INTEGER,          -- st_dev at registration, to detect remounts
    mount_point TEXT,
    last_scan_id INTEGER,
    last_available REAL,
    added_at  REAL NOT NULL DEFAULT (unixepoch('subsec'))
);

CREATE TABLE scans (
    id          INTEGER PRIMARY KEY,
    started_at  REAL NOT NULL,
    finished_at REAL,
    status      TEXT NOT NULL,     -- running | completed | cancelled | failed | interrupted
    root_ids    TEXT NOT NULL,     -- JSON list
    stats       TEXT,              -- JSON
    resume_state TEXT              -- JSON (completed root ids / dirs)
);

-- A "release" is the logical unit discovered on disk: a top-level directory
-- inside a root (a torrent/batch folder) or a loose video file.
CREATE TABLE releases (
    id            INTEGER PRIMARY KEY,
    root_id       INTEGER NOT NULL REFERENCES library_roots(id) ON DELETE CASCADE,
    path          TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    is_dir        INTEGER NOT NULL,
    parsed        TEXT,              -- JSON ParsedRelease
    video_count   INTEGER NOT NULL DEFAULT 0,
    total_size    INTEGER NOT NULL DEFAULT 0,
    content_sig   TEXT,              -- cheap signature of member (path,size,mtime) to skip unchanged
    -- automatic classification
    auto_class    TEXT NOT NULL DEFAULT 'uncertain', -- anime probable uncertain non_anime ignored
    auto_confidence REAL NOT NULL DEFAULT 0,
    auto_anime_id INTEGER REFERENCES anime(id) ON DELETE SET NULL,
    auto_reasons  TEXT,              -- JSON list
    candidates    TEXT,              -- JSON list of {anime_id, score}
    -- user overrides (survive rescans; never touched by scanner)
    user_class    TEXT,
    user_anime_id INTEGER REFERENCES anime(id) ON DELETE SET NULL,
    review_state  TEXT NOT NULL DEFAULT 'pending',  -- pending | confirmed | needs_review | dismissed
    -- presence
    status        TEXT NOT NULL DEFAULT 'present',  -- present | missing | unavailable
    torrent_hash  TEXT,
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL,
    last_scan_id  INTEGER
);
CREATE INDEX idx_releases_root ON releases(root_id);
CREATE INDEX idx_releases_anime ON releases(coalesce(user_anime_id, auto_anime_id));

CREATE VIEW release_effective AS
SELECT r.*,
       coalesce(r.user_class, r.auto_class)       AS eff_class,
       coalesce(r.user_anime_id, r.auto_anime_id) AS eff_anime_id
FROM releases r;

CREATE TABLE files (
    id          INTEGER PRIMARY KEY,
    release_id  INTEGER REFERENCES releases(id) ON DELETE CASCADE,
    root_id     INTEGER NOT NULL REFERENCES library_roots(id) ON DELETE CASCADE,
    path        TEXT NOT NULL UNIQUE,
    size        INTEGER NOT NULL,
    mtime_ns    INTEGER NOT NULL,
    dev         INTEGER,
    inode       INTEGER,
    nlink       INTEGER,
    ext         TEXT,
    kind        TEXT NOT NULL,       -- video subtitle audio image archive torrent document software other
    parsed      TEXT,                -- JSON ParsedRelease for this file
    episode     REAL,                -- primary episode number if known
    episode_end REAL,                -- for multi-episode files
    season      INTEGER,
    is_partial  INTEGER NOT NULL DEFAULT 0,   -- .part/.!qB etc
    status      TEXT NOT NULL DEFAULT 'present',
    quick_fp    TEXT,                -- partial fingerprint (head/tail sample)
    full_hash   TEXT,
    media_info  TEXT,                -- JSON (ffprobe)
    first_seen  REAL NOT NULL,
    last_seen   REAL NOT NULL
);
CREATE INDEX idx_files_release ON files(release_id);
CREATE INDEX idx_files_inode ON files(dev, inode);
CREATE INDEX idx_files_size ON files(size);

-- Permanent exclusion / inclusion rules (survive rescans).
CREATE TABLE exclusion_rules (
    id         INTEGER PRIMARY KEY,
    level      TEXT NOT NULL,     -- file directory title franchise glob regex category
    pattern    TEXT NOT NULL,     -- path / anime_id / franchise_id / pattern / category
    action     TEXT NOT NULL DEFAULT 'exclude',  -- exclude | force_anime | force_non_anime
    note       TEXT,
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
    UNIQUE (level, pattern, action)
);

-- ===================================================================
-- Torrent clients (read-only snapshot)
-- ===================================================================
CREATE TABLE torrents (
    client       TEXT NOT NULL,
    info_hash    TEXT NOT NULL,
    name         TEXT NOT NULL,
    save_path    TEXT,
    content_path TEXT,
    state        TEXT,      -- downloading seeding paused completed checking error unknown
    progress     REAL,
    category     TEXT,
    tags         TEXT,      -- JSON list
    total_size   INTEGER,
    last_seen    REAL NOT NULL,
    PRIMARY KEY (client, info_hash)
);
CREATE TABLE torrent_files (
    client    TEXT NOT NULL,
    info_hash TEXT NOT NULL,
    path      TEXT NOT NULL,      -- absolute local path (after path_map)
    size      INTEGER,
    progress  REAL,
    PRIMARY KEY (client, info_hash, path)
);
CREATE INDEX idx_torrent_files_path ON torrent_files(path);

-- ===================================================================
-- Organization plans and the filesystem operation journal
-- ===================================================================
CREATE TABLE plans (
    id          INTEGER PRIMARY KEY,
    created_at  REAL NOT NULL,
    status      TEXT NOT NULL,   -- draft approved applying applied partial cancelled failed rolled_back
    destination TEXT NOT NULL,
    template    TEXT NOT NULL,
    strategy    TEXT NOT NULL,
    options     TEXT,            -- JSON
    summary     TEXT,            -- JSON
    applied_at  REAL
);

CREATE TABLE plan_items (
    id           INTEGER PRIMARY KEY,
    plan_id      INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    release_id   INTEGER REFERENCES releases(id) ON DELETE SET NULL,
    anime_id     INTEGER,
    source_path  TEXT NOT NULL,
    dest_path    TEXT NOT NULL,
    is_dir       INTEGER NOT NULL DEFAULT 0,
    operation    TEXT NOT NULL,  -- hardlink reflink copy symlink move relocate catalog
    file_count   INTEGER NOT NULL DEFAULT 1,
    size         INTEGER NOT NULL DEFAULT 0,
    extra_bytes  INTEGER NOT NULL DEFAULT 0,   -- additional storage consumed
    confidence   REAL,
    torrent      TEXT,           -- JSON {client, hash, state}
    warnings     TEXT,           -- JSON list
    conflict     TEXT,           -- NULL or description
    status       TEXT NOT NULL DEFAULT 'pending', -- pending approved rejected done failed skipped rolled_back
    error        TEXT
);
CREATE INDEX idx_plan_items_plan ON plan_items(plan_id);

CREATE TABLE op_journal (
    id           INTEGER PRIMARY KEY,
    plan_id      INTEGER,
    plan_item_id INTEGER,
    batch        TEXT,           -- groups ops for undo
    op           TEXT NOT NULL,  -- mkdir hardlink reflink copy symlink move relocate
    source       TEXT,
    dest         TEXT NOT NULL,
    tmp_path     TEXT,
    src_dev INTEGER, src_inode INTEGER, src_size INTEGER, src_mtime_ns INTEGER,
    dst_dev INTEGER, dst_inode INTEGER, dst_size INTEGER, dst_mtime_ns INTEGER,
    hash         TEXT,
    state        TEXT NOT NULL,  -- intent committed failed rolled_back rollback_failed abandoned
    error        TEXT,
    started_at   REAL NOT NULL,
    finished_at  REAL
);
CREATE INDEX idx_journal_plan ON op_journal(plan_id);
CREATE INDEX idx_journal_state ON op_journal(state);

-- ===================================================================
-- User data
-- ===================================================================
CREATE TABLE user_anime (
    anime_id     INTEGER PRIMARY KEY REFERENCES anime(id) ON DELETE CASCADE,
    status       TEXT,          -- watching completed on_hold dropped plan_to_watch (NULL = none)
    rating       REAL,          -- 0..10
    favorite     INTEGER NOT NULL DEFAULT 0,
    not_interested INTEGER NOT NULL DEFAULT 0,
    exclude_training INTEGER NOT NULL DEFAULT 0,
    notes        TEXT,
    episodes_watched INTEGER,
    added_at     REAL NOT NULL DEFAULT (unixepoch('subsec')),
    updated_at   REAL NOT NULL DEFAULT (unixepoch('subsec'))
);

CREATE TABLE user_tags (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    tag_id     INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    polarity   INTEGER NOT NULL DEFAULT 1,   -- +1 positive, 0 neutral, -1 negative
    source     TEXT NOT NULL DEFAULT 'user', -- user | suggested
    confirmed  INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
    PRIMARY KEY (anime_id, tag_id)
);

CREATE TABLE watch_progress (
    anime_id   INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    episode    REAL NOT NULL,
    watched_at REAL NOT NULL,
    PRIMARY KEY (anime_id, episode)
);

-- Explicit feedback log (append-only).
CREATE TABLE feedback (
    id         INTEGER PRIMARY KEY,
    anime_id   INTEGER REFERENCES anime(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,   -- liked loved disliked dropped not_interested watched more_like less_like hide_franchise hide_tag save_later reject accept
    target     TEXT,            -- tag id / franchise id for hide_* kinds
    context    TEXT,            -- JSON (rec run id etc)
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
    undone     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_feedback_anime ON feedback(anime_id);

-- Persistent recommendation decision per anime (rejections never return unless reset).
CREATE TABLE rec_decisions (
    anime_id   INTEGER PRIMARY KEY REFERENCES anime(id) ON DELETE CASCADE,
    decision   TEXT NOT NULL,   -- rejected accepted watchlist watched non_anime skipped
    decided_at REAL NOT NULL
);

CREATE TABLE hidden (
    kind   TEXT NOT NULL,   -- franchise | tag | studio
    value  TEXT NOT NULL,
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
    PRIMARY KEY (kind, value)
);

CREATE TABLE taste_profiles (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    kind       TEXT NOT NULL DEFAULT 'manual',  -- auto (cluster) | manual
    definition TEXT NOT NULL,   -- JSON {seed_anime: [...], tags: {tag_id: weight}, ...}
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec')),
    updated_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);

CREATE TABLE rec_runs (
    id         INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    mode       TEXT NOT NULL,
    params     TEXT NOT NULL,   -- JSON
    seed       INTEGER,
    note       TEXT,            -- e.g. why fewer than requested
    name       TEXT             -- saved session name
);
CREATE TABLE rec_items (
    run_id      INTEGER NOT NULL REFERENCES rec_runs(id) ON DELETE CASCADE,
    anime_id    INTEGER NOT NULL REFERENCES anime(id) ON DELETE CASCADE,
    rank        INTEGER NOT NULL,
    score       REAL NOT NULL,
    signals     TEXT NOT NULL,  -- JSON {signal: normalized value}
    explanation TEXT NOT NULL,  -- JSON
    status      TEXT NOT NULL DEFAULT 'pending',
    decided_at  REAL,
    PRIMARY KEY (run_id, anime_id)
);
CREATE INDEX idx_rec_items_rank ON rec_items(run_id, rank);

CREATE TABLE presets (
    id     INTEGER PRIMARY KEY,
    kind   TEXT NOT NULL,       -- discovery | library_filter
    name   TEXT NOT NULL,
    params TEXT NOT NULL,
    UNIQUE (kind, name)
);

CREATE TABLE smart_collections (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    definition TEXT NOT NULL,   -- JSON filter definition
    builtin    INTEGER NOT NULL DEFAULT 0
);

-- ===================================================================
-- Background tasks (shared queue across GUI/TUI/CLI processes)
-- ===================================================================
CREATE TABLE tasks (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,   -- queued running done failed cancelled
    payload     TEXT,
    progress    REAL NOT NULL DEFAULT 0,
    message     TEXT,
    result      TEXT,
    owner_pid   INTEGER,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
