"""A yearly profile counts wherever the forecast reads an iteration's amount."""
# pylint: disable=too-few-public-methods

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
)
from budget_forecaster.core.types import Category, IterationState, LinkType
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.forecast.forecast import Forecast
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.account.account_forecaster import AccountForecaster
from budget_forecaster.services.application_service import get_upcoming_iterations
from budget_forecaster.services.forecast.forecast_actualizer import ForecastActualizer
from budget_forecaster.services.forecast.iteration_lifecycle import (
    derive_past_iterations,
)

BALANCE = 5000.0


def _account(
    balance_date: date, operations: tuple[HistoricOperation, ...] = ()
) -> Account:
    return Account(
        name="Main",
        balance=BALANCE,
        currency="EUR",
        balance_date=balance_date,
        operations=operations,
    )


def _electricity(start: date = date(2025, 1, 10)) -> PlannedOperation:
    """A payment plan: eleven payments of 80, and the regularization in August,
    estimated as a 40 EUR refund."""
    return PlannedOperation(
        record_id=1,
        description="Electricity",
        amount=Amount(-80.0),
        category=Category.ELECTRICITY,
        date_range=RecurringDay(start, relativedelta(months=1)),
        month_amounts={8: Amount(40.0)},
    )


def _canteen(start: date = date(2025, 1, 5)) -> PlannedOperation:
    """A school year: 60 a month, 40 in December, nothing in July and August."""
    return PlannedOperation(
        record_id=2,
        description="Canteen",
        amount=Amount(-60.0),
        category=Category.CHILDCARE,
        date_range=RecurringDay(start, relativedelta(months=1)),
        month_amounts={7: Amount(0.0), 8: Amount(0.0), 12: Amount(-40.0)},
    )


def _groceries() -> Budget:
    """300 a month, 450 in December."""
    return Budget(
        record_id=3,
        description="Groceries",
        amount=Amount(-300.0),
        category=Category.GROCERIES,
        date_range=RecurringDateRange(
            DateRange(date(2025, 1, 1), relativedelta(months=1)),
            relativedelta(months=1),
        ),
        month_amounts={12: Amount(-450.0)},
    )


def _balance_on(forecast: Forecast, account: Account, target: date) -> float:
    actualized = ForecastActualizer(account)(forecast)
    return AccountForecaster(account, actualized)(target).balance


class TestBalance:
    """The projected balance follows the profile month by month."""

    def test_payment_plan_over_a_year(self) -> None:
        """Eleven payments of 80 and a 40 refund by the end of the year."""
        forecast = Forecast(operations=(_electricity(),), budgets=())

        balance = _balance_on(forecast, _account(date(2025, 1, 1)), date(2025, 12, 31))

        assert balance == BALANCE - 11 * 80.0 + 40.0

    def test_known_regularization_replaces_the_estimate(self) -> None:
        """A 150 EUR bill set on August 2025 replaces the 40 EUR refund."""
        electricity = _electricity().with_iteration_amount(
            date(2025, 8, 10), Amount(-150.0)
        )
        forecast = Forecast(operations=(electricity,), budgets=())

        balance = _balance_on(forecast, _account(date(2025, 1, 1)), date(2025, 12, 31))

        assert balance == BALANCE - 11 * 80.0 - 150.0

    def test_school_year_over_a_year(self) -> None:
        """Nine months at 60, December at 40, July and August free."""
        forecast = Forecast(operations=(_canteen(),), budgets=())

        balance = _balance_on(forecast, _account(date(2025, 1, 1)), date(2025, 12, 31))

        assert balance == BALANCE - 9 * 60.0 - 40.0

    def test_profile_survives_the_recurrence_resuming(self) -> None:
        """Paid through May, the canteen still skips July and August."""
        operations = tuple(
            HistoricOperation(
                unique_id=month,
                description="CANTEEN",
                amount=Amount(-60.0),
                category=Category.CHILDCARE,
                operation_date=date(2025, month, 5),
            )
            for month in range(1, 6)
        )
        links = tuple(
            OperationLink(
                operation_unique_id=month,
                target_type=LinkType.PLANNED_OPERATION,
                target_id=2,
                iteration_date=date(2025, month, 5),
            )
            for month in range(1, 6)
        )
        account = _account(date(2025, 5, 20), operations)
        actualized = ForecastActualizer(account, links)(
            Forecast(operations=(_canteen(),), budgets=())
        )

        balance = AccountForecaster(account, actualized)(date(2025, 9, 30)).balance

        assert balance == BALANCE - 60.0 * 2

    def test_budget_month(self) -> None:
        """December's groceries cost 450 instead of 300."""
        forecast = Forecast(operations=(), budgets=(_groceries(),))
        account = _account(date(2025, 10, 31))

        balance = _balance_on(forecast, account, date(2025, 12, 31))

        assert round(balance, 2) == BALANCE - 300.0 - 450.0


class TestUpcoming:
    """The upcoming list leaves out the zero months."""

    def test_summer_is_not_listed(self) -> None:
        """From June, the next canteen payments are June then September."""
        today = date.today()
        start = date(today.year + 1, 6, 5)

        upcoming = get_upcoming_iterations(
            (_canteen(start),),
            start - timedelta(days=1),
            horizon_days=(start - today).days + 100,
        )

        assert [(it.iteration_date, it.amount) for it in upcoming] == [
            (start, -60.0),
            (date(start.year, 9, 5), -60.0),
        ]


class TestLateIterations:
    """A zero month is never overdue, and a missed one keeps its month's amount."""

    def test_zero_month_is_not_late(self) -> None:
        """Nothing was paid in July or August, and nothing is missing."""
        late = derive_past_iterations(
            _canteen(date(2025, 6, 5)),
            date(2025, 9, 1),
            {date(2025, 6, 5)},
            {},
        )

        assert not late

    def test_missed_month_keeps_its_amount(self) -> None:
        """The missed December payment was planned at 40."""
        (late,) = derive_past_iterations(
            _canteen(date(2025, 11, 5)),
            date(2025, 12, 20),
            {date(2025, 11, 5)},
            {},
        )

        assert (late.iteration_date, late.amount, late.state) == (
            date(2025, 12, 5),
            -40.0,
            IterationState.LATE,
        )
