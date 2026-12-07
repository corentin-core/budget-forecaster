"""Matching and link candidates compare amounts with the occurrence's own amount."""
# pylint: disable=too-few-public-methods

from datetime import date

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
)
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.operation.link_candidates import (
    AmountMatch,
    rank_operations,
    rank_targets,
)


def _rent() -> PlannedOperation:
    return PlannedOperation(
        record_id=1,
        description="Rent",
        amount=Amount(-950.0),
        category=Category.RENT,
        date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
    ).set_matcher_params(description_hints={"RENT"})


def _payment(
    day: date, amount: float, category: Category = Category.RENT
) -> HistoricOperation:
    return HistoricOperation(
        unique_id=1,
        description="RENT PAYMENT",
        amount=Amount(amount),
        category=category,
        operation_date=day,
    )


class TestPlannedOperationMatcher:
    """The amount tolerance applies to the occurrence the payment falls on."""

    def test_dearer_month_matches_its_own_amount_only(self) -> None:
        """1 000 matches March at 1 000, not April at 950."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        assert (
            rent.matcher.match(_payment(date(2025, 3, 6), -1000.0)),
            rent.matcher.match(_payment(date(2025, 4, 6), -1000.0)),
        ) == (True, False)

    def test_zero_month_matches_nothing(self) -> None:
        """No payment settles an occurrence that is not expected."""
        rent = _rent().with_iteration_amount(date(2025, 8, 5), Amount(0.0))

        assert rent.matcher.match(_payment(date(2025, 8, 5), -950.0)) is False


class TestBudgetMatcher:
    """A budget matches any amount, except in a period set to zero."""

    def test_zero_period_matches_nothing(self) -> None:
        """August is off, July still takes the groceries."""
        budget = Budget(
            record_id=2,
            description="Canteen",
            amount=Amount(-120.0),
            category=Category.GROCERIES,
            date_range=RecurringDateRange(
                DateRange(date(2025, 1, 1), relativedelta(months=1)),
                relativedelta(months=1),
            ),
        ).with_iteration_amount(date(2025, 8, 1), Amount(0.0))

        assert (
            budget.matcher.match(
                _payment(date(2025, 7, 10), -40.0, Category.GROCERIES)
            ),
            budget.matcher.match(
                _payment(date(2025, 8, 10), -40.0, Category.GROCERIES)
            ),
        ) == (True, False)


class TestLinkCandidates:
    """Manual linking ranks against the occurrence's own amount."""

    def test_operation_for_an_occurrence(self) -> None:
        """A 1 000 payment is exact for March planned at 1 000."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        ranked = rank_operations(
            rent, date(2025, 3, 5), (_payment(date(2025, 3, 6), -1000.0),)
        )

        assert [scored.amount_match for scored in ranked] == [AmountMatch.EXACT]

    def test_target_for_an_operation(self) -> None:
        """From the payment, the rent is an exact match through March."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        ranked = rank_targets(_payment(date(2025, 3, 6), -1000.0), (rent,))

        assert [scored.amount_match for scored in ranked] == [AmountMatch.EXACT]

    def test_zero_occurrence_is_not_offered(self) -> None:
        """With August off, an August payment only reaches July or September."""
        usual = _rent()
        august_off = usual.with_iteration_amount(date(2025, 8, 5), Amount(0.0))
        payment = _payment(date(2025, 8, 5), -950.0)

        with_august = rank_targets(payment, (usual,))[0].score
        without_august = rank_targets(payment, (august_off,))[0].score

        assert without_august < with_august

    def test_target_with_nothing_expected_has_no_amount_match(self) -> None:
        """A yearly fee set to zero this year matches no amount near its date."""
        yearly = PlannedOperation(
            record_id=4,
            description="Insurance",
            amount=Amount(-950.0),
            category=Category.RENT,
            date_range=RecurringDay(date(2024, 8, 5), relativedelta(years=1)),
        ).with_iteration_amount(date(2025, 8, 5), Amount(0.0))

        ranked = rank_targets(_payment(date(2025, 8, 5), -950.0), (yearly,))

        assert [scored.amount_match for scored in ranked] == [AmountMatch.OFF]
