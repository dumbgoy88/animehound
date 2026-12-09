-- Coarse content category for releases: anime, western_animation, live_action,
-- music, software, document, game, amv, donghua, korean, unknown ...
ALTER TABLE releases ADD COLUMN auto_category TEXT;
ALTER TABLE releases ADD COLUMN user_category TEXT;
ALTER TABLE releases ADD COLUMN incomplete INTEGER NOT NULL DEFAULT 0;
