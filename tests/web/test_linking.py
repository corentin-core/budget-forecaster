"""Tests for the operation suggested as the payment of a late occurrence."""

from datetime import date

from budget_forecaster.services.operation.link_candidates import AmountMatch
from budget_forecaster.web.linking import (
    ExistingLink,
    OperationCandidate,
    suggest_operation,
)

_ITERATION = date(2026, 11, 12)


def _candidate(
    operation_id: int,
    score: float,
    amount_match: AmountMatch = AmountMatch.EXACT,
    existing: ExistingLink | None = None,
    best_iteration: date = _ITERATION,
) -> OperationCandidate:
    return OperationCandidate(
        operation_id=operation_id,
        operation_date=date(2026, 11, 12),
        description=f"OPERATION {operation_id}",
        note=None,
        amount=-25.0,
        score=score,
        amount_match=amount_match,
        reason="",
        existing=existing,
        best_iteration=best_iteration,
    )


def _linked(*, same_target: bool) -> ExistingLink:
    return ExistingLink(
        target_name="Home insurance",
        iteration_date=date(2026, 10, 12),
        is_budget=False,
        is_same_target=same_target,
        is_upcoming=False,
        counted=True,
    )


class TestSuggestOperation:
    """Only a candidate that stands out is suggested."""

    def test_a_clear_leader_is_suggested(self) -> None:
        """Amount and date within tolerance, well ahead of the next one."""
        best = _candidate(1, 70.0)
        assert suggest_operation((best, _candidate(2, 60.0)), _ITERATION) == best

    def test_nothing_to_suggest_without_candidates(self) -> None:
        """An empty list suggests nothing."""
        assert suggest_operation((), _ITERATION) is None

    def test_a_wrong_amount_is_never_suggested(self) -> None:
        """A high score without the amount is a guess."""
        assert (
            suggest_operation((_candidate(1, 80.0, AmountMatch.OFF),), _ITERATION)
            is None
        )

    def test_a_close_amount_counts(self) -> None:
        """Within 5 % of the amount is a match."""
        best = _candidate(1, 75.0, AmountMatch.CLOSE)
        assert suggest_operation((best,), _ITERATION) == best

    def test_the_right_amount_on_the_wrong_day_is_not_enough(self) -> None:
        """An operation of the same amount ten days off scores 65."""
        assert suggest_operation((_candidate(1, 65.0),), _ITERATION) is None

    def test_a_close_second_withholds_the_suggestion(self) -> None:
        """Two candidates within 10 points are a choice for the user."""
        assert (
            suggest_operation((_candidate(1, 75.0), _candidate(2, 66.0)), _ITERATION)
            is None
        )

    def test_the_payment_of_another_occurrence_is_set_aside(self) -> None:
        """It neither wins nor competes: it already paid its own occurrence."""
        earlier_payment = _candidate(1, 76.0, existing=_linked(same_target=True))
        best = _candidate(2, 72.0)

        assert suggest_operation((earlier_payment, best), _ITERATION) == best

    def test_an_operation_that_fits_another_occurrence_is_set_aside(self) -> None:
        """Next month's payment made early is not this month's."""
        next_month = _candidate(1, 85.0, best_iteration=date(2026, 12, 12))
        best = _candidate(2, 72.0)

        assert suggest_operation((next_month,), _ITERATION) is None
        assert suggest_operation((next_month, best), _ITERATION) == best

    def test_an_operation_another_target_counts_stays_eligible(self) -> None:
        """Linking it asks first, but it can be the answer."""
        best = _candidate(1, 80.0, existing=_linked(same_target=False))
        assert suggest_operation((best,), _ITERATION) == best
