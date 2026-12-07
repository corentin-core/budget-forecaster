"""Tests for the amount of one iteration of a planned operation or budget."""

from datetime import date, datetime

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
    SingleDay,
)
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.planned_operation import PlannedOperation


def _rent() -> PlannedOperation:
    return PlannedOperation(
        record_id=1,
        description="Rent",
        amount=Amount(-950.0),
        category=Category.RENT,
        date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
    )


def _groceries() -> Budget:
    return Budget(
        record_id=2,
        description="Groceries",
        amount=Amount(-300.0),
        category=Category.GROCERIES,
        date_range=RecurringDateRange(
            DateRange(date(2025, 1, 1), relativedelta(months=1)),
            relativedelta(months=1),
        ),
    )


class TestAmountOf:
    """The amount of an iteration, its own or the usual one."""

    def test_own_amount_replaces_the_usual_one_for_that_iteration_only(self) -> None:
        """March costs 1 000, February and April keep 950."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        assert (
            rent.amount_of(date(2025, 2, 5)),
            rent.amount_of(date(2025, 3, 5)),
            rent.amount_of(date(2025, 4, 5)),
        ) == (-950.0, -1000.0, -950.0)

    def test_usual_amount_removes_the_own_amount(self) -> None:
        """Setting the usual amount back leaves no own amount."""
        rent = (
            _rent()
            .with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))
            .with_iteration_amount(date(2025, 3, 5), Amount(-950.0))
        )

        assert not rent.iteration_amounts

    def test_zero_iteration(self) -> None:
        """Only the iteration set to zero is a zero iteration."""
        rent = _rent().with_iteration_amount(date(2025, 8, 5), Amount(0.0))

        assert (
            rent.is_zero_iteration(date(2025, 8, 5)),
            rent.is_zero_iteration(date(2025, 9, 5)),
        ) == (True, False)


class TestAmountOnPeriod:
    """Period totals count each iteration at its own amount."""

    def test_month_with_own_amount(self) -> None:
        """The month of March totals March's own amount."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        assert rent.amount_on_period(date(2025, 3, 1), date(2025, 3, 31)) == -1000.0

    def test_quarter_with_a_zero_month(self) -> None:
        """A zero iteration adds nothing to a longer period."""
        rent = _rent().with_iteration_amount(date(2025, 2, 5), Amount(0.0))

        assert rent.amount_on_period(date(2025, 1, 1), date(2025, 3, 31)) == -1900.0

    def test_budget_period_spread_by_days(self) -> None:
        """Half of a 400 EUR month is 200 EUR, not half of the usual 300."""
        budget = _groceries().with_iteration_amount(date(2025, 4, 1), Amount(-400.0))

        assert budget.amount_on_period(date(2025, 4, 1), date(2025, 4, 15)) == (
            pytest.approx(-200.0)
        )


class TestInvariants:
    """What an iteration amount refuses."""

    @pytest.mark.parametrize(
        "iteration_date",
        [date(2025, 3, 6), date(2024, 12, 5)],
        ids=["not-an-iteration-start", "before-the-first-iteration"],
    )
    def test_date_must_start_an_iteration(self, iteration_date: date) -> None:
        """A date the recurrence never starts on is refused."""
        with pytest.raises(ValueError, match="no iteration"):
            _rent().with_iteration_amount(iteration_date, Amount(-1000.0))

    def test_datetime_is_refused(self) -> None:
        """A datetime would never match a stored date."""
        with pytest.raises(TypeError, match="datetime"):
            _rent().with_iteration_amount(datetime(2025, 3, 5), Amount(-1000.0))

    def test_one_time_target_is_refused(self) -> None:
        """A one-time target has a single amount: the usual one."""
        one_time = _rent().replace(date_range=SingleDay(date(2025, 3, 5)))

        with pytest.raises(ValueError, match="recurring"):
            one_time.with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

    def test_other_currency_is_refused(self) -> None:
        """The iteration amount is in the target's currency."""
        with pytest.raises(ValueError, match="USD"):
            _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0, "USD"))

    def test_budget_period_cannot_change_sign(self) -> None:
        """An expense budget never gets a positive period."""
        with pytest.raises(ValueError, match="sign"):
            _groceries().with_iteration_amount(date(2025, 4, 1), Amount(50.0))

    def test_planned_operation_can_change_sign(self) -> None:
        """A yearly regularization can turn into a refund."""
        rent = _rent().with_iteration_amount(date(2025, 6, 5), Amount(120.0))

        assert rent.amount_of(date(2025, 6, 5)) == 120.0

    def test_budget_period_start_is_required(self) -> None:
        """A budget iteration is identified by its period start."""
        with pytest.raises(ValueError, match="no iteration"):
            _groceries().with_iteration_amount(date(2025, 4, 10), Amount(-400.0))


class TestCopies:
    """Copies of a target keep or split its iteration amounts."""

    def test_replace_keeps_them(self) -> None:
        """Renaming the target keeps its iteration amounts."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        assert rent.replace(description="Loyer").iteration_amounts == {
            date(2025, 3, 5): Amount(-1000.0)
        }

    def test_split_distributes_them_around_the_split_date(self) -> None:
        """Each side of a split keeps the amounts of its own iterations."""
        rent = (
            _rent()
            .with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))
            .with_iteration_amount(date(2025, 8, 5), Amount(0.0))
        )

        terminated, continuation = rent.split_at(date(2025, 6, 1))

        assert (
            dict(terminated.iteration_amounts),
            dict(continuation.iteration_amounts),
        ) == (
            {date(2025, 3, 5): Amount(-1000.0)},
            {date(2025, 8, 5): Amount(0.0)},
        )

    def test_budget_split_distributes_them(self) -> None:
        """A budget split keeps the period amounts on the right side."""
        budget = (
            _groceries()
            .with_iteration_amount(date(2025, 2, 1), Amount(-350.0))
            .with_iteration_amount(date(2025, 7, 1), Amount(-400.0))
        )

        terminated, continuation = budget.split_at(date(2025, 6, 1))

        assert (
            dict(terminated.iteration_amounts),
            dict(continuation.iteration_amounts),
        ) == (
            {date(2025, 2, 1): Amount(-350.0)},
            {date(2025, 7, 1): Amount(-400.0)},
        )

    def test_amounts_take_part_in_equality(self) -> None:
        """Two rents that differ only by one iteration amount are not equal."""
        rent = _rent()

        assert rent != rent.with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))
