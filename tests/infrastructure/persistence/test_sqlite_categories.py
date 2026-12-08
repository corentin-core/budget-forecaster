"""The categories table: its seed, and the writes that change it."""

import sqlite3
from datetime import date
from pathlib import Path

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import DateRange, SingleDay
from budget_forecaster.core.types import BUILTIN_CATEGORIES, Category, CategorySource
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.category.category_catalog import CategoryEntry
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.infrastructure.persistence.migrations import MIGRATIONS
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)

_DAY = date(2025, 1, 31)


@pytest.fixture(name="repository")
def repository_fixture(tmp_path: Path) -> SqliteRepository:
    """A fresh database with one operation, planned operation and budget in Leisure."""
    repository = SqliteRepository(tmp_path / "test.db")
    repository.initialize()
    repository.set_aggregated_account_name("All")
    repository.upsert_account(
        Account(
            name="BNP",
            balance=0.0,
            currency="EUR",
            balance_date=_DAY,
            operations=(
                HistoricOperation(
                    unique_id=1,
                    description="CINEMA",
                    amount=Amount(-12.0),
                    category=Category.LEISURE,
                    operation_date=_DAY,
                    category_source=CategorySource.MANUAL,
                ),
            ),
        )
    )
    repository.upsert_planned_operation(
        PlannedOperation(
            record_id=None,
            description="Concert",
            amount=Amount(-40.0),
            category=Category.LEISURE,
            date_range=SingleDay(_DAY),
        )
    )
    repository.upsert_budget(
        Budget(
            record_id=None,
            description="Sorties",
            amount=Amount(-100.0),
            category=Category.LEISURE,
            date_range=DateRange(_DAY, relativedelta(months=1)),
        )
    )
    return repository


def test_migration_seeds_every_built_in_category(tmp_path: Path) -> None:
    """An upgraded database starts with the built-in categories, none renamed."""
    conn = sqlite3.connect(tmp_path / "test.db")
    for version in range(1, 19):
        migration = MIGRATIONS[version]
        if isinstance(migration, str):
            conn.executescript(migration)
        else:
            migration(conn)

    conn.executescript(MIGRATIONS[19])

    assert conn.execute("SELECT key, label FROM categories").fetchall() == [
        (category, None) for category in BUILTIN_CATEGORIES
    ]


def test_created_category_is_listed_last(repository: SqliteRepository) -> None:
    """A new category comes back with its label, after the built-in ones."""
    repository.add_category(CategoryEntry(Category("user_1"), "Chèques"))

    assert repository.get_categories()[-1] == CategoryEntry(
        Category("user_1"), "Chèques"
    )


def test_rename_stores_the_label(repository: SqliteRepository) -> None:
    """A renamed built-in category keeps its key and gets a label."""
    repository.rename_category(Category.LEISURE, "Sorties")

    assert CategoryEntry(Category.LEISURE, "Sorties") in repository.get_categories()


def test_delete_moves_what_was_filed_under_it(repository: SqliteRepository) -> None:
    """The operation, the planned operation and the budget move to the replacement."""
    repository.delete_category(Category.LEISURE, Category.HOLIDAYS)

    assert Category.LEISURE not in {e.category for e in repository.get_categories()}
    [operation] = repository.get_all_accounts()[0].operations
    assert operation.category == Category.HOLIDAYS
    assert operation.category_source == CategorySource.MANUAL
    [planned] = repository.get_all_planned_operations()
    assert planned.category == Category.HOLIDAYS
    [budget] = repository.get_all_budgets()
    assert budget.category == Category.HOLIDAYS
