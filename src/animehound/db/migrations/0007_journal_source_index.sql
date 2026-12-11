-- the planner looks up earlier placements of a source file
CREATE INDEX IF NOT EXISTS idx_journal_source ON op_journal(source);
