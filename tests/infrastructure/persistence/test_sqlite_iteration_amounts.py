"""Tests for the iteration_amounts table and its repository methods."""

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
from budget_forecaster.core.types import Category, LinkType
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


def _rent(repository: SqliteRepository) -> int:
    return repository.upsert_planned_operation(
        PlannedOperation(
            record_id=None,
            description="Rent",
            amount=Amount(-950.0),
            category=Category.RENT,
            date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
        )
    )


def _groceries(repository: SqliteRepository) -> int:
    return repository.upsert_budget(
        Budget(
            record_id=None,
            description="Groceries",
            amount=Amount(-300.0),
            category=Category.GROCERIES,
            date_range=RecurringDateRange(
                DateRange(date(2025, 1, 1), relativedelta(months=1)),
                relativedelta(months=1),
            ),
        )
    )


class TestLoading:
    """Loaded targets carry their iteration amounts."""

    def test_planned_operation_by_id(self, repository: SqliteRepository) -> None:
        """The amount stored for March comes back on the planned operation."""
        op_id = _rent(repository)
        repository.upsert_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), -1000.0
        )

        loaded = repository.get_planned_operation_by_id(op_id)

        assert loaded.iteration_amounts == {date(2025, 3, 5): Amount(-1000.0)}

    def test_all_budgets(self, repository: SqliteRepository) -> None:
        """Each budget gets its own amounts, not another target's."""
        budget_id = _groceries(repository)
        op_id = _rent(repository)
        repository.upsert_iteration_amount(
            LinkType.BUDGET, budget_id, date(2025, 7, 1), -400.0
        )
        # Same id, other kind of target: must not leak onto the budget.
        repository.upsert_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), -1000.0
        )

        (budget,) = repository.get_all_budgets()

        assert budget.iteration_amounts == {date(2025, 7, 1): Amount(-400.0)}

    def test_upsert_replaces_the_amount(self, repository: SqliteRepository) -> None:
        """Storing March twice keeps the latest amount."""
        op_id = _rent(repository)
        for amount in (-1000.0, -1020.0):
            repository.upsert_iteration_amount(
                LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), amount
            )

        (loaded,) = repository.get_all_planned_operations()

        assert loaded.iteration_amounts == {date(2025, 3, 5): Amount(-1020.0)}

    def test_delete_brings_back_the_usual_amount(
        self, repository: SqliteRepository
    ) -> None:
        """A deleted iteration amount leaves the usual one."""
        op_id = _rent(repository)
        repository.upsert_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), -1000.0
        )
        repository.delete_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5)
        )

        assert repository.get_planned_operation_by_id(op_id).iteration_amounts == {}

    def test_updating_the_target_keeps_them(self, repository: SqliteRepository) -> None:
        """Saving the target row, as its edit form does, leaves its amounts."""
        op_id = _rent(repository)
        repository.upsert_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), -1000.0
        )
        edited = repository.get_planned_operation_by_id(op_id).replace(
            description="Loyer", iteration_amounts={}
        )

        repository.upsert_planned_operation(edited)

        assert repository.get_planned_operation_by_id(op_id).iteration_amounts == {
            date(2025, 3, 5): Amount(-1000.0)
        }


class TestDeletingTheTarget:
    """Deleting a target deletes its iteration amounts."""

    def test_planned_operation(
        self, repository: SqliteRepository, tmp_path: Path
    ) -> None:
        """No row is left behind for a deleted planned operation."""
        op_id = _rent(repository)
        repository.upsert_iteration_amount(
            LinkType.PLANNED_OPERATION, op_id, date(2025, 3, 5), -1000.0
        )

        repository.delete_planned_operation(op_id)

        assert _rows(tmp_path) == []

    def test_budget(self, repository: SqliteRepository, tmp_path: Path) -> None:
        """No row is left behind for a deleted budget."""
        budget_id = _groceries(repository)
        repository.upsert_iteration_amount(
            LinkType.BUDGET, budget_id, date(2025, 7, 1), -400.0
        )

        repository.delete_budget(budget_id)

        assert _rows(tmp_path) == []


def _rows(tmp_path: Path) -> list[tuple[str, int, str, float]]:
    with sqlite3.connect(tmp_path / "test.db") as conn:
        return conn.execute(
            "SELECT target_type, target_id, iteration_date, amount FROM iteration_amounts"
        ).fetchall()
