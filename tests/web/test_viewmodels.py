"""Unit tests for the read-only view-model helpers."""

from datetime import date, datetime
from unittest.mock import MagicMock

import pandas as pd
import pytest
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import RecurringDay
from budget_forecaster.core.types import Category
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.forecast.forecast_service import (
    CategoryBudget,
    MonthlySummary,
)
from budget_forecaster.web.viewmodels import (
    Consumption,
    add_months,
    build_month_health,
    build_month_view,
    build_operation_seed,
    build_planned_form_from_operation,
    consumption,
    month_to_date,
)


class TestAddMonths:
    """Month arithmetic, including year boundaries."""

    @pytest.mark.parametrize(
        "start,delta,expected",
        [
            (date(2026, 7, 23), 0, date(2026, 7, 1)),
            (date(2026, 3, 5), -6, date(2025, 9, 1)),
        ],
    )
    def test_within_and_back(self, start: date, delta: int, expected: date) -> None:
        """A delta lands on the first of the target month."""
        assert add_months(start, delta) == expected

    @pytest.mark.parametrize(
        "start,delta,expected",
        [
            (date(2026, 1, 15), -1, date(2025, 12, 1)),
            (date(2026, 12, 10), 1, date(2027, 1, 1)),
            (date(2026, 6, 1), 12, date(2027, 6, 1)),
        ],
    )
    def test_crosses_year_boundary(
        self, start: date, delta: int, expected: date
    ) -> None:
        """A delta crossing December/January rolls the year correctly."""
        assert add_months(start, delta) == expected


class TestMonthToDate:
    """Normalizing a monthly-summary key to a first-of-month date."""

    @pytest.mark.parametrize(
        "raw",
        [
            date(2026, 7, 23),
            datetime(2026, 7, 23, 9, 30),
            pd.Timestamp("2026-07-15"),
            "2026-07-15",
        ],
    )
    def test_normalizes_to_first_of_month(self, raw: object) -> None:
        """Any supported key type collapses to the month's first day."""
        assert month_to_date(raw) == date(2026, 7, 1)

    def test_rejects_unsupported_type(self) -> None:
        """An unsupported key type raises TypeError."""
        with pytest.raises(TypeError):
            month_to_date(12345)


class TestConsumption:
    """Actual-vs-planned bar state, including the alert branches."""

    def test_none_when_nothing_planned(self) -> None:
        """No planned amount yields no bar."""
        assert consumption(-50.0, -50.0, 0.0, is_income=False) is None

    def test_expense_under_budget_is_good(self) -> None:
        """An expense below its budget is not flagged."""
        assert consumption(-50.0, -50.0, -100.0, is_income=False) == Consumption(
            ratio=0.5, over=False, bad=False, unplanned_ratio=0.0
        )

    def test_expense_over_budget_is_bad(self) -> None:
        """An expense above its budget is flagged over and bad."""
        assert consumption(-120.0, -120.0, -100.0, is_income=False) == Consumption(
            ratio=1.2, over=True, bad=True, unplanned_ratio=0.0
        )

    def test_income_under_expected_is_not_bad(self) -> None:
        """Under-realized income (salary not received yet) is normal, not bad."""
        result = consumption(50.0, 50.0, 100.0, is_income=True)
        assert result is not None and not result.bad and not result.over

    def test_sign_mismatch_is_bad(self) -> None:
        """An expense where income was planned is always bad."""
        result = consumption(-30.0, -30.0, 100.0, is_income=True)
        assert result is not None and result.bad

    def test_unplanned_spending_is_its_own_segment(self) -> None:
        """Spending linked to nothing fills its own share, not the plan's."""
        result = consumption(-18.0, 0.0, -20.0, is_income=False)
        assert result is not None
        assert (result.ratio, result.unplanned_ratio, result.bad) == (0.0, 0.9, False)
        assert (result.fill_width, result.unplanned_width) == (0.0, 0.9)

    def test_unplanned_refund_draws_nothing(self) -> None:
        """A refund outside the plan lowers spending, it is nothing to review."""
        result = consumption(-10.0, -20.0, -40.0, is_income=False)
        assert result is not None and result.unplanned_width == 0.0

    def test_unplanned_income_draws_nothing(self) -> None:
        """A bonus beside the planned salary is not spending to review."""
        result = consumption(2300.0, 2000.0, 2000.0, is_income=True)
        assert result is not None and result.unplanned_width == 0.0

    def test_segments_shrink_together_past_the_full_bar(self) -> None:
        """A paid plan plus extra spending keeps both segments visible."""
        result = consumption(-150.0, -100.0, -100.0, is_income=False)
        assert result is not None and not result.bad
        assert (result.fill_width, result.unplanned_width) == (
            pytest.approx(2 / 3),
            pytest.approx(1 / 3),
        )


def _app_with_entertainment(month: date) -> MagicMock:
    """An app whose month has a 21 EUR plan, nothing paid on it, 18 EUR extra."""
    app = MagicMock()
    app.get_monthly_summary.return_value = [
        MonthlySummary(
            month=pd.Timestamp(month),
            categories={
                "entertainment": CategoryBudget(
                    planned=-21.0,
                    actual=-18.0,
                    linked_actual=0.0,
                    forecast=-39.0,
                    is_income=False,
                )
            },
        )
    ]
    app.get_month_window.return_value = (month, month)
    return app


class TestConsumptionOfThePlan:
    """The bar and the home gauge measure what was paid on the plan."""

    def test_month_row_ignores_unplanned_spending(self) -> None:
        """Extra spending in the category does not fill the bar."""
        view = build_month_view(
            _app_with_entertainment(date(2023, 3, 1)), date(2023, 3, 1)
        )
        (row,) = view.planned_expenses
        assert (row.actual, row.linked_actual) == (-18.0, 0.0)
        assert row.consumption == Consumption(
            ratio=0.0, over=False, bad=False, unplanned_ratio=pytest.approx(18 / 21)
        )
        assert (view.exp_actual, view.exp_linked_actual) == (-18.0, 0.0)

    def test_home_gauge_ignores_unplanned_spending(self) -> None:
        """The home ratio reads the linked part, the actual stays shown."""
        health = build_month_health(
            _app_with_entertainment(date(2023, 3, 1)), date(2023, 3, 1)
        )
        assert health is not None
        assert (health.actual, health.linked_actual, health.ratio) == (
            -18.0,
            0.0,
            0.0,
        )


def _operation(
    description: str, category: Category = Category.RENT
) -> HistoricOperation:
    return HistoricOperation(
        unique_id=1,
        description=description,
        amount=Amount(-74.2, "EUR"),
        category=category,
        operation_date=date(2026, 7, 29),
    )


class TestPlannedFormFromOperation:
    """The create form as an operation seeds it."""

    def test_seeds_a_monthly_operation_named_after_the_payee(self) -> None:
        """Amount, category and date come from the operation."""
        form = build_planned_form_from_operation(
            _operation("PRLV SEPA EDF FACTURE 07/2026")
        )
        assert (form.description, form.keywords) == ("EDF", "EDF")
        assert form.amount == "-74.2"
        assert form.category == Category.RENT
        assert form.start_date == "2026-07-29"
        assert form.recurring
        assert (form.period_value, form.period_unit) == ("1", "months")

    def test_falls_back_to_the_label_with_no_keyword(self) -> None:
        """An all-noise label still names the operation, but matches on nothing."""
        form = build_planned_form_from_operation(_operation("PRLV SEPA 07/2026"))
        assert form.description == "PRLV SEPA 07/2026"
        assert form.keywords == ""


def test_duplicate_hint_compares_with_the_occurrence_paid() -> None:
    """1 000 paid on March 6 is March's rent, planned at 1 000."""
    rent = PlannedOperation(
        record_id=1,
        description="Rent",
        amount=Amount(-950.0),
        category=Category.RENT,
        date_range=RecurringDay(date(2025, 1, 5), relativedelta(months=1)),
    ).with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))
    app = MagicMock()
    app.get_link_for_operation.return_value = None
    app.get_all_planned_operations.return_value = (rent,)
    app.get_planned_operation_by_id.return_value = rent
    payment = HistoricOperation(
        unique_id=9,
        description="RENT PAYMENT",
        amount=Amount(-1000.0),
        category=Category.RENT,
        operation_date=date(2025, 3, 6),
    )

    seed = build_operation_seed(app, payment)

    assert seed.duplicate is not None and seed.duplicate.target_id == 1
