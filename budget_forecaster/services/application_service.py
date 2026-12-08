"""Central application service orchestrating data flow between services.

This module contains the ApplicationService class that serves as a thin
facade for the presentation layer, delegating orchestration logic to focused
use cases while providing direct access to read-only service methods.
"""

import logging
from collections.abc import Iterable, Mapping, Set
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import RecurringDay
from budget_forecaster.core.types import (
    BudgetId,
    Category,
    ImportProgressCallback,
    IterationDate,
    IterationState,
    LinkType,
    OperationId,
    PlannedOperationId,
    TargetId,
)
from budget_forecaster.domain.category.category_catalog import CategoryCatalog
from budget_forecaster.domain.forecast.forecast import Forecast
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.iteration_resolution import IterationResolution
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.infrastructure.persistence.persistent_account import (
    PersistentAccount,
)
from budget_forecaster.services.account.account_analysis_report import (
    AccountAnalysisReport,
)
from budget_forecaster.services.forecast.forecast_service import (
    CategoryDetail,
    ForecastService,
    MarginInfo,
    MonthlySummary,
)
from budget_forecaster.services.forecast.iteration_lifecycle import (
    OVERDUE_LISTING_WINDOW,
    derive_past_iterations,
    index_resolutions,
)
from budget_forecaster.services.forecast.plan_gaps import PlanGaps, compute_plan_gaps
from budget_forecaster.services.import_service import (
    ImportResult,
    ImportService,
    ImportSummary,
)
from budget_forecaster.services.operation.auto_categorizer import suggest_categories
from budget_forecaster.services.operation.category_service import CategoryService
from budget_forecaster.services.operation.iteration_resolution_service import (
    IterationResolutionService,
)
from budget_forecaster.services.operation.operation_link_service import (
    OperationLinkService,
)
from budget_forecaster.services.operation.operation_service import (
    OperationCategoryUpdate,
    OperationFilter,
    OperationService,
)
from budget_forecaster.services.use_cases import (
    CategorizeUseCase,
    ComputeForecastUseCase,
    ImportUseCase,
    ManageLinksUseCase,
    ManageTargetsUseCase,
    MatcherCache,
)

logger = logging.getLogger(__name__)


class UpcomingIteration(NamedTuple):
    """A single upcoming iteration of a planned operation."""

    planned_operation_id: PlannedOperationId | None
    """None for an operation that was never saved, so it cannot be opened."""

    iteration_date: date
    description: str
    amount: float
    currency: str
    period: relativedelta | None
    postponed_from: date | None = None
    """The iteration's original date when the user moved it here."""


def get_upcoming_iterations(
    planned_operations: tuple[PlannedOperation, ...],
    balance_date: date,
    horizon_days: int = 30,
    resolutions: tuple[IterationResolution, ...] = (),
    matched_iterations: Mapping[PlannedOperationId, Set[date]] | None = None,
) -> tuple[UpcomingIteration, ...]:
    """Get the iterations due after the balance date, up to the horizon.

    The balance date splits the two views: what is due by then is overdue and
    listed with the decisions it needs, what comes after is still expected and
    listed here. An iteration between the balance date and today belongs here —
    the bank data does not cover it yet. Iterations the user postponed into the
    window show on their new date.

    Args:
        planned_operations: All planned operations.
        balance_date: The account's balance date.
        horizon_days: Number of days ahead of today to look.
        resolutions: The user's decisions on unmatched iterations.
        matched_iterations: Iteration dates already linked, per planned operation.

    Returns:
        Upcoming iterations sorted by date ascending.
    """
    start = balance_date + timedelta(days=1)
    cutoff = date.today() + timedelta(days=horizon_days)
    iterations: list[UpcomingIteration] = []
    postponed = index_resolutions(resolutions)

    for op in planned_operations:
        period = (
            op.date_range.period if isinstance(op.date_range, RecurringDay) else None
        )
        for date_range in op.date_range.iterate_over_date_ranges(from_date=start):
            if (iteration_date := date_range.start_date) > cutoff:
                break
            if iteration_date < start or op.is_zero_iteration(iteration_date):
                continue
            iterations.append(
                UpcomingIteration(
                    planned_operation_id=op.id,
                    iteration_date=iteration_date,
                    description=op.description,
                    amount=op.amount_of(iteration_date),
                    currency=op.currency,
                    period=period,
                )
            )
        if op.id is None:
            continue
        iterations.extend(
            _postponed_into_window(
                op,
                postponed.get(op.id, {}).values(),
                (matched_iterations or {}).get(op.id, frozenset()),
                start,
                cutoff,
                period,
            )
        )

    return tuple(sorted(iterations, key=lambda it: it.iteration_date))


def _postponed_into_window(
    op: PlannedOperation,
    resolutions: Iterable[IterationResolution],
    matched: Set[date],
    start: date,
    cutoff: date,
    period: relativedelta | None,
) -> tuple[UpcomingIteration, ...]:
    """Build the entries for iterations the user moved into the window.

    A link settles the iteration whatever the user decided, and a decision left
    over from an earlier date range applies to no iteration at all, nor does one
    on an iteration since set to zero.
    """
    moved: list[UpcomingIteration] = []
    for resolution in resolutions:
        moved_to = resolution.postponed_to
        if moved_to is None or not start <= moved_to <= cutoff:
            continue
        if resolution.iteration_date in matched:
            continue
        if not op.produces_iteration(resolution.iteration_date):
            continue
        if op.is_zero_iteration(resolution.iteration_date):
            continue
        moved.append(
            UpcomingIteration(
                planned_operation_id=op.id,
                iteration_date=moved_to,
                description=op.description,
                amount=op.amount_of(resolution.iteration_date),
                currency=op.currency,
                period=period,
                postponed_from=resolution.iteration_date,
            )
        )
    return tuple(moved)


class OverdueIteration(NamedTuple):
    """A past iteration awaiting the user's decision, for the overdue list."""

    planned_operation_id: PlannedOperationId
    iteration_date: date
    description: str
    amount: float
    currency: str
    state: IterationState
    days_overdue: int
    counted_on: date | None
    """The date the forecast counts the amount on; None when it is not counted."""

    postponed_to: date | None = None
    """The date the user had chosen, when that date passed with nothing matching it."""


class ApplicationService:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """Thin facade delegating orchestration to focused use cases.

    This service coordinates data flow between specialized use cases:
    - ImportUseCase: Import operations from bank exports
    - CategorizeUseCase: Categorize operations with heuristic link management
    - ManageTargetsUseCase: CRUD for planned operations/budgets + split
    - ManageLinksUseCase: Manual link creation
    - ComputeForecastUseCase: Forecast report computation

    Read-only methods are delegated directly to the underlying services.
    """

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        persistent_account: PersistentAccount,
        import_service: ImportService,
        operation_service: OperationService,
        forecast_service: ForecastService,
        operation_link_service: OperationLinkService,
        iteration_resolution_service: IterationResolutionService,
    ) -> None:
        """Initialize the application service.

        Args:
            persistent_account: The persistent account for accessing operations.
            import_service: Service for importing bank exports.
            operation_service: Service for operation CRUD.
            forecast_service: Service for forecast and target CRUD.
            operation_link_service: Service for link management.
            iteration_resolution_service: Service for decisions on late iterations.
        """
        # Shared dependency
        matcher_cache = MatcherCache(forecast_service)
        self._matcher_cache = matcher_cache

        self._import_uc = ImportUseCase(
            import_service, persistent_account, operation_link_service, matcher_cache
        )
        self._categorize_uc = CategorizeUseCase(
            operation_service, operation_link_service, matcher_cache
        )
        self._targets_uc = ManageTargetsUseCase(
            forecast_service,
            persistent_account,
            operation_link_service,
            iteration_resolution_service,
            matcher_cache,
        )
        self._links_uc = ManageLinksUseCase(
            operation_link_service, iteration_resolution_service
        )
        self._forecast_uc = ComputeForecastUseCase(
            forecast_service, operation_link_service, iteration_resolution_service
        )

        # Direct service references for pure delegations
        self._persistent_account = persistent_account
        self._operation_service = operation_service
        self._forecast_service = forecast_service
        self._import_service = import_service
        self._operation_link_service = operation_link_service
        self._iteration_resolution_service = iteration_resolution_service
        self._category_service = CategoryService(persistent_account.repository)

    def save_operation_changes(self) -> None:
        """Persist in-memory operation edits (e.g. categorization) and reload.

        Categorization mutates the in-memory account; without this the change is
        neither stored nor reflected by the account's aggregated operations.
        """
        self._persistent_account.save()
        self._persistent_account.reload()

    # -------------------------------------------------------------------------
    # Import operations (delegated to ImportUseCase)
    # -------------------------------------------------------------------------

    def import_file(self, path: Path, move_to_processed: bool = False) -> ImportResult:
        """Import a bank export file and create heuristic links."""
        return self._import_uc.import_file(path, move_to_processed)

    def import_from_inbox(
        self,
        on_progress: ImportProgressCallback | None = None,
    ) -> ImportSummary:
        """Import all bank exports from the inbox folder."""
        return self._import_uc.import_from_inbox(on_progress)

    # -------------------------------------------------------------------------
    # Categorization (delegated to CategorizeUseCase)
    # -------------------------------------------------------------------------

    def categorize_operations(
        self, operation_ids: tuple[OperationId, ...], category: Category
    ) -> tuple[OperationCategoryUpdate, ...]:
        """Categorize operations and create heuristic links."""
        return self._categorize_uc.categorize_operations(operation_ids, category)

    def confirm_categories(self, operation_ids: tuple[OperationId, ...]) -> int:
        """Make the guessed categories of these operations the user's.

        The category does not change, so links stay as they are. Returns the
        number of operations confirmed.
        """
        confirmed = 0
        for operation_id in operation_ids:
            operation = self._operation_service.get_operation_by_id(operation_id)
            if operation.is_category_guessed:
                self._operation_service.update_operation(
                    operation_id, category=operation.category
                )
                confirmed += 1
        return confirmed

    def set_operation_note(self, operation_id: OperationId, note: str) -> None:
        """Set the note of an operation; a blank note clears it."""
        self._operation_service.update_operation(operation_id, note=note)

    # -------------------------------------------------------------------------
    # Categories
    # -------------------------------------------------------------------------

    def category_catalog(self) -> CategoryCatalog:
        """The categories the user can pick, with their names."""
        return self._category_service.catalog()

    def create_category(self, name: str) -> Category:
        """Create a category under this name and return its key."""
        return self._category_service.create_category(name)

    def rename_category(self, category: Category, name: str) -> None:
        """Give a category a new name."""
        self._category_service.rename_category(category, name)

    def delete_category(self, category: Category, replacement: Category) -> None:
        """Delete a category and move its operations and targets to another.

        The write bypasses the in-memory account and matchers, so both reload.
        """
        self._category_service.delete_category(category, replacement)
        self._persistent_account.reload()
        self._matcher_cache.clear()

    # -------------------------------------------------------------------------
    # Planned operation CRUD (delegated to ManageTargetsUseCase)
    # -------------------------------------------------------------------------

    def add_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Add a new planned operation and create heuristic links."""
        return self._targets_uc.add_planned_operation(op)

    def update_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Update a planned operation and recalculate its links."""
        return self._targets_uc.update_planned_operation(op)

    def delete_planned_operation(self, op_id: PlannedOperationId) -> None:
        """Delete a planned operation and its links."""
        self._targets_uc.delete_planned_operation(op_id)

    # -------------------------------------------------------------------------
    # Budget CRUD (delegated to ManageTargetsUseCase)
    # -------------------------------------------------------------------------

    def add_budget(self, budget: Budget) -> Budget:
        """Add a new budget and create heuristic links."""
        return self._targets_uc.add_budget(budget)

    def update_budget(self, budget: Budget) -> Budget:
        """Update a budget and recalculate its links."""
        return self._targets_uc.update_budget(budget)

    def delete_budget(self, budget_id: BudgetId) -> None:
        """Delete a budget and its links."""
        self._targets_uc.delete_budget(budget_id)

    # -------------------------------------------------------------------------
    # Operation read methods (delegated to OperationService)
    # -------------------------------------------------------------------------

    @property
    def balance(self) -> float:
        """Get the current account balance."""
        return self._operation_service.balance

    @property
    def currency(self) -> str:
        """Get the account currency."""
        return self._operation_service.currency

    @property
    def balance_date(self) -> date:
        """Get the date the balance was last updated."""
        return self._operation_service.balance_date

    def get_operations(
        self, filter_: OperationFilter | None = None
    ) -> tuple[HistoricOperation, ...]:
        """Get operations, optionally filtered."""
        return tuple(self._operation_service.get_operations(filter_))

    def get_uncategorized_operations(self) -> tuple[HistoricOperation, ...]:
        """Get all uncategorized operations."""
        return tuple(self._operation_service.get_uncategorized_operations())

    def count_uncategorized_operations(self) -> int:
        """Count uncategorized operations, without sorting or copying the list."""
        return self._operation_service.count_uncategorized()

    def get_operation_by_id(self, operation_id: int) -> HistoricOperation:
        """Get a single operation by its ID."""
        return self._operation_service.get_operation_by_id(operation_id)

    def suggest_categories(
        self, operations: tuple[HistoricOperation, ...]
    ) -> dict[OperationId, Category]:
        """The category the user usually gives each operation's payee."""
        return suggest_categories(self._operation_service.operations, operations)

    @property
    def operations(self) -> tuple[HistoricOperation, ...]:
        """Get all operations from the account."""
        return self._operation_service.operations

    def get_category_totals(
        self, filter_criteria: OperationFilter | None = None
    ) -> dict[Category, float]:
        """Get total amounts per category."""
        return self._operation_service.get_category_totals(filter_criteria)

    # -------------------------------------------------------------------------
    # Link methods (delegated to ManageLinksUseCase / OperationLinkService)
    # -------------------------------------------------------------------------

    def get_all_links(self) -> tuple[OperationLink, ...]:
        """Get all operation links."""
        return self._operation_link_service.get_all_links()

    def get_links_for_target(
        self, target: PlannedOperation | Budget
    ) -> tuple[OperationLink, ...]:
        """Get the links that count operations for a planned operation or budget."""
        return self._operation_link_service.load_links_for_target(target)

    def get_link_for_operation(self, operation_id: int) -> OperationLink | None:
        """Get the link for a specific operation."""
        return self._operation_link_service.get_link_for_operation(operation_id)

    def delete_link(self, operation_id: int) -> None:
        """Delete a link for an operation."""
        self._operation_link_service.delete_link(operation_id)

    def create_manual_link(
        self,
        operation: HistoricOperation,
        target: PlannedOperation | Budget,
        iteration_date: date,
    ) -> OperationLink:
        """Create a manual link between an operation and a target."""
        return self._links_uc.create_manual_link(operation, target, iteration_date)

    # -------------------------------------------------------------------------
    # Forecast read methods (delegated to ForecastService / ComputeForecastUseCase)
    # -------------------------------------------------------------------------

    def get_all_planned_operations(self) -> tuple[PlannedOperation, ...]:
        """Get all planned operations sorted alphabetically by description."""
        operations = self._forecast_service.get_all_planned_operations()
        return tuple(sorted(operations, key=lambda op: op.description.lower()))

    def get_upcoming_planned_iterations(
        self, horizon_days: int = 30
    ) -> tuple[UpcomingIteration, ...]:
        """Get upcoming iterations of planned operations within a time horizon.

        Args:
            horizon_days: Number of days ahead to look.

        Returns:
            Upcoming iterations sorted by date ascending.
        """
        return get_upcoming_iterations(
            self.get_all_planned_operations(),
            self.balance_date,
            horizon_days,
            self._iteration_resolution_service.get_all_resolutions(),
            self._linked_iterations_by_planned_operation(),
        )

    def _linked_iterations_by_planned_operation(
        self,
    ) -> dict[PlannedOperationId, set[date]]:
        """Index the iteration dates already matched, per planned operation."""
        linked: dict[PlannedOperationId, set[date]] = {}
        for link in self._operation_link_service.get_all_links():
            if link.target_type == LinkType.PLANNED_OPERATION:
                linked.setdefault(link.target_id, set()).add(link.iteration_date)
        return linked

    def get_overdue_iterations(self) -> tuple[OverdueIteration, ...]:
        """Get the past iterations awaiting a decision, oldest first.

        Postponed and skipped iterations are left out: the user already decided,
        and their decision is listed on the planned operation itself.

        The list reaches back OVERDUE_LISTING_WINDOW. Anything older left the
        forecast a month before that, and a month of not acting on it says enough.

        The window is checked per occurrence, not only through the derivation's own
        bound: a stored decision widens that bound so old decisions keep being
        honoured, and one such decision must not drag the undecided tail back in.
        """
        balance_date = self.balance_date
        listing_start = balance_date - OVERDUE_LISTING_WINDOW
        linked = self._linked_iterations_by_planned_operation()
        resolutions = index_resolutions(
            self._iteration_resolution_service.get_all_resolutions()
        )

        overdue: list[OverdueIteration] = []
        for op in self.get_all_planned_operations():
            if op.id is None:
                continue
            for past in derive_past_iterations(
                op,
                balance_date,
                linked.get(op.id, set()),
                resolutions.get(op.id, {}),
                since=listing_start,
            ):
                if past.state not in (IterationState.LATE, IterationState.EXPIRED):
                    continue
                if (
                    reference := past.postponed_to or past.iteration_date
                ) < listing_start:
                    continue
                overdue.append(
                    OverdueIteration(
                        planned_operation_id=past.planned_operation_id,
                        iteration_date=past.iteration_date,
                        description=past.description,
                        amount=past.amount,
                        currency=past.currency,
                        state=past.state,
                        days_overdue=(balance_date - reference).days,
                        counted_on=past.effective_date,
                        postponed_to=past.postponed_to,
                    )
                )

        return tuple(sorted(overdue, key=lambda it: it.iteration_date))

    def count_overdue_iterations(self) -> int:
        """Count the past iterations awaiting a decision, for the nav badge."""
        return len(self.get_overdue_iterations())

    def get_iteration_resolutions(
        self, op_id: PlannedOperationId
    ) -> tuple[IterationResolution, ...]:
        """Get the decisions taken on a planned operation, oldest iteration first."""
        return self._iteration_resolution_service.get_resolutions_for_planned_operation(
            op_id
        )

    def skip_iteration(
        self,
        op_id: PlannedOperationId,
        iteration_date: IterationDate,
        note: str | None = None,
    ) -> IterationResolution:
        """Stop counting an iteration that never happened."""
        return self._iteration_resolution_service.skip(op_id, iteration_date, note)

    def postpone_iteration(
        self,
        op_id: PlannedOperationId,
        iteration_date: IterationDate,
        postponed_to: date,
        note: str | None = None,
    ) -> IterationResolution:
        """Move an iteration to a later date."""
        return self._iteration_resolution_service.postpone(
            op_id, iteration_date, postponed_to, note
        )

    def restore_iteration(
        self, op_id: PlannedOperationId, iteration_date: IterationDate
    ) -> None:
        """Drop a decision, putting the iteration back to its derived state."""
        self._iteration_resolution_service.restore(op_id, iteration_date)

    def get_all_budgets(self) -> tuple[Budget, ...]:
        """Get all budgets sorted alphabetically by description."""
        budgets = self._forecast_service.get_all_budgets()
        return tuple(sorted(budgets, key=lambda b: b.description.lower()))

    def get_budget_by_id(self, budget_id: BudgetId) -> Budget:
        """Get a budget by ID."""
        return self._forecast_service.get_budget_by_id(budget_id)

    def get_planned_operation_by_id(
        self, op_id: PlannedOperationId
    ) -> PlannedOperation:
        """Get a planned operation by ID."""
        return self._forecast_service.get_planned_operation_by_id(op_id)

    def load_forecast(self) -> Forecast:
        """Load the forecast from the database."""
        return self._forecast_service.load_forecast()

    def reload_forecast(self) -> Forecast:
        """Reload the forecast and drop the cached report.

        Use this after operations change (category, link) so the next report
        computation reflects the new data instead of returning a stale one.
        """
        return self._forecast_service.reload_forecast()

    def reload_account(self) -> None:
        """Re-read the account from storage.

        Needed after a write that bypassed the in-memory account (a bank sync
        persists through its own account instance), so the cached one catches up.
        """
        self._persistent_account.reload()

    def compute_report(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> AccountAnalysisReport:
        """Compute the forecast report."""
        return self._forecast_uc.compute_report(start_date, end_date)

    def get_balance_evolution_summary(
        self, frequency: str | None = "W"
    ) -> list[tuple[date, float]]:
        """Get balance evolution from the last computed report.

        frequency is a pandas resample rule; None keeps daily granularity.
        """
        return self._forecast_service.get_balance_evolution_summary(frequency)

    def get_monthly_summary(self) -> list[MonthlySummary]:
        """Get monthly summary from the last computed report."""
        return self._forecast_service.get_monthly_summary()

    def get_month_window(self) -> tuple[date, date] | None:
        """The first and last month the monthly summaries cover, None before a report."""
        return self._forecast_service.get_month_window()

    def get_category_detail(self, category: str, month: date) -> CategoryDetail:
        """Get detailed breakdown for a category in a given month.

        Args:
            category: Category name.
            month: First day of the month.

        Returns:
            Full category detail for the modal drill-down.
        """
        links = self._operation_link_service.get_all_links()
        return self._forecast_service.get_category_detail(category, month, links)

    def get_plan_gaps(self, months: int) -> PlanGaps:
        """Why the last months that are over ended away from the plan.

        The window holds the months before the balance date's month, and none
        before the first month the account covers in full.
        """
        if not (operations := self.operations):
            return PlanGaps(months=(), items=())
        first_day = min(op.operation_date for op in operations)
        first_full = first_day.replace(day=1)
        if first_day.day != 1:
            first_full += relativedelta(months=1)
        current = self.balance_date.replace(day=1)
        window = tuple(
            month
            for back in range(months, 0, -1)
            if (month := current - relativedelta(months=back)) >= first_full
        )
        return compute_plan_gaps(
            operations,
            self._forecast_service.load_forecast(),
            self._operation_link_service.get_all_links(),
            window,
        )

    def get_category_statistics(self) -> list[tuple[str, float, float]]:
        """Get category statistics from the report."""
        return self._forecast_service.get_category_statistics()

    @property
    def margin_threshold(self) -> float:
        """The margin threshold from settings."""
        return self._forecast_service.margin_threshold

    @margin_threshold.setter
    def margin_threshold(self, threshold: float) -> None:
        self._forecast_service.margin_threshold = threshold

    @property
    def expense_breakdown_threshold(self) -> float:
        """The expense breakdown threshold percentage."""
        return self._forecast_service.expense_breakdown_threshold

    @expense_breakdown_threshold.setter
    def expense_breakdown_threshold(self, threshold: float) -> None:
        self._forecast_service.expense_breakdown_threshold = threshold

    def get_available_margin(self, month: date) -> MarginInfo | None:
        """Get available margin for a given month.

        Args:
            month: First day of the selected month.

        Returns:
            MarginInfo with margin details, or None if no report.
        """
        return self._forecast_service.get_available_margin(
            month, self._forecast_service.margin_threshold
        )

    # -------------------------------------------------------------------------
    # Import read methods (delegated to ImportService)
    # -------------------------------------------------------------------------

    @property
    def inbox_path(self) -> Path:
        """Get the inbox path for imports."""
        return self._import_service.inbox_path

    def has_pending_imports(self) -> bool:
        """Check if there are pending imports in the inbox."""
        return self._import_service.has_pending_imports

    def get_pending_import_count(self) -> int:
        """Get the count of pending imports."""
        return self._import_service.pending_import_count

    def get_supported_exports_in_inbox(self) -> list[Path]:
        """Get list of supported export files in the inbox."""
        return self._import_service.get_supported_exports_in_inbox()

    def is_supported_export(self, path: Path) -> bool:
        """Check if a path is a supported bank export."""
        return self._import_service.is_supported_export(path)

    # -------------------------------------------------------------------------
    # Report access
    # -------------------------------------------------------------------------

    @property
    def report(self) -> AccountAnalysisReport | None:
        """Get the last computed report, if any."""
        return self._forecast_service.report

    # -------------------------------------------------------------------------
    # Split operations (delegated to ManageTargetsUseCase)
    # -------------------------------------------------------------------------

    def get_next_non_actualized_iteration(
        self,
        target_type: LinkType,
        target_id: TargetId,
    ) -> IterationDate | None:
        """Find the next iteration that has no linked operation."""
        return self._targets_uc.get_next_non_actualized_iteration(
            target_type, target_id
        )

    def split_planned_operation_at_date(
        self,
        operation_id: OperationId,
        split_date: date,
        new_amount: Amount | None = None,
        new_period: relativedelta | None = None,
    ) -> PlannedOperation:
        """Split a planned operation at the given date."""
        return self._targets_uc.split_planned_operation_at_date(
            operation_id, split_date, new_amount, new_period
        )

    def end_planned_operation(
        self, operation_id: PlannedOperationId, end_date: date
    ) -> PlannedOperation:
        """Stop a recurring planned operation on end_date, keeping its past."""
        return self._targets_uc.end_planned_operation(operation_id, end_date)

    def end_budget(self, budget_id: BudgetId, end_date: date) -> Budget:
        """Stop a recurring budget on end_date, keeping its past."""
        return self._targets_uc.end_budget(budget_id, end_date)

    def set_iteration_amount(
        self,
        target_type: LinkType,
        target_id: TargetId,
        iteration_date: IterationDate,
        amount: Amount,
    ) -> PlannedOperation | Budget:
        """Give one iteration of a recurring target its own amount."""
        return self._targets_uc.set_iteration_amount(
            target_type, target_id, iteration_date, amount
        )

    def split_budget_at_date(
        self,
        budget_id: BudgetId,
        split_date: date,
        new_amount: Amount | None = None,
        new_period: relativedelta | None = None,
        new_duration: relativedelta | None = None,
    ) -> Budget:
        """Split a budget at the given date."""
        return self._targets_uc.split_budget_at_date(
            budget_id, split_date, new_amount, new_period, new_duration
        )
