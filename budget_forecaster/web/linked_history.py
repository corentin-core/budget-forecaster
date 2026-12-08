"""The operations counted by a budget or a planned operation, period by period.

A planned operation shows one row per occurrence, a budget one row per period,
most recent first, over a window of months ending at the balance date. The next
occurrences or periods after the balance date come apart, soonest first.
"""

from collections import defaultdict
from datetime import date
from enum import StrEnum
from itertools import islice
from typing import NamedTuple

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.date_range import DateRangeInterface
from budget_forecaster.core.types import IterationDate
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.iteration_resolution import (
    IterationAction,
    IterationResolution,
)
from budget_forecaster.domain.operation.link_attribution import budget_period_start
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.web.formatting import format_date, format_month
from budget_forecaster.web.linking import (
    OperationCandidate,
    build_operation_candidates,
    suggest_operation,
)

HISTORY_STEP_MONTHS = 6
# Ten years, so a hand-typed URL cannot ask for an endless walk.
MAX_HISTORY_MONTHS = 120
UPCOMING_COUNT = 12


class OccurrenceState(StrEnum):
    """Where an occurrence or a period stands."""

    LINKED = "linked"
    NOT_LINKED = "not_linked"
    UPCOMING = "upcoming"
    IN_PROGRESS = "in_progress"
    POSTPONED = "postponed"
    SKIPPED = "skipped"
    NOTHING = "nothing"  # set to zero, and nothing paid it


class LinkedOperation(NamedTuple):
    """An operation that counts for an occurrence or a period."""

    operation_id: int
    operation_date: date
    description: str
    amount: float


class Occurrence(NamedTuple):
    """One occurrence of a planned operation, or one period of a budget."""

    start: date
    label: str
    state: OccurrenceState
    operations: tuple[LinkedOperation, ...]
    total: float
    planned: float
    usual: float  # the amount without its own, which planned replaces when they differ
    consumed: float  # what went the budget's way, never negative
    postponed_to: date | None
    days_late: int | None  # set while the Accueil card still lists it
    end: date | None  # the last day of a budget period, None otherwise
    suggestion: OperationCandidate | None  # the likely payment of a late occurrence


class LinkedHistory(NamedTuple):
    """The occurrences shown, the window they cover, and the one showing older ones."""

    occurrences: tuple[Occurrence, ...]
    months: int
    more_months: int | None


def _window_start(balance_date: date, months: int) -> date:
    return balance_date.replace(day=1) - relativedelta(months=months - 1)


def _period_label(period: DateRangeInterface) -> str:
    """A calendar month by its name, any other period by its first and last day."""
    start, last = period.start_date, period.last_date
    if start.day == 1 and last == start + relativedelta(months=1, days=-1):
        return format_month(start)
    return f"{format_date(start)} → {format_date(last)}"


def _linked_by_iteration(
    app: ApplicationService, target: PlannedOperation | Budget
) -> dict[IterationDate, list[LinkedOperation]]:
    operations: dict[int, HistoricOperation] = {
        op.unique_id: op for op in app.operations
    }
    linked: defaultdict[IterationDate, list[LinkedOperation]] = defaultdict(list)
    for link in app.get_links_for_target(target):
        if (operation := operations.get(link.operation_unique_id)) is None:
            continue
        key = (
            budget_period_start(target, link.iteration_date)
            if isinstance(target, Budget)
            else link.iteration_date
        )
        linked[key].append(
            LinkedOperation(
                operation_id=operation.unique_id,
                operation_date=operation.operation_date,
                description=operation.description,
                amount=float(operation.amount),
            )
        )
    for operations_of_date in linked.values():
        operations_of_date.sort(key=lambda op: op.operation_date)
    return linked


def _occurrence(  # pylint: disable=too-many-arguments
    start: date,
    label: str,
    state: OccurrenceState,
    operations: list[LinkedOperation],
    target: PlannedOperation | Budget,
    *,
    postponed_to: date | None = None,
    days_late: int | None = None,
    end: date | None = None,
    suggestion: OperationCandidate | None = None,
) -> Occurrence:
    return Occurrence(
        start=start,
        label=label,
        state=state,
        operations=tuple(operations),
        total=(total := sum(op.amount for op in operations)),
        planned=(planned := target.amount_of(start)),
        usual=target.usual_amount_of(start),
        consumed=max(0.0, total if planned > 0 else -total),
        postponed_to=postponed_to,
        days_late=days_late,
        end=end,
        suggestion=suggestion,
    )


def _past_state(
    operations: list[LinkedOperation],
    decision: IterationResolution | None,
    is_zero: bool,
) -> OccurrenceState:
    if operations:
        return OccurrenceState.LINKED
    if is_zero:
        return OccurrenceState.NOTHING
    if decision is None:
        return OccurrenceState.NOT_LINKED
    if decision.action is IterationAction.POSTPONE:
        return OccurrenceState.POSTPONED
    return OccurrenceState.SKIPPED


def _planned_occurrences(
    app: ApplicationService, planned: PlannedOperation, since: date
) -> list[Occurrence]:
    if planned.id is None:
        return []
    balance_date = app.balance_date
    linked = _linked_by_iteration(app, planned)
    decisions = {
        decision.iteration_date: decision
        for decision in app.get_iteration_resolutions(planned.id)
    }
    overdue = {
        late.iteration_date: late.days_overdue
        for late in app.get_overdue_iterations()
        if late.planned_operation_id == planned.id
    }
    rows: list[Occurrence] = []
    for occurrence in planned.date_range.iterate_over_date_ranges(from_date=since):
        if (day := occurrence.start_date) < since:
            continue
        operations = linked.pop(day, [])
        # The next unpaid occurrence opens the upcoming ones, listed apart.
        if day > balance_date and not operations:
            break
        decision = decisions.get(day)
        rows.append(
            _occurrence(
                day,
                format_date(day),
                _past_state(operations, decision, planned.is_zero_iteration(day)),
                operations,
                planned,
                postponed_to=decision.postponed_to if decision else None,
                days_late=overdue.get(day),
                suggestion=(
                    suggest_operation(
                        build_operation_candidates(app, planned, day), day
                    )
                    if day in overdue
                    else None
                ),
            )
        )
    # An occurrence the planned operation no longer has keeps its operations.
    rows.extend(
        _occurrence(
            day,
            format_date(day),
            OccurrenceState.LINKED,
            operations,
            planned,
        )
        for day, operations in linked.items()
        if day >= since
    )
    return rows


def _budget_periods(
    app: ApplicationService, budget: Budget, since: date
) -> list[Occurrence]:
    balance_date = app.balance_date
    linked = _linked_by_iteration(app, budget)
    rows: list[Occurrence] = []
    for period in budget.date_range.iterate_over_date_ranges(from_date=since):
        if period.start_date > balance_date:
            break
        if period.last_date < since:
            continue
        operations = linked.pop(period.start_date, [])
        if period.last_date >= balance_date:
            state = OccurrenceState.IN_PROGRESS
        elif operations:
            state = OccurrenceState.LINKED
        else:
            state = OccurrenceState.NOT_LINKED
        rows.append(
            _occurrence(
                period.start_date,
                _period_label(period),
                state,
                operations,
                budget,
                end=period.last_date,
            )
        )
    # A link left outside every period by a date change keeps its operations.
    rows.extend(
        _occurrence(
            day,
            format_date(day),
            OccurrenceState.LINKED,
            operations,
            budget,
        )
        for day, operations in linked.items()
        if day >= since
    )
    return rows


def build_linked_history(
    app: ApplicationService, target: PlannedOperation | Budget, months: int
) -> LinkedHistory:
    """Return the occurrences or periods of the last months, most recent first.

    Args:
        app: The application service.
        target: A stored planned operation or budget.
        months: How many months back the window covers, from the balance date or
            from the end of a target that ended before it. Capped at
            MAX_HISTORY_MONTHS.

    Returns:
        The occurrences, and the window that shows older ones, if any are left.
    """
    months = min(max(months, 1), MAX_HISTORY_MONTHS)
    since = _window_start(min(app.balance_date, target.date_range.last_date), months)
    if isinstance(target, Budget):
        rows = _budget_periods(app, target, since)
    else:
        rows = _planned_occurrences(app, target, since)
    first = next(iter(target.date_range.iterate_over_date_ranges()))
    has_older = first.last_date < since and months < MAX_HISTORY_MONTHS
    return LinkedHistory(
        occurrences=tuple(sorted(rows, key=lambda row: row.start, reverse=True)),
        months=months,
        more_months=months + HISTORY_STEP_MONTHS if has_older else None,
    )


def build_upcoming_occurrences(
    app: ApplicationService, target: PlannedOperation | Budget
) -> tuple[Occurrence, ...]:
    """Return the next occurrences or periods after the balance date, soonest first.

    An occurrence already paid ahead stays in the history, with its operations.

    Args:
        app: The application service.
        target: A stored planned operation or budget.

    Returns:
        At most UPCOMING_COUNT occurrences or periods, fewer if the target ends.
    """
    balance_date = app.balance_date
    linked = _linked_by_iteration(app, target)
    is_budget = isinstance(target, Budget)
    upcoming = (
        _occurrence(
            period.start_date,
            _period_label(period) if is_budget else format_date(period.start_date),
            OccurrenceState.UPCOMING,
            [],
            target,
            end=period.last_date if is_budget else None,
        )
        for period in target.date_range.iterate_over_date_ranges(from_date=balance_date)
        if period.start_date > balance_date and period.start_date not in linked
    )
    return tuple(islice(upcoming, UPCOMING_COUNT))


def find_occurrence(
    app: ApplicationService, target: PlannedOperation | Budget, start: date
) -> Occurrence | None:
    """Return the occurrence or period starting on start, upcoming or past."""
    rows = build_upcoming_occurrences(app, target) + (
        build_linked_history(app, target, MAX_HISTORY_MONTHS).occurrences
    )
    return next((row for row in rows if row.start == start), None)
