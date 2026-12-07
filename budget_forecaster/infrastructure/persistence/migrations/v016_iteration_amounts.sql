-- v15 -> v16: the amount of one iteration of a planned operation or budget
CREATE TABLE IF NOT EXISTS iteration_amounts (
    target_type     TEXT NOT NULL,   -- planned_operation / budget, as in operation_links
    target_id       INTEGER NOT NULL,
    iteration_date  TEXT NOT NULL,   -- the iteration's start date
    amount          REAL NOT NULL,
    UNIQUE(target_type, target_id, iteration_date)
);
