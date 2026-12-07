"""Each iteration counts at its own amount wherever the forecast reads it."""
# pylint: disable=too-few-public-methods

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    RecurringDateRange,
    RecurringDay,
)
from budget_forecaster.core.types import (
    Category,
    IterationAction,
    IterationState,
    LinkType,
)
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.forecast.forecast import Forecast
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.iteration_resolution import IterationResolution
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.account.account_forecaster import AccountForecaster
from budget_forecaster.services.application_service import get_upcoming_iterations
from budget_forecaster.services.forecast.forecast_actualizer import ForecastActualizer
from budget_forecaster.services.forecast.iteration_lifecycle import (
    derive_past_iterations,
)
from budget_forecaster.services.forecast.plan_gaps import GapCause, compute_plan_gaps

BALANCE_DATE = date(2025, 3, 10)
APRIL = date(2025, 4, 5)


def _account(operations: tuple[HistoricOperation, ...] = ()) -> Account:
    return Account(
        name="Main",
        balance=5000.0,
        currency="EUR",
        balance_date=BALANCE_DATE,
        operations=operations,
    )


def _rent(start: date = date(2025, 1, 5)) -> PlannedOperation:
    return PlannedOperation(
        record_id=1,
        description="Rent",
        amount=Amount(-950.0),
        category=Category.RENT,
        date_range=RecurringDay(start, relativedelta(months=1)),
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


def _balance_on(forecast: Forecast, target: date, account: Account) -> float:
    actualized = ForecastActualizer(account)(forecast)
    return AccountForecaster(account, actualized)(target).balance


class TestBalance:
    """The projected balance uses each iteration's amount."""

    def test_one_dearer_month(self) -> None:
        """April at 1 000 instead of 950 costs 50 more by the end of May."""
        usual = Forecast(operations=(_rent(APRIL),), budgets=())
        dearer = Forecast(
            operations=(_rent(APRIL).with_iteration_amount(APRIL, Amount(-1000.0)),),
            budgets=(),
        )

        assert (
            _balance_on(usual, date(2025, 5, 31), _account()),
            _balance_on(dearer, date(2025, 5, 31), _account()),
        ) == (5000.0 - 2 * 950.0, 5000.0 - 950.0 - 1000.0)

    def test_zero_month_costs_nothing(self) -> None:
        """Without the April rent, only May is paid by the end of May."""
        forecast = Forecast(
            operations=(_rent(APRIL).with_iteration_amount(APRIL, Amount(0.0)),),
            budgets=(),
        )

        assert _balance_on(forecast, date(2025, 5, 31), _account()) == 5000.0 - 950.0

    def test_running_budget_period_starts_from_its_own_amount(self) -> None:
        """A 400 EUR March with 100 spent leaves 300 to spend by March 31."""
        account = _account(
            (
                HistoricOperation(
                    unique_id=7,
                    description="SUPERMARKET",
                    amount=Amount(-100.0),
                    category=Category.GROCERIES,
                    operation_date=date(2025, 3, 4),
                ),
            )
        )
        forecast = Forecast(
            operations=(),
            budgets=(
                _groceries().with_iteration_amount(date(2025, 3, 1), Amount(-400.0)),
            ),
        )
        link = OperationLink(
            operation_unique_id=7,
            target_type=LinkType.BUDGET,
            target_id=2,
            iteration_date=date(2025, 3, 1),
        )
        actualized = ForecastActualizer(account, (link,))(forecast)

        balance = AccountForecaster(account, actualized)(date(2025, 3, 31)).balance

        assert round(balance, 2) == 5000.0 - 300.0


class TestLateIterations:
    """A missed iteration keeps its own amount, and a zero one is never missed."""

    def test_late_iteration_counts_its_own_amount(self) -> None:
        """The missed March rent was planned at 1 000."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))

        (late,) = derive_past_iterations(
            rent, BALANCE_DATE, {date(2025, 1, 5), date(2025, 2, 5)}, {}
        )

        assert (late.iteration_date, late.amount, late.state) == (
            date(2025, 3, 5),
            -1000.0,
            IterationState.LATE,
        )

    def test_late_iteration_is_forecast_at_its_own_amount(self) -> None:
        """The day after the balance date carries the 1 000 of the missed March."""
        rent = _rent(date(2025, 3, 5)).with_iteration_amount(
            date(2025, 3, 5), Amount(-1000.0)
        )

        actualized = ForecastActualizer(_account())(
            Forecast(operations=(rent,), budgets=())
        )

        assert sorted(
            (op.date_range.start_date, op.amount) for op in actualized.operations
        ) == [(date(2025, 3, 11), -1000.0), (date(2025, 4, 5), -950.0)]

    def test_zero_iteration_is_never_late(self) -> None:
        """Nothing was expected in March, so nothing is missing."""
        rent = _rent().with_iteration_amount(date(2025, 3, 5), Amount(0.0))

        assert not derive_past_iterations(
            rent, BALANCE_DATE, {date(2025, 1, 5), date(2025, 2, 5)}, {}
        )


class TestUpcoming:
    """The upcoming list shows each iteration at its amount."""

    def test_own_amount_and_zero_iteration(self) -> None:
        """Next month is dearer; the month after is left out."""
        today = date.today()
        start = today + timedelta(days=3)
        rent = (
            _rent(start)
            .with_iteration_amount(start, Amount(-1000.0))
            .with_iteration_amount(start + relativedelta(months=1), Amount(0.0))
        )

        upcoming = get_upcoming_iterations((rent,), today, horizon_days=70)

        assert [(it.iteration_date, it.amount) for it in upcoming] == [
            (start, -1000.0),
            (start + relativedelta(months=2), -950.0),
        ]


class TestPlanGaps:
    """The gaps card compares payments with each occurrence's own amount."""

    def test_paid_at_the_own_amount_is_on_plan(self) -> None:
        """March paid 1 000 as planned for March: no gap, no unpaid zero month."""
        rent = (
            _rent()
            .with_iteration_amount(date(2025, 3, 5), Amount(-1000.0))
            .with_iteration_amount(date(2025, 4, 5), Amount(0.0))
        )
        paid = HistoricOperation(
            unique_id=1,
            description="RENT",
            amount=Amount(-1000.0),
            category=Category.RENT,
            operation_date=date(2025, 3, 5),
        )
        link = OperationLink(
            operation_unique_id=1,
            target_type=LinkType.PLANNED_OPERATION,
            target_id=1,
            iteration_date=date(2025, 3, 5),
        )

        gaps = compute_plan_gaps(
            (paid,),
            Forecast(operations=(rent,), budgets=()),
            (link,),
            (date(2025, 3, 1), date(2025, 4, 1)),
        )

        assert [item for item in gaps.items if item.cause is GapCause.NOT_PAID] == []
        assert all(item.gaps == (0.0, 0.0) for item in gaps.items)


class TestMonthEndAnchor:
    """Advancing a recurrence anchored on the 31st keeps each iteration's amount."""

    @staticmethod
    def _salary() -> PlannedOperation:
        return PlannedOperation(
            record_id=3,
            description="Salary",
            amount=Amount(1000.0),
            category=Category.SALARY,
            date_range=RecurringDay(date(2025, 1, 31), relativedelta(months=1)),
        )

    def _balance_on_june_5(self, salary: PlannedOperation) -> float:
        account = Account(
            name="Main",
            balance=0.0,
            currency="EUR",
            balance_date=date(2025, 4, 10),
            operations=(),
        )
        links = tuple(
            OperationLink(
                operation_unique_id=day.month,
                target_type=LinkType.PLANNED_OPERATION,
                target_id=3,
                iteration_date=day,
            )
            for day in (date(2025, 1, 31), date(2025, 2, 28), date(2025, 3, 31))
        )
        actualized = ForecastActualizer(account, links)(
            Forecast(operations=(salary,), budgets=())
        )
        return AccountForecaster(account, actualized)(date(2025, 6, 5)).balance

    def test_own_amount_after_the_anchor_drifts(self) -> None:
        """April and May are paid by June 5, May at its own 2 000."""
        salary = self._salary().with_iteration_amount(date(2025, 5, 31), Amount(2000.0))

        assert self._balance_on_june_5(salary) == 1000.0 + 2000.0

    def test_zero_iteration_after_the_anchor_drifts(self) -> None:
        """With May off, only April is paid by June 5."""
        salary = self._salary().with_iteration_amount(date(2025, 5, 31), Amount(0.0))

        assert self._balance_on_june_5(salary) == 1000.0


class TestPostponedZeroIteration:
    """A postponement left on an iteration later set to zero brings nothing back."""

    def test_not_listed(self) -> None:
        """The postponed iteration was set to zero: nothing is expected on its new date."""
        today = date.today()
        missed = today - timedelta(days=10)
        rent = _rent(missed).with_iteration_amount(missed, Amount(0.0))
        postponement = IterationResolution(
            planned_operation_id=1,
            iteration_date=missed,
            action=IterationAction.POSTPONE,
            postponed_to=today + timedelta(days=3),
        )

        upcoming = get_upcoming_iterations(
            (rent,), today, horizon_days=10, resolutions=(postponement,)
        )

        assert not upcoming


class TestLatestPayment:
    """The gaps card keeps the date of the latest paid occurrence."""

    def test_latest_paid_on(self) -> None:
        """March, paid 1 010 against 950, is the latest paid occurrence."""
        paid = HistoricOperation(
            unique_id=1,
            description="RENT",
            amount=Amount(-1010.0),
            category=Category.RENT,
            operation_date=date(2025, 3, 5),
        )
        link = OperationLink(
            operation_unique_id=1,
            target_type=LinkType.PLANNED_OPERATION,
            target_id=1,
            iteration_date=date(2025, 3, 5),
        )

        gaps = compute_plan_gaps(
            (paid,),
            Forecast(operations=(_rent(),), budgets=()),
            (link,),
            (date(2025, 3, 1),),
        )

        (item,) = (i for i in gaps.items if i.cause is GapCause.OTHER_AMOUNT)
        assert (item.latest_paid, item.latest_paid_on) == (-1010.0, date(2025, 3, 5))
