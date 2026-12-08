"""Module to actualize a forecast with actual data."""
import logging
from datetime import date, timedelta
from typing import Final, Iterable, TypeVar

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import SingleDay
from budget_forecaster.core.types import (
    BudgetId,
    IterationDate,
    LinkType,
    OperationId,
    PlannedOperationId,
)
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.forecast.forecast import Forecast
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.iteration_resolution import IterationResolution
from budget_forecaster.domain.operation.link_attribution import budget_period_start
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.forecast.iteration_lifecycle import (
    LATE_HORIZON,
    PastIteration,
    derive_past_iterations,
    index_resolutions,
)

logger = logging.getLogger(__name__)

_Target = TypeVar("_Target", PlannedOperation, Budget)


def _resumed_at(target: _Target, start: date) -> _Target:
    """The recurrence restarted on its iteration starting on start.

    The new range counts its months from start, so a day-31 anchor drifts to the
    30th and earlier: each iteration amount moves to the date its iteration now
    has, pairing the iterations of both ranges in order.
    """
    resumed = target.date_range.replace(start_date=start)
    if not target.iteration_amounts:
        return target.replace(date_range=resumed)
    last = max(target.iteration_amounts)
    old_starts = (
        dr.start_date
        for dr in target.date_range.iterate_over_date_ranges(start)
        if dr.start_date >= start
    )
    new_starts = (dr.start_date for dr in resumed.iterate_over_date_ranges())
    amounts = {}
    for old, new in zip(old_starts, new_starts):
        if old > last:
            break
        if (amount := target.iteration_amounts.get(old)) is not None:
            amounts[new] = amount
    return target.replace(date_range=resumed, iteration_amounts=amounts)


class ForecastActualizer:  # pylint: disable=too-few-public-methods
    """Actualize a forecast with actual data."""

    def __init__(
        self,
        account: Account,
        operation_links: tuple[OperationLink, ...] = (),
        iteration_resolutions: tuple[IterationResolution, ...] = (),
    ) -> None:
        self._account: Final = account
        self._operation_links: Final = operation_links
        self._resolutions: Final = index_resolutions(iteration_resolutions)
        # Internal indexes built from operation_links
        self._linked_iterations: dict[PlannedOperationId, set[IterationDate]] = {}
        self._linked_op_ids: dict[tuple[BudgetId, IterationDate], set[OperationId]] = {}
        # Map operation_id -> operation date for date lookups
        self._operation_dates: dict[OperationId, date] = {
            op.unique_id: op.operation_date for op in account.operations
        }
        # Map (planned_op_id, iteration_date) -> set of linked operation IDs
        self._planned_op_linked_ops: dict[
            tuple[PlannedOperationId, IterationDate], set[OperationId]
        ] = {}
        self._build_indexes()

    def _build_indexes(self) -> None:
        """Build internal indexes from operation links for efficient lookups."""
        for link in self._operation_links:
            match link.target_type:
                case LinkType.PLANNED_OPERATION:
                    self._linked_iterations.setdefault(link.target_id, set()).add(
                        link.iteration_date
                    )
                    # Also track which operations are linked to each iteration
                    key = (link.target_id, link.iteration_date)
                    self._planned_op_linked_ops.setdefault(key, set()).add(
                        link.operation_unique_id
                    )
                case LinkType.BUDGET:
                    key = (link.target_id, link.iteration_date)
                    self._linked_op_ids.setdefault(key, set()).add(
                        link.operation_unique_id
                    )
        logger.debug(
            "Built indexes from %d links: %d planned op entries, %d budget entries",
            len(self._operation_links),
            len(self._linked_iterations),
            len(self._linked_op_ids),
        )

    def __call__(self, forecast: Forecast) -> Forecast:
        actualized_planned_operations = self._actualize_planned_operations(
            forecast.operations
        )
        actualized_budgets = self._actualize_budgets(forecast.budgets)
        return Forecast(actualized_planned_operations, actualized_budgets)

    def _get_linked_iterations(self, planned_operation: PlannedOperation) -> set[date]:
        """Get iteration dates linked to a planned operation."""
        if planned_operation.id is None:
            return set()
        return self._linked_iterations.get(planned_operation.id, set())

    def _get_linked_operation_ids(
        self, budget: Budget, iteration_date: IterationDate
    ) -> set[OperationId]:
        """Get operation IDs linked to a budget for a specific iteration."""
        if budget.id is None:
            return set()
        return {
            op_id
            for (budget_id, linked_date), op_ids in self._linked_op_ids.items()
            if budget_id == budget.id
            and budget_period_start(budget, linked_date) == iteration_date
            for op_id in op_ids
        }

    def _get_past_iterations(
        self,
        planned_operation: PlannedOperation,
        linked_iterations: set[date],
    ) -> tuple[PastIteration, ...]:
        """Derive the unmatched iterations due by the balance date.

        Heuristic matching happens through automatic link creation during import,
        so an iteration without a link is one nothing was found for.

        Iterations older than the late horizon are left out: they are not counted
        either way, and walking an operation's whole history on every recompute
        would cost more the longer it has existed. Decided ones are always
        included, however old.
        """
        if planned_operation.id is None:
            return ()
        balance_date = self._account.balance_date
        return derive_past_iterations(
            planned_operation,
            balance_date,
            linked_iterations,
            self._resolutions.get(planned_operation.id, {}),
            since=balance_date - LATE_HORIZON,
        )

    def _handle_past_iterations(
        self,
        planned_operation: PlannedOperation,
        past_iterations: tuple[PastIteration, ...],
    ) -> tuple[PlannedOperation, ...]:
        """Place the unmatched past iterations on the date they are counted on.

        Returns one SingleDay operation per still-counted iteration — the day after
        the balance date when it is late, the user's date when it was postponed —
        plus the periodic operation advanced past the balance date. Skipped and
        expired iterations yield nothing.
        """
        if not past_iterations:
            return ()

        result: list[PlannedOperation] = [
            planned_operation.replace(
                date_range=SingleDay(past.effective_date),
                amount=Amount(past.amount, planned_operation.currency),
                iteration_amounts={},
                month_amounts={},
            )
            for past in past_iterations
            if past.effective_date is not None
        ]

        # Resume the recurrence right after the balance date, so an iteration due
        # the very next day is still forecast on its own date.
        if (
            next_dr := planned_operation.date_range.next_date_range(
                self._advance_floor(planned_operation)
            )
        ) is not None:
            result.append(_resumed_at(planned_operation, next_dr.start_date))

        logger.debug(
            "Planned op %s: %d unmatched past iteration(s), %d still counted",
            planned_operation.id,
            len(past_iterations),
            sum(1 for past in past_iterations if past.effective_date is not None),
        )

        return tuple(result)

    def _advance_floor(self, planned_operation: PlannedOperation) -> date:
        """The date the recurrence resumes after.

        The balance date, pushed past any later iteration a linked operation has
        already settled: an operation posted before its planned date settles that
        iteration even though the date is still ahead.
        """
        floor = self._account.balance_date
        if planned_operation.id is None:
            return floor
        for iteration_date in self._get_linked_iterations(planned_operation):
            if iteration_date > floor and self._is_iteration_actualized(
                planned_operation.id, iteration_date
            ):
                floor = iteration_date
        return floor

    def _is_iteration_actualized(
        self, planned_op_id: PlannedOperationId, iteration_date: IterationDate
    ) -> bool:
        """Check if an iteration is actualized (has been executed).

        An iteration is considered actualized if:
        1. The iteration date <= balance_date (normal case), OR
        2. A linked operation exists with date <= balance_date
           (operation happened early, before the planned iteration date)
        """
        balance_date = self._account.balance_date

        # Case 1: Iteration date has passed
        if iteration_date <= balance_date:
            return True

        # Case 2: Linked operation has already occurred (even if iteration is future)
        key = (planned_op_id, iteration_date)
        linked_op_ids = self._planned_op_linked_ops.get(key, set())
        for op_id in linked_op_ids:
            op_date = self._operation_dates.get(op_id)
            if op_date is not None and op_date <= balance_date:
                return True

        return False

    def _actualize_planned_operation_with_links(
        self, planned_operation: PlannedOperation, linked_iterations: set[date]
    ) -> PlannedOperation | None:
        """Actualize a planned operation using linked iterations as source of truth."""
        balance_date = self._account.balance_date

        if planned_operation.id is None:
            return planned_operation

        # Find actualized iterations (either past or linked to past operations)
        actualized_iterations = tuple(
            d
            for d in linked_iterations
            if self._is_iteration_actualized(planned_operation.id, d)
        )

        if not actualized_iterations:
            # No actualized iterations, keep the operation as-is if future
            if planned_operation.date_range.is_future(balance_date):
                return planned_operation
            # Current/past operation with no links: advance to next period
            if (
                next_dr := planned_operation.date_range.next_date_range(balance_date)
            ) is None:
                return None
            return _resumed_at(planned_operation, next_dr.start_date)

        last_actualized_iteration = max(actualized_iterations)

        # Advance the planned operation to start after the last actualized iteration
        next_dr = planned_operation.date_range.next_date_range(
            last_actualized_iteration
        )
        if next_dr is None:
            return None

        return _resumed_at(planned_operation, next_dr.start_date)

    def _actualize_planned_operations(
        self, planned_operations: Iterable[PlannedOperation]
    ) -> tuple[PlannedOperation, ...]:
        actualized_planned_operations: list[PlannedOperation] = []

        for planned_operation in sorted(
            planned_operations, key=lambda op: op.date_range.start_date
        ):
            linked_iterations = self._get_linked_iterations(planned_operation)
            past_iterations = self._get_past_iterations(
                planned_operation, linked_iterations
            )
            if past_iterations:
                actualized_planned_operations.extend(
                    self._handle_past_iterations(planned_operation, past_iterations)
                )
            else:
                # Every past iteration was matched: advance from the links
                updated = self._actualize_planned_operation_with_links(
                    planned_operation, linked_iterations
                )
                if updated is not None:
                    actualized_planned_operations.append(updated)

        return tuple(actualized_planned_operations)

    def _compute_consumed_budget_amount(
        self, operation_amount: float, budget_amount: float
    ) -> float:
        return (
            min(operation_amount, budget_amount)
            if budget_amount > 0.0
            else max(operation_amount, budget_amount)
        )

    def _actualize_budget_with_links(
        self, budget: Budget, linked_op_ids: set[OperationId]
    ) -> Budget | None:
        """Actualize a budget using linked operations as source of truth."""
        logger.debug(
            "Actualizing budget %s (%s) with %d linked operations",
            budget.id,
            budget.category,
            len(linked_op_ids),
        )
        if (updated_amount := budget.amount) == 0.0:
            # Nothing to spend: no operation can be consumed against it, a refund
            # included, whose sign the guard below cannot tell from zero.
            return None
        operations_by_id = {op.unique_id: op for op in self._account.operations}

        for op_id in linked_op_ids:
            if op_id not in operations_by_id:
                continue
            operation = operations_by_id[op_id]

            # Skip if sign mismatch (positive budget expects positive operations)
            if operation.amount * updated_amount < 0.0:
                continue

            consumed_amount = self._compute_consumed_budget_amount(
                operation.amount, updated_amount
            )
            updated_amount -= consumed_amount

            if updated_amount == 0.0:
                logger.debug("Budget %s fully consumed", budget.id)
                return None

        consumed_total = budget.amount - updated_amount
        logger.debug(
            "Budget %s: consumed %.2f, remaining %.2f",
            budget.id,
            consumed_total,
            updated_amount,
        )
        new_budget_start = self._account.balance_date + timedelta(days=1)
        if new_budget_start > budget.date_range.last_date:
            return None

        return budget.replace(
            date_range=budget.date_range.replace(
                start_date=new_budget_start,
                duration=budget.date_range.last_date
                - new_budget_start
                + relativedelta(days=1),
            ),
            amount=Amount(updated_amount, budget.currency),
        )

    def _actualize_budgets(self, budgets: Iterable[Budget]) -> tuple[Budget, ...]:
        updated_budgets: list[Budget] = []

        for budget in sorted(
            budgets, key=lambda b: (b.date_range.start_date, b.date_range.last_date)
        ):
            balance_date = self._account.balance_date
            if budget.date_range.is_expired(balance_date):
                # the budget is obsolete, discard it
                continue

            if (
                current_dr := budget.date_range.current_date_range(balance_date)
            ) is not None:
                # create a budget for the current period and update it
                current_budget = budget.replace(
                    date_range=current_dr,
                    amount=Amount(
                        budget.amount_of(current_dr.start_date), budget.currency
                    ),
                    iteration_amounts={},
                    month_amounts={},
                )
                iteration_date = current_dr.start_date

                linked_op_ids = self._get_linked_operation_ids(
                    current_budget, iteration_date
                )
                new_budget = self._actualize_budget_with_links(
                    current_budget, linked_op_ids
                )

                if new_budget is not None:
                    updated_budgets.append(new_budget)

                # update renewable budget to start after the current period
                if (
                    next_dr := budget.date_range.next_date_range(balance_date)
                ) is not None:
                    # update renewable budget for the next period
                    updated_budgets.append(_resumed_at(budget, next_dr.start_date))
                continue

            if budget.date_range.is_future(balance_date):
                updated_budgets.append(budget)

        return tuple(updated_budgets)
