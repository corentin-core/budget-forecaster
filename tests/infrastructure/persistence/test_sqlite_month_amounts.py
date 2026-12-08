"""Tests for the month_amounts table: the yearly profile of a target."""
# pylint: disable=too-few-public-methods

import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
)
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)


@pytest.fixture(name="repository")
def repository_fixture(tmp_path: Path) -> Iterator[SqliteRepository]:
    """An initialized repository over a temporary database."""
    with SqliteRepository(tmp_path / "test.db") as repo:
        yield repo


def _canteen(month_amounts: dict[int, Amount]) -> PlannedOperation:
    return PlannedOperation(
        record_id=None,
        description="Canteen",
        amount=Amount(-60.0),
        category=Category.CHILDCARE,
        date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
        month_amounts=month_amounts,
    )


def _groceries(month_amounts: dict[int, Amount]) -> Budget:
    return Budget(
        record_id=None,
        description="Groceries",
        amount=Amount(-300.0),
        category=Category.GROCERIES,
        date_range=RecurringDateRange(
            DateRange(date(2025, 1, 1), relativedelta(months=1)),
            relativedelta(months=1),
        ),
        month_amounts=month_amounts,
    )


SUMMER = {7: Amount(0.0), 8: Amount(0.0)}


class TestRoundTrip:
    """A saved profile comes back with its target."""

    def test_planned_operation(self, repository: SqliteRepository) -> None:
        """Both read paths return the summer months."""
        op_id = repository.upsert_planned_operation(_canteen(SUMMER))

        assert repository.get_planned_operation_by_id(op_id).month_amounts == SUMMER
        (loaded,) = repository.get_all_planned_operations()
        assert loaded.month_amounts == SUMMER

    def test_budget(self, repository: SqliteRepository) -> None:
        """Both read paths return the December month."""
        december = {12: Amount(-450.0)}
        budget_id = repository.upsert_budget(_groceries(december))

        assert repository.get_budget_by_id(budget_id).month_amounts == december
        (loaded,) = repository.get_all_budgets()
        assert loaded.month_amounts == december

    def test_profiles_stay_with_their_kind(self, repository: SqliteRepository) -> None:
        """A budget and a planned operation of the same id keep their own profile."""
        op_id = repository.upsert_planned_operation(_canteen(SUMMER))
        budget_id = repository.upsert_budget(_groceries({}))

        assert op_id == budget_id
        assert repository.get_budget_by_id(budget_id).month_amounts == {}


class TestUpdate:
    """Saving a target replaces its whole profile."""

    def test_update_replaces_the_months(self, repository: SqliteRepository) -> None:
        """August alone is left once July is cleared and December added."""
        op_id = repository.upsert_planned_operation(_canteen(SUMMER))
        edited = {8: Amount(0.0), 12: Amount(-40.0)}

        repository.upsert_planned_operation(_canteen(edited).replace(record_id=op_id))

        assert repository.get_planned_operation_by_id(op_id).month_amounts == edited

    def test_update_clears_the_profile(self, repository: SqliteRepository) -> None:
        """An empty profile leaves no month behind."""
        budget_id = repository.upsert_budget(_groceries({12: Amount(-450.0)}))

        repository.upsert_budget(_groceries({}).replace(record_id=budget_id))

        assert repository.get_budget_by_id(budget_id).month_amounts == {}


class TestDelete:
    """Deleting a target deletes its profile."""

    def test_rows_are_gone(self, repository: SqliteRepository, tmp_path: Path) -> None:
        """No month row outlives its planned operation or budget."""
        op_id = repository.upsert_planned_operation(_canteen(SUMMER))
        budget_id = repository.upsert_budget(_groceries({12: Amount(-450.0)}))

        repository.delete_planned_operation(op_id)
        repository.delete_budget(budget_id)

        with sqlite3.connect(tmp_path / "test.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM month_amounts").fetchone() == (0,)
