"""Tests for the v18 migration adding the note of an operation."""

import sqlite3
from datetime import date
from pathlib import Path

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.types import Category
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.infrastructure.persistence.migrations import MIGRATIONS
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)

_DAY = date(2025, 1, 31)


def _op(unique_id: int, note: str | None) -> HistoricOperation:
    return HistoricOperation(
        unique_id=unique_id,
        description="CHQ 4521873",
        amount=Amount(-60.0),
        category=Category.LEISURE,
        operation_date=_DAY,
        note=note,
    )


def _account(*operations: HistoricOperation) -> Account:
    return Account(
        name="BNP",
        balance=0.0,
        currency="EUR",
        balance_date=_DAY,
        operations=operations,
    )


def test_existing_operations_have_no_note(tmp_path: Path) -> None:
    """Operations stored before v18 keep their rows, with no note."""
    conn = sqlite3.connect(tmp_path / "test.db")
    for version in range(1, 18):
        migration = MIGRATIONS[version]
        if isinstance(migration, str):
            conn.executescript(migration)
        else:
            migration(conn)
    conn.execute("INSERT INTO aggregated_accounts (id, name) VALUES (1, 'All')")
    conn.execute(
        "INSERT INTO accounts (id, aggregated_account_id, name, balance, currency, "
        "balance_date) VALUES (1, 1, 'BNP', 0.0, 'EUR', '2025-01-31')"
    )
    conn.execute(
        "INSERT INTO operations (unique_id, account_id, description, category, "
        "date, amount, currency) VALUES (1, 1, 'op', 'groceries', '2025-01-10', "
        "-1.0, 'EUR')"
    )

    conn.executescript(MIGRATIONS[18])

    assert conn.execute("SELECT unique_id, note FROM operations").fetchall() == [
        (1, None)
    ]


def test_note_round_trips(tmp_path: Path) -> None:
    """The note is saved with the account and read back with the operation."""
    with SqliteRepository(tmp_path / "test.db") as repository:
        repository.set_aggregated_account_name("All")
        repository.upsert_account(_account(_op(1, "Cours de piano"), _op(2, None)))

        accounts = repository.get_all_accounts()

    assert {op.unique_id: op.note for op in accounts[0].operations} == {
        1: "Cours de piano",
        2: None,
    }


def test_update_operation_saves_the_note(tmp_path: Path) -> None:
    """Updating a single operation writes its note too."""
    with SqliteRepository(tmp_path / "test.db") as repository:
        repository.set_aggregated_account_name("All")
        repository.upsert_account(_account(_op(1, None)))

        repository.update_operation(_op(1, "Cours de piano"))
        accounts = repository.get_all_accounts()

    assert accounts[0].operations[0].note == "Cours de piano"
