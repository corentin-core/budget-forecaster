"""Rank the two ends of a link against each other.

Both directions of manual linking ask the same question — how well does this
operation fit that dated occurrence — and answer it with the matching score, so
they agree wherever they overlap. From an operation the caller ranks the
targets; from an occurrence it ranks the operations that could have paid it.

The strict matcher cannot serve the second direction: an occurrence is offered
for linking precisely because matching it failed.

These functions take the data, not a repository: the caller decides which
operations and targets are worth scoring.
"""

import enum
from datetime import date, timedelta
from typing import Final, NamedTuple

from budget_forecaster.core.types import TargetId
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.operation_range import OperationRange
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.services.operation.operation_link_service import (
    compute_match_score,
)

CANDIDATE_WINDOW: Final = timedelta(days=60)
"""How far apart an operation and an occurrence may be and still be compared."""

_CLOSE_AMOUNT_RATIO: Final = 0.05


class AmountMatch(enum.StrEnum):
    """How well a candidate's amount agrees, the strongest signal of the two."""

    EXACT = enum.auto()
    CLOSE = enum.auto()
    OFF = enum.auto()


Target = Budget | PlannedOperation


def _score(operation: HistoricOperation, target: Target, iteration_date: date) -> float:
    """Score a pair the way automatic matching does, on the target's own params.

    Passing the target's matcher settings is what makes the two directions
    agree: without them the configured keywords never earn their 10 points and
    the tolerances fall back to the defaults.
    """
    return compute_match_score(
        operation,
        target,
        iteration_date,
        approximation_amount_ratio=target.matcher.approximation_amount_ratio,
        approximation_date_range=target.matcher.approximation_date_range,
        description_hints=target.matcher.description_hints,
    )


def amount_match(
    operation: HistoricOperation,
    target: OperationRange,
    ratio: float = _CLOSE_AMOUNT_RATIO,
    iteration_date: date | None = None,
) -> AmountMatch:
    """Compare the two amounts, ignoring their sign.

    Against the amount of the occurrence on iteration_date when given, else the
    target's usual amount.
    """
    theirs = abs(
        target.amount_of(iteration_date)
        if iteration_date is not None
        else float(target.amount)
    )
    if (ours := abs(float(operation.amount))) == theirs:
        return AmountMatch.EXACT
    if theirs and abs(ours - theirs) <= theirs * ratio:
        return AmountMatch.CLOSE
    return AmountMatch.OFF


def best_score(
    operation: HistoricOperation,
    target: Target,
    window: timedelta = CANDIDATE_WINDOW,
) -> float:
    """The best score any of the target's occurrences within window reaches.

    Both bounds are checked here rather than left to the iterator, which honours
    from_date for a recurrence but yields a one-off's single day regardless. A
    target with no occurrence inside the window therefore scores 0, one-off or
    yearly alike, rather than on amount and category alone.
    """
    return _best_occurrence(operation, target, window).score


def best_iteration(
    operation: HistoricOperation,
    target: Target,
    window: timedelta = CANDIDATE_WINDOW,
) -> date | None:
    """The target's occurrence within window that the operation fits best."""
    return _best_occurrence(operation, target, window).iteration_date


class _BestOccurrence(NamedTuple):
    score: float
    iteration_date: date | None
    """None when no occurrence in the window is expected."""
    nothing_expected: bool
    """The window holds occurrences, all set to zero."""


def _best_occurrence(
    operation: HistoricOperation, target: Target, window: timedelta
) -> _BestOccurrence:
    """The best score within window and the occurrence reaching it.

    An occurrence set to zero is not expected, so it is never offered.
    """
    earliest = operation.operation_date - window
    latest = operation.operation_date + window
    best_score_so_far, best_date, saw_zero = 0.0, None, False
    for iteration in target.date_range.iterate_over_date_ranges(earliest):
        if iteration.start_date > latest:
            break
        if iteration.start_date < earliest:
            continue
        if target.is_zero_iteration(iteration.start_date):
            saw_zero = True
            continue
        score = _score(operation, target, iteration.start_date)
        if best_date is None or score > best_score_so_far:
            best_score_so_far, best_date = score, iteration.start_date
    return _BestOccurrence(best_score_so_far, best_date, saw_zero and best_date is None)


class ScoredTarget(NamedTuple):
    """A persisted budget or planned operation ranked against one operation."""

    target: Target
    target_id: TargetId
    score: float
    amount_match: AmountMatch


def rank_targets(
    operation: HistoricOperation, targets: tuple[Target, ...]
) -> tuple[ScoredTarget, ...]:
    """Rank targets against one operation, best first.

    Each target is scored on its own best-fitting occurrence, since the caller
    has not chosen one yet. An unsaved target is left out: a link to it could
    not be persisted.
    """
    scored = []
    for target in targets:
        if (target_id := target.id) is None:
            continue
        best = _best_occurrence(operation, target, CANDIDATE_WINDOW)
        scored.append(
            ScoredTarget(
                target=target,
                target_id=target_id,
                score=best.score,
                amount_match=(
                    AmountMatch.OFF
                    if best.nothing_expected
                    else amount_match(
                        operation, target, iteration_date=best.iteration_date
                    )
                ),
            )
        )
    scored.sort(key=lambda s: s.score, reverse=True)
    return tuple(scored)


class ScoredOperation(NamedTuple):
    """An operation ranked against one dated occurrence."""

    operation: HistoricOperation
    score: float
    amount_match: AmountMatch


def rank_operations(
    target: PlannedOperation,
    iteration_date: date,
    operations: tuple[HistoricOperation, ...],
) -> tuple[ScoredOperation, ...]:
    """Rank the operations that could have paid one occurrence, best first.

    Only operations of the target's own sign are considered: a credit never pays
    an expense. Ties break on distance to the occurrence, then on id, so the
    order is stable.
    """
    expense = (target.amount_of(iteration_date) or target.amount) < 0
    scored = [
        ScoredOperation(
            operation=operation,
            score=_score(operation, target, iteration_date),
            amount_match=amount_match(operation, target, iteration_date=iteration_date),
        )
        for operation in operations
        if (float(operation.amount) < 0) == expense
    ]
    scored.sort(
        key=lambda s: (
            -s.score,
            abs((s.operation.operation_date - iteration_date).days),
            s.operation.unique_id,
        )
    )
    return tuple(scored)
