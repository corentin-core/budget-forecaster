"""The amount tolerance applies to the amount of the iteration's month."""

from datetime import date

import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import RecurringDay
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation


def _canteen() -> PlannedOperation:
    """60 a month, 40 in December, nothing in August; 5 % amount tolerance."""
    return PlannedOperation(
        record_id=1,
        description="Canteen",
        amount=Amount(-60.0),
        category=Category.CHILDCARE,
        date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
        month_amounts={8: Amount(0.0), 12: Amount(-40.0)},
    ).set_matcher_params(approximation_amount_ratio=0.05)


def _paid(on: date, amount: float) -> HistoricOperation:
    return HistoricOperation(
        unique_id=1,
        description="CANTEEN",
        amount=Amount(amount),
        category=Category.CHILDCARE,
        operation_date=on,
    )


@pytest.mark.parametrize(
    "paid,expected",
    [
        (_paid(date(2025, 12, 5), -41.0), True),
        (_paid(date(2025, 12, 5), -60.0), False),
        (_paid(date(2025, 11, 5), -60.0), True),
        (_paid(date(2025, 8, 5), -60.0), False),
    ],
    ids=["december-at-40", "december-at-60", "november-at-60", "august-off"],
)
def test_match_amount(paid: HistoricOperation, expected: bool) -> None:
    """December expects 40, the other months 60, and August nothing."""
    assert _canteen().matcher.match_amount(paid) is expected
