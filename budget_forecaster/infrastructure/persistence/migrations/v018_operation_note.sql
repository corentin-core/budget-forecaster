-- v17 -> v18: the user's free-text note on an operation
ALTER TABLE operations ADD COLUMN note TEXT;
