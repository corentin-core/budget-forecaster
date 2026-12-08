"""Link-flow view models: score-ranked candidates and the iteration window.

Both directions are here. From an operation the user picks a target then an
iteration; from an overdue iteration the user picks the operation that is it.
The ranking itself belongs to the link-candidates service; this module fetches
what it scores and dresses the result for the templates.
"""

from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import NamedTuple, Protocol, TypeVar

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.types import LinkType, OperationId
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.operation_range import OperationRange
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.i18n import _
from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.services.forecast.iteration_lifecycle import LATE_HORIZON
from budget_forecaster.services.operation.link_candidates import (
    CANDIDATE_WINDOW,
    AmountMatch,
    best_iteration,
    rank_operations,
    rank_targets,
)
from budget_forecaster.services.operation.operation_link_service import (
    compute_match_score,
)
from budget_forecaster.services.operation.operation_service import OperationFilter


class Candidate(NamedTuple):
    """A link target ranked against the operation."""

    kind: str  # "budget" | "planned"
    target_id: int
    description: str
    amount: float
    category_key: str
    score: float
    reason: str


class Iteration(NamedTuple):
    """One iteration date offered for linking, with its match score."""

    iso: str
    label: str
    score: float


def _reason(match: AmountMatch) -> str:
    """The hint shown next to a candidate, empty when the amount says nothing."""
    if match is AmountMatch.EXACT:
        return _("same amount")
    if match is AmountMatch.CLOSE:
        return _("close amount")
    return ""


def build_candidates(
    app: ApplicationService, operation: HistoricOperation, target_type: str
) -> tuple[Candidate, ...]:
    """Rank all targets of the given type against the operation, best first."""
    targets: tuple[Budget | PlannedOperation, ...]
    if target_type == "planned":
        targets = app.get_all_planned_operations()
        kind = "planned"
    else:
        targets = app.get_all_budgets()
        kind = "budget"

    return tuple(
        Candidate(
            kind=kind,
            target_id=scored.target_id,
            description=scored.target.description,
            amount=float(scored.target.amount),
            category_key=scored.target.category,
            score=scored.score,
            reason=_reason(scored.amount_match),
        )
        for scored in rank_targets(operation, targets)
    )


_MIN_SCORE = 15.0  # hide weaker candidates behind "show all"
_MIN_SHOWN = 5
_CAP = 10
_SEARCH_CAP = 50  # a two-letter query matches years of statements


class Rankable(Protocol):
    """What the shared candidate filter needs of a candidate."""

    @property
    def description(self) -> str:
        """The text a search matches on."""

    @property
    def score(self) -> float:
        """How well the candidate matches, 0-100."""


_RankableT = TypeVar("_RankableT", bound=Rankable)


def filter_candidates(  # pylint: disable=too-many-arguments
    candidates: tuple[_RankableT, ...],
    query: str,
    show_all: bool,
    *,
    min_score: float = _MIN_SCORE,
    pad_with_weak: bool = True,
    keep: Callable[[_RankableT], bool] | None = None,
    searched: Callable[[_RankableT], tuple[str, ...]] = lambda c: (c.description,),
) -> tuple[tuple[_RankableT, ...], int]:
    """Narrow the candidate list; return (shown, hidden_count).

    A search matches on the searched texts, capped. Otherwise only strong matches
    show, with the rest behind "show all".

    Args:
        candidates: The ranked candidates, best first.
        query: A search text, or empty.
        show_all: Whether the user asked for the weak matches too.
        min_score: The floor a candidate must clear to show by default.
        pad_with_weak: Fall back to the top few when too few clear the floor.
        keep: Shows a candidate whatever its score.
        searched: The texts of a candidate a search looks in.
    """
    if query:
        needle = query.casefold()
        matches = tuple(
            c
            for c in candidates
            if any(needle in text.casefold() for text in searched(c))
        )
        return matches[:_SEARCH_CAP], max(0, len(matches) - _SEARCH_CAP)
    if show_all:
        return candidates, 0
    shown = tuple(
        c for c in candidates if c.score >= min_score or (keep is not None and keep(c))
    )
    if pad_with_weak and len(shown) < _MIN_SHOWN:
        shown = candidates[:_CAP]
    return shown, len(candidates) - len(shown)


def build_iterations(
    operation: HistoricOperation, target: OperationRange, offset_months: int
) -> tuple[str, tuple[Iteration, ...], str]:
    """Return (window label, iterations in the window, best iso date).

    The window is ±2 months around the operation date shifted by offset_months.
    """
    center = operation.operation_date + relativedelta(months=offset_months)
    window_start = center - relativedelta(months=2)
    window_end = center + relativedelta(months=2)

    scored: list[tuple[date, float]] = []
    for iteration in target.date_range.iterate_over_date_ranges(
        window_start - timedelta(days=31)
    ):
        if iteration.start_date < window_start:
            continue
        if iteration.start_date > window_end:
            break
        if target.is_zero_iteration(iteration.start_date):
            continue
        scored.append(
            (
                iteration.start_date,
                compute_match_score(operation, target, iteration.start_date),
            )
        )

    best_iso = ""
    if scored:
        best_iso = max(scored, key=lambda s: s[1])[0].isoformat()

    scored.sort(key=lambda s: s[0])
    iterations = tuple(
        Iteration(iso=d.isoformat(), label=d.strftime("%d/%m/%Y"), score=score)
        for d, score in scored
    )
    window_label = f"{window_start.strftime('%m/%Y')} → {window_end.strftime('%m/%Y')}"
    return window_label, iterations, best_iso


def target_display_name(names: Mapping[int, str], target_id: int) -> str:
    """Name a link target, falling back to its id when it no longer exists."""
    return names.get(target_id, f"#{target_id}")


class CurrentLink(NamedTuple):
    """The operation's existing link, for display on the link page."""

    kind: str
    target_id: int
    target_name: str


def current_link(app: ApplicationService, operation_id: int) -> CurrentLink | None:
    """Describe the operation's current link, or None if unlinked."""
    if (link := app.get_link_for_operation(operation_id)) is None:
        return None
    if link.target_type is LinkType.BUDGET:
        names = {b.id: b.description for b in app.get_all_budgets() if b.id is not None}
        kind = "budget"
    else:
        names = {
            p.id: p.description
            for p in app.get_all_planned_operations()
            if p.id is not None
        }
        kind = "planned"
    return CurrentLink(
        kind=kind,
        target_id=link.target_id,
        target_name=target_display_name(names, link.target_id),
    )


def _seeded_iteration(operation: HistoricOperation, target: PlannedOperation) -> date:
    """The occurrence the operation falls in, or the first one."""
    occurrence = target.date_range.current_date_range(
        operation.operation_date,
        approx_before=target.matcher.approximation_date_range,
        approx_after=target.matcher.approximation_date_range,
    )
    if occurrence is None:
        return target.date_range.start_date
    return occurrence.start_date


def link_source_operation(
    app: ApplicationService, operation_id: OperationId, target: PlannedOperation
) -> None:
    """Link the operation a planned operation was created from to its occurrence.

    A link to anything else is the user's and is left alone. A link automatic
    matching just made to this same target is replaced by a manual one: editing
    the planned operation recomputes automatic links, and this one has to hold.
    """
    existing = app.get_link_for_operation(operation_id)
    if existing is not None and (
        existing.target_type is not LinkType.PLANNED_OPERATION
        or existing.target_id != target.id
    ):
        return
    operation = app.get_operation_by_id(operation_id)
    app.create_manual_link(operation, target, _seeded_iteration(operation, target))


def target_object(
    app: ApplicationService, kind: str, target_id: int
) -> Budget | PlannedOperation:
    """Return the concrete target for create_manual_link."""
    if kind == "planned":
        return app.get_planned_operation_by_id(target_id)
    return app.get_budget_by_id(target_id)


# -----------------------------------------------------------------------------
# The other direction: from an iteration, the operations that could be it
# -----------------------------------------------------------------------------


class ExistingLink(NamedTuple):
    """What already counts a candidate operation, and what it would give up."""

    target_name: str
    iteration_date: date
    is_budget: bool
    """A budget has no iteration to hand back; it just stops counting the amount."""

    is_same_target: bool
    """The link already points at the planned operation being linked to."""

    is_upcoming: bool
    """The occurrence it pays is after the balance date, so it is not late yet."""

    counted: bool
    """Whether the forecast still expects this amount, so re-pointing frees it.

    An occurrence past the late horizon, or a budget month already closed, has
    left the forecast: taking its operation away changes a past report, not the
    margin, and the confirmation must not promise otherwise.
    """


class OperationCandidate(NamedTuple):
    """An operation offered as the one that paid an overdue iteration."""

    operation_id: OperationId
    operation_date: date
    description: str
    note: str | None
    amount: float
    score: float
    amount_match: AmountMatch
    reason: str
    """The amount hint as the templates show it, empty when it says nothing."""

    existing: ExistingLink | None

    best_iteration: date | None
    """The planned operation's occurrence this operation fits best."""


def _existing_links(
    app: ApplicationService, target: PlannedOperation
) -> dict[OperationId, ExistingLink]:
    """Describe every operation's current link, for the candidate badges."""
    budgets = {b.id: b.description for b in app.get_all_budgets() if b.id is not None}
    planned = {
        p.id: p.description
        for p in app.get_all_planned_operations()
        if p.id is not None
    }
    horizon_start = app.balance_date - LATE_HORIZON
    month_start = date.today().replace(day=1)
    described = {}
    for link in app.get_all_links():
        is_budget = link.target_type is LinkType.BUDGET
        names = budgets if is_budget else planned
        floor = month_start if is_budget else horizon_start
        described[link.operation_unique_id] = ExistingLink(
            target_name=target_display_name(names, link.target_id),
            iteration_date=link.iteration_date,
            is_budget=is_budget,
            is_same_target=not is_budget and link.target_id == target.id,
            is_upcoming=link.iteration_date > app.balance_date,
            counted=link.iteration_date >= floor,
        )
    return described


def build_operation_candidates(
    app: ApplicationService,
    target: PlannedOperation,
    iteration_date: date,
    query: str = "",
) -> tuple[OperationCandidate, ...]:
    """Rank the operations that could be the given iteration, best first.

    Args:
        app: The application service.
        target: The planned operation the iteration belongs to.
        iteration_date: The iteration being linked, fixed by the caller.
        query: A search text. Given one, every operation whose description or
            note matches is considered, however far from the iteration it falls.

    Returns:
        The candidates, best first, already-linked ones included so a
        mis-attribution can be corrected rather than hidden.
    """
    if query:
        criteria = OperationFilter(search_text=query)
    else:
        criteria = OperationFilter(
            date_from=iteration_date - CANDIDATE_WINDOW,
            date_to=iteration_date + CANDIDATE_WINDOW,
        )
    links = _existing_links(app, target)

    return tuple(
        OperationCandidate(
            operation_id=scored.operation.unique_id,
            operation_date=scored.operation.operation_date,
            description=scored.operation.description,
            note=scored.operation.note,
            amount=float(scored.operation.amount),
            score=scored.score,
            amount_match=scored.amount_match,
            reason=_reason(scored.amount_match),
            existing=links.get(scored.operation.unique_id),
            best_iteration=best_iteration(scored.operation, target),
        )
        for scored in rank_operations(
            target, iteration_date, app.get_operations(criteria)
        )
    )


_MIN_OPERATION_SCORE = 55.0
"""The floor an operation clears to be offered by default.

Above the 50 that falling on the right day in the right category already scores:
in any given week a dozen operations do that. The target floor cannot be reused
— targets are few, and picking one only loads its iterations.

An exact amount is exempt: it is the strongest single signal there is, and an
operation the matcher missed is often uncategorized, which costs it 20 points it
cannot earn back.
"""


def filter_operation_candidates(
    candidates: tuple[OperationCandidate, ...], query: str, show_all: bool
) -> tuple[tuple[OperationCandidate, ...], int]:
    """Narrow the operation candidates; return (shown, hidden_count).

    Nothing is padded out: a list of 5% matches, ranked, reads as an answer.
    """
    return filter_candidates(
        candidates,
        query,
        show_all,
        keep=lambda c: c.amount_match is AmountMatch.EXACT,
        min_score=_MIN_OPERATION_SCORE,
        pad_with_weak=False,
        searched=lambda c: (c.description, c.note or ""),
    )


_SUGGESTION_MIN_SCORE = 70.0
"""An exact amount on the day, or an amount and a category with the day a little off.

Below it, an operation of the right amount ten days off already competes: in the
demo, a 25 € grocery run would pass for a 25 € insurance premium.
"""

_SUGGESTION_LEAD = 10.0
"""How far ahead of the next candidate the suggestion must be."""


def suggest_operation(
    candidates: tuple[OperationCandidate, ...], iteration_date: date
) -> OperationCandidate | None:
    """The candidate that most likely paid the iteration, or None if none stands out.

    An operation that fits another occurrence of the same planned operation
    better, or already pays one, is that occurrence's payment: it neither wins
    nor competes. Without this, the rent paid a few days early for September
    would be offered for a late August too.
    """
    eligible = [
        c
        for c in candidates
        if c.best_iteration == iteration_date
        and (c.existing is None or not c.existing.is_same_target)
    ]
    if not eligible:
        return None
    best = eligible[0]
    if best.amount_match is AmountMatch.OFF or best.score < _SUGGESTION_MIN_SCORE:
        return None
    if len(eligible) > 1 and best.score - eligible[1].score < _SUGGESTION_LEAD:
        return None
    return best
