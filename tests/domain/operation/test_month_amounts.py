"""Tests for the yearly profile: one amount per calendar month."""
# pylint: disable=too-few-public-methods

from datetime import date

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    DateRangeInterface,
    RecurringDateRange,
    RecurringDay,
    SingleDay,
)
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.operation_range import takes_month_amounts
from budget_forecaster.domain.operation.planned_operation import PlannedOperation

AUGUST = 8
OCTOBER = 10


def _electricity(
    period: relativedelta = relativedelta(months=1),
    month_amounts: dict[int, Amount] | None = None,
) -> PlannedOperation:
    """80 EUR a month, nothing in August, a 40 EUR refund in October."""
    return PlannedOperation(
        record_id=1,
        description="Electricity",
        amount=Amount(-80.0),
        category=Category.ELECTRICITY,
        date_range=RecurringDay(date(2025, 1, 10), period),
        month_amounts=(
            {AUGUST: Amount(0.0), OCTOBER: Amount(40.0)}
            if month_amounts is None
            else month_amounts
        ),
    )


def _groceries(month_amounts: dict[int, Amount]) -> Budget:
    return Budget(
        record_id=2,
        description="Groceries",
        amount=Amount(-300.0),
        category=Category.GROCERIES,
        date_range=RecurringDateRange(
            DateRange(date(2025, 1, 1), relativedelta(months=1)),
            relativedelta(months=1),
        ),
        month_amounts=month_amounts,
    )


class TestAmountOf:
    """An iteration takes its own amount, else its month's, else the usual one."""

    @pytest.mark.parametrize(
        "iteration_date,expected",
        [
            (date(2025, 7, 10), -80.0),
            (date(2025, 8, 10), 0.0),
            (date(2025, 10, 10), 40.0),
            (date(2026, 8, 10), 0.0),
        ],
        ids=["usual-month", "zero-month", "refund-month", "next-year"],
    )
    def test_month_amount(self, iteration_date: date, expected: float) -> None:
        """Each year, August is off and October is a refund."""
        assert _electricity().amount_of(iteration_date) == expected

    def test_iteration_amount_wins_over_the_month(self) -> None:
        """The regularization known for October 2025 replaces the estimate."""
        electricity = _electricity().with_iteration_amount(
            date(2025, 10, 10), Amount(-150.0)
        )

        assert (
            electricity.amount_of(date(2025, 10, 10)),
            electricity.amount_of(date(2026, 10, 10)),
        ) == (-150.0, 40.0)

    def test_zero_month_is_a_zero_iteration(self) -> None:
        """Nothing is expected in August."""
        assert _electricity().is_zero_iteration(date(2025, 8, 10))

    def test_weekly_iteration_takes_the_month_it_starts_in(self) -> None:
        """A week starting on July 31 is a July one, the next an August one."""
        canteen = PlannedOperation(
            record_id=3,
            description="Canteen",
            amount=Amount(-25.0),
            category=Category.CHILDCARE,
            date_range=RecurringDay(date(2025, 7, 3), relativedelta(weeks=1)),
            month_amounts={AUGUST: Amount(0.0)},
        )

        assert (
            canteen.amount_of(date(2025, 7, 31)),
            canteen.amount_of(date(2025, 8, 7)),
        ) == (-25.0, 0.0)


class TestWithIterationAmount:
    """Setting an occurrence back to its month's amount forgets its own amount."""

    def test_month_amount_restores(self) -> None:
        """October set to the 40 of its month keeps no amount of its own."""
        electricity = (
            _electricity()
            .with_iteration_amount(date(2025, 10, 10), Amount(-150.0))
            .with_iteration_amount(date(2025, 10, 10), Amount(40.0))
        )

        assert electricity.iteration_amounts == {}

    def test_usual_amount_on_a_profiled_month_is_kept(self) -> None:
        """80 in October differs from the 40 of the month, so it is stored."""
        electricity = _electricity().with_iteration_amount(
            date(2025, 10, 10), Amount(-80.0)
        )

        assert electricity.iteration_amounts == {date(2025, 10, 10): Amount(-80.0)}


class TestTakesMonthAmounts:
    """Only a recurrence of one month or less takes a yearly profile."""

    @pytest.mark.parametrize(
        "date_range,expected",
        [
            (RecurringDay(date(2025, 1, 1), relativedelta(days=1)), True),
            (RecurringDay(date(2025, 1, 1), relativedelta(weeks=1)), True),
            (RecurringDay(date(2025, 1, 1), relativedelta(weeks=4)), True),
            (RecurringDay(date(2025, 1, 1), relativedelta(days=31)), True),
            (RecurringDay(date(2025, 1, 1), relativedelta(months=1)), True),
            (RecurringDay(date(2025, 1, 1), relativedelta(weeks=5)), False),
            (RecurringDay(date(2025, 1, 1), relativedelta(months=3)), False),
            (RecurringDay(date(2025, 1, 1), relativedelta(years=1)), False),
            (SingleDay(date(2025, 1, 1)), False),
            (DateRange(date(2025, 1, 1), relativedelta(months=1)), False),
        ],
        ids=[
            "daily",
            "weekly",
            "four-weeks",
            "31-days",
            "monthly",
            "five-weeks",
            "quarterly",
            "yearly",
            "one-off",
            "single-period",
        ],
    )
    def test_period(self, date_range: DateRangeInterface, expected: bool) -> None:
        """A longer period has few iterations, each of which can take an amount."""
        assert takes_month_amounts(date_range) is expected

    def test_quarterly_profile_is_refused(self) -> None:
        """A quarterly recurrence has no yearly profile."""
        with pytest.raises(ValueError, match="one month or less"):
            _electricity(period=relativedelta(months=3))

    def test_unknown_month_is_refused(self) -> None:
        """Months run from 1 to 12."""
        with pytest.raises(ValueError, match="calendar month"):
            _electricity(month_amounts={13: Amount(0.0)})

    def test_other_currency_is_refused(self) -> None:
        """A month is in the target's currency."""
        with pytest.raises(ValueError, match="USD"):
            _electricity(month_amounts={AUGUST: Amount(-80.0, "USD")})


class TestSign:
    """A budget month keeps the budget's sign; a planned operation month need not."""

    def test_budget_month_of_the_other_sign_is_refused(self) -> None:
        """A spending envelope cannot be a refund in December."""
        with pytest.raises(ValueError, match="sign"):
            _groceries({12: Amount(50.0)})

    def test_budget_month_may_be_zero(self) -> None:
        """Nothing is budgeted for groceries in August."""
        assert _groceries({AUGUST: Amount(0.0)}).is_zero_iteration(date(2025, 8, 1))

    def test_planned_month_may_be_a_refund(self) -> None:
        """The electricity profile holds a 40 EUR refund."""
        assert _electricity().amount_of(date(2025, 10, 10)) == 40.0


class TestSplit:
    """A split recurrence keeps its yearly profile where it still applies."""

    def test_both_parts_keep_the_profile(self) -> None:
        """A new price from June keeps August off on both sides."""
        terminated, continuation = _electricity().split_at(
            date(2025, 6, 10), new_amount=Amount(-85.0)
        )

        assert (terminated.month_amounts, continuation.month_amounts) == (
            {AUGUST: Amount(0.0), OCTOBER: Amount(40.0)},
            {AUGUST: Amount(0.0), OCTOBER: Amount(40.0)},
        )

    def test_quarterly_continuation_drops_the_profile(self) -> None:
        """A continuation billed every three months takes no profile."""
        _, continuation = _electricity().split_at(
            date(2025, 6, 10), new_period=relativedelta(months=3)
        )

        assert continuation.month_amounts == {}

    def test_budget_split_keeps_the_profile(self) -> None:
        """December stays dearer after the split."""
        _, continuation = _groceries({12: Amount(-450.0)}).split_at(date(2025, 6, 1))

        assert continuation.month_amounts == {12: Amount(-450.0)}


class TestEquality:
    """Two targets with different profiles differ."""

    def test_profile_counts_in_equality(self) -> None:
        """Without the profile, the electricity is another target."""
        assert _electricity() != _electricity(month_amounts={})
        assert hash(_electricity()) != hash(_electricity(month_amounts={}))
