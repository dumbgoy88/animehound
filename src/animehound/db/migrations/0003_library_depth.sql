-- Depth (in directories below the root) at which a library root's release
-- folders live. Organized libraries using e.g. "{format}/{title} ({year})"
-- have depth 2 so the "TV" folder is not mistaken for a release.
ALTER TABLE library_roots ADD COLUMN release_depth INTEGER NOT NULL DEFAULT 1;
