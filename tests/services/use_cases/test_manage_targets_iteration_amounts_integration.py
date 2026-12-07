"""Integration tests: iteration amounts follow their target through its lifecycle."""

from datetime import date
from pathlib import Path

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
    SingleDay,
)
from budget_forecaster.core.types import Category, LinkType
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.infrastructure.persistence.persistent_account import (
    PersistentAccount,
)
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)
from budget_forecaster.services.forecast.forecast_service import ForecastService
from budget_forecaster.services.operation.iteration_resolution_service import (
    IterationResolutionService,
)
from budget_forecaster.services.operation.operation_link_service import (
    OperationLinkService,
)
from budget_forecaster.services.use_cases.manage_targets_use_case import (
    ManageTargetsUseCase,
)
from budget_forecaster.services.use_cases.matcher_cache import MatcherCache

MARCH = date(2025, 3, 1)
JUNE = date(2025, 6, 1)
AUGUST = date(2025, 8, 1)


@pytest.fixture(name="repository")
def repository_fixture(tmp_path: Path) -> SqliteRepository:
    """A real SQLite repository with a rent paid in January and, higher, in March."""
    repo = SqliteRepository(tmp_path / "test.db")
    repo.initialize()
    repo.set_aggregated_account_name("Test")
    repo.upsert_account(
        Account(
            name="BNP",
            balance=1000.0,
            currency="EUR",
            balance_date=date(2025, 3, 15),
            operations=(
                HistoricOperation(
                    unique_id=1,
                    description="RENT JANUARY",
                    amount=Amount(-800.0),
                    category=Category.RENT,
                    operation_date=date(2025, 1, 2),
                ),
                HistoricOperation(
                    unique_id=2,
                    description="RENT MARCH",
                    amount=Amount(-1000.0),
                    category=Category.RENT,
                    operation_date=date(2025, 3, 3),
                ),
            ),
        )
    )
    return repo


@pytest.fixture(name="use_case")
def use_case_fixture(repository: SqliteRepository) -> ManageTargetsUseCase:
    """A ManageTargetsUseCase with real dependencies."""
    persistent_account = PersistentAccount(repository)
    forecast_service = ForecastService(persistent_account, repository)
    return ManageTargetsUseCase(
        forecast_service,
        persistent_account,
        OperationLinkService(repository),
        IterationResolutionService(repository),
        MatcherCache(forecast_service),
    )


@pytest.fixture(name="rent")
def rent_fixture(use_case: ManageTargetsUseCase) -> PlannedOperation:
    """A stored 800 EUR monthly rent, due on the 1st."""
    return use_case.add_planned_operation(
        PlannedOperation(
            record_id=None,
            description="Rent",
            amount=Amount(-800.0),
            category=Category.RENT,
            date_range=RecurringDay(date(2025, 1, 1), relativedelta(months=1)),
        ).set_matcher_params(description_hints={"RENT"})
    )


@pytest.fixture(name="groceries")
def groceries_fixture(use_case: ManageTargetsUseCase) -> Budget:
    """A stored 300 EUR monthly groceries budget."""
    return use_case.add_budget(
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


def _set(
    use_case: ManageTargetsUseCase,
    target: PlannedOperation | Budget,
    amounts: dict[date, float],
) -> None:
    assert target.id is not None
    kind = LinkType.BUDGET if isinstance(target, Budget) else LinkType.PLANNED_OPERATION
    for iteration_date, amount in amounts.items():
        use_case.set_iteration_amount(kind, target.id, iteration_date, Amount(amount))


class TestSetIterationAmount:
    """Setting and restoring the amount of one iteration."""

    def test_set_then_restore(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """The usual amount sent back removes the stored one."""
        assert rent.id is not None
        _set(use_case, rent, {MARCH: -1000.0})
        stored = repository.get_planned_operation_by_id(rent.id).iteration_amounts

        _set(use_case, rent, {MARCH: -800.0})

        assert (
            stored,
            repository.get_planned_operation_by_id(rent.id).iteration_amounts,
        ) == ({MARCH: Amount(-1000.0)}, {})

    def test_links_the_payment_the_new_amount_now_matches(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """March paid 1 000 EUR: it matches once March is planned at 1 000."""
        before = repository.get_link_for_operation(2)

        _set(use_case, rent, {MARCH: -1000.0})

        link = repository.get_link_for_operation(2)
        assert (before, link is not None and link.iteration_date) == (None, MARCH)

    def test_budget_period(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        groceries: Budget,
    ) -> None:
        """A budget period stores its own amount."""
        assert groceries.id is not None
        _set(use_case, groceries, {AUGUST: -400.0})

        assert repository.get_budget_by_id(groceries.id).iteration_amounts == {
            AUGUST: Amount(-400.0)
        }


class TestLifecycle:
    """Edit, end and split keep the stored amounts in step with the target."""

    def test_update_drops_the_amounts_of_iterations_gone(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """Ending the rent in April keeps March and drops June."""
        assert rent.id is not None
        _set(use_case, rent, {MARCH: -1000.0, JUNE: -850.0})
        assert isinstance(rent.date_range, RecurringDay)
        edited = rent.replace(
            date_range=rent.date_range.replace(expiration_date=date(2025, 4, 30)),
            iteration_amounts={},
        )

        result = use_case.update_planned_operation(edited)

        assert (
            result.iteration_amounts,
            repository.get_planned_operation_by_id(rent.id).iteration_amounts,
        ) == ({MARCH: Amount(-1000.0)}, {MARCH: Amount(-1000.0)})

    def test_budget_update_drops_them_too(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        groceries: Budget,
    ) -> None:
        """A budget moved to the 15th has no period starting on the 1st left."""
        assert groceries.id is not None
        _set(use_case, groceries, {AUGUST: -400.0})
        edited = groceries.replace(
            date_range=RecurringDateRange(
                DateRange(date(2025, 1, 15), relativedelta(months=1)),
                relativedelta(months=1),
            ),
            iteration_amounts={},
        )

        use_case.update_budget(edited)

        assert repository.get_budget_by_id(groceries.id).iteration_amounts == {}

    def test_end_drops_the_later_amounts(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """Ending the rent mid-April keeps March only."""
        assert rent.id is not None
        _set(use_case, rent, {MARCH: -1000.0, JUNE: -850.0})

        use_case.end_planned_operation(rent.id, date(2025, 4, 15))

        assert repository.get_planned_operation_by_id(rent.id).iteration_amounts == {
            MARCH: Amount(-1000.0)
        }

    def test_split_moves_the_later_amounts(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """Split in May: March stays, August moves to the new rent."""
        assert rent.id is not None
        _set(use_case, rent, {MARCH: -1000.0, AUGUST: 0.0})

        new_op = use_case.split_planned_operation_at_date(
            rent.id, date(2025, 5, 1), Amount(-850.0)
        )

        assert new_op.id is not None
        assert (
            repository.get_planned_operation_by_id(rent.id).iteration_amounts,
            repository.get_planned_operation_by_id(new_op.id).iteration_amounts,
            new_op.iteration_amounts,
        ) == ({MARCH: Amount(-1000.0)}, {AUGUST: Amount(0.0)}, {AUGUST: Amount(0.0)})

    def test_budget_split_moves_them(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        groceries: Budget,
    ) -> None:
        """Split in May: the August period moves to the new budget."""
        assert groceries.id is not None
        _set(use_case, groceries, {MARCH: -350.0, AUGUST: -400.0})

        new_budget = use_case.split_budget_at_date(groceries.id, date(2025, 5, 1))

        assert new_budget.id is not None
        assert (
            repository.get_budget_by_id(groceries.id).iteration_amounts,
            repository.get_budget_by_id(new_budget.id).iteration_amounts,
        ) == ({MARCH: Amount(-350.0)}, {AUGUST: Amount(-400.0)})


class TestEditsThatDropEveryAmount:
    """Edits after which no stored amount can apply any more."""

    def test_planned_operation_turned_one_off(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        rent: PlannedOperation,
    ) -> None:
        """A one-off has its usual amount only, even on the date of an old amount."""
        assert rent.id is not None
        _set(use_case, rent, {MARCH: -1000.0})

        use_case.update_planned_operation(
            rent.replace(date_range=SingleDay(MARCH), iteration_amounts={})
        )

        assert repository.get_planned_operation_by_id(rent.id).iteration_amounts == {}

    def test_budget_turned_income(
        self,
        use_case: ManageTargetsUseCase,
        repository: SqliteRepository,
        groceries: Budget,
    ) -> None:
        """An expense period cannot stay on a budget that became an income."""
        assert groceries.id is not None
        _set(use_case, groceries, {AUGUST: -400.0})

        use_case.update_budget(
            groceries.replace(amount=Amount(300.0), iteration_amounts={})
        )

        assert repository.get_budget_by_id(groceries.id).iteration_amounts == {}
