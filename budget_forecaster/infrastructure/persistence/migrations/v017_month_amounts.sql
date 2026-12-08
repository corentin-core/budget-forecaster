-- v16 -> v17: the yearly profile of a planned operation or budget, one amount per calendar month
CREATE TABLE IF NOT EXISTS month_amounts (
    target_type     TEXT NOT NULL,   -- planned_operation / budget, as in operation_links
    target_id       INTEGER NOT NULL,
    month           INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount          REAL NOT NULL,
    UNIQUE(target_type, target_id, month)
);
