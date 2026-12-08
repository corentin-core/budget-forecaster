"""Service for forecast operations."""

import enum
import logging
from datetime import date, timedelta
from typing import Any, NamedTuple, SupportsFloat, TypedDict, cast

import pandas as pd
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.date_range import (
    DateRangeInterface,
    RecurringDateRange,
)
from budget_forecaster.core.types import (
    BudgetColumn,
    BudgetId,
    Category,
    IterationDate,
    LinkType,
    OperationId,
    PlannedOperationId,
    TargetId,
)
from budget_forecaster.domain.account.account_interface import AccountInterface
from budget_forecaster.domain.forecast.forecast import Forecast
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.iteration_resolution import IterationResolution
from budget_forecaster.domain.operation.link_attribution import linked_month
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.i18n import _
from budget_forecaster.infrastructure.persistence.repository_interface import (
    RepositoryInterface,
)
from budget_forecaster.services.account.account_analysis_report import (
    AccountAnalysisReport,
)
from budget_forecaster.services.account.account_analyzer import AccountAnalyzer

# Months that are over, before the current one, the monthly review reaches back to.
REVIEWED_MONTHS = 12

logger = logging.getLogger(__name__)


class ForecastSourceType(enum.Enum):
    """Type of forecast source: budget envelope or planned operation."""

    BUDGET = enum.auto()
    PLANNED_OPERATION = enum.auto()


class CategoryBudget(TypedDict):
    """Budget values for a category in a given month."""

    planned: float
    actual: float
    linked_actual: float
    """Part of actual from operations linked to a planned operation or a budget."""
    forecast: float
    is_income: bool


class MonthlySummary(TypedDict):
    """Monthly budget summary."""

    month: Any  # pandas Timestamp
    categories: dict[str, CategoryBudget]


class PlannedSourceDetail(TypedDict):
    """A single planned source for a category in a month."""

    source_id: int | None
    forecast_source_type: ForecastSourceType
    description: str
    periodicity: str
    amount: float
    iteration_day: int  # for budgets: period start day (used for sorting)


class AttributedOperationDetail(TypedDict):
    """An operation attributed to a category in a month (link-aware)."""

    operation_id: int
    operation_date: date
    description: str
    amount: float
    cross_month_annotation: str  # empty if same month
    link_type: str  # "budget", "planned_operation", or "" if unlinked
    link_target_id: int  # id of the linked budget/planned op, or 0
    link_target_name: str  # name of the linked budget/planned op, or ""


class CategoryDetail(TypedDict):
    """Full detail for a category in a given month."""

    category: Category
    month: date
    planned_sources: tuple[PlannedSourceDetail, ...]
    operations: tuple[AttributedOperationDetail, ...]
    total_planned: float
    total_actual: float
    forecast: float
    remaining: float
    is_income: bool


class MarginInfo(TypedDict):
    """Available margin information for a given month."""

    available_margin: float
    balance_at_month_start: float
    lowest_balance: float
    lowest_balance_date: date
    threshold: float


class _PeriodicityInfo(NamedTuple):
    """Display period information extracted from a date range."""

    label: str  # e.g. "monthly", "every 3 months", "one-time"
    unit: str  # e.g. "month", "3 months", "" (empty for one-time)


def _df_value(
    df: pd.DataFrame, month: Any, category: str, column: BudgetColumn
) -> float:
    """Get a value from the budget forecast DataFrame, defaulting to 0."""
    if (month, column) in df.columns:
        return float(cast(SupportsFloat, df.loc[category, (month, column)]))
    return 0.0


def _ordinal(day: int) -> str:
    """Return the ordinal for a day number (translatable)."""
    if 11 <= day <= 13:
        return _("{n}th").format(n=day)
    match day % 10:
        case 1:
            return _("{n}st").format(n=day)
        case 2:
            return _("{n}nd").format(n=day)
        case 3:
            return _("{n}rd").format(n=day)
        case _:
            return _("{n}th").format(n=day)


def _describe_period(period: relativedelta) -> _PeriodicityInfo:
    """Build a readable label and unit for a recurrence period.

    Unit detection mirrors the duration input: years, then months, then whole
    weeks, then days. A singular period uses an adverb (monthly, weekly); a
    larger one uses a count phrase (every 3 months). The count phrases stay
    per-unit so translations keep the right gender and agreement.
    """
    if period.years:
        count, adverb, singular, plural = (
            period.years,
            _("yearly"),
            _("year"),
            _("years"),
        )
        many = _("every {count} years")
    elif period.months:
        count, adverb, singular, plural = (
            period.months,
            _("monthly"),
            _("month"),
            _("months"),
        )
        many = _("every {count} months")
    elif period.days and period.days % 7 == 0:
        count, adverb, singular, plural = (
            period.days // 7,
            _("weekly"),
            _("week"),
            _("weeks"),
        )
        many = _("every {count} weeks")
    elif period.days:
        count, adverb, singular, plural = (period.days, _("daily"), _("day"), _("days"))
        many = _("every {count} days")
    else:
        return _PeriodicityInfo(label=_("one-time"), unit="")

    if count == 1:
        return _PeriodicityInfo(label=adverb, unit=singular)
    return _PeriodicityInfo(label=many.format(count=count), unit=f"{count} {plural}")


def _periodicity_info(date_range: DateRangeInterface) -> _PeriodicityInfo:
    """Extract display period label and unit from a date range."""
    if isinstance(date_range, RecurringDateRange):
        return _describe_period(date_range.period)
    return _PeriodicityInfo(label=_("one-time"), unit="")


def _format_periodicity(planned_op: PlannedOperation) -> str:
    """Format the periodicity of a planned operation for display."""
    info = _periodicity_info(planned_op.date_range)
    ordinal = _ordinal(planned_op.date_range.start_date.day)
    return f"{info.label}, {ordinal}"


def _format_budget_periodicity(
    budget: Budget, month_start: date, month_end: date
) -> str:
    """Format the periodicity of a budget for display, including iteration dates."""
    info = _periodicity_info(budget.date_range)
    period = budget.date_range.current_date_range(month_start)
    amount = budget.amount_of(period.start_date) if period else budget.amount
    amount_str = f"{abs(amount):,.0f}"
    dates = f"{month_start.strftime('%d/%m')}→{month_end.strftime('%d/%m')}"
    if info.unit:
        return f"{amount_str}/{info.unit} ({dates})"
    return f"{amount_str} ({dates})"


def _cross_month_annotation(
    operation_date: date, month_start: date, month_end: date
) -> str:
    """Build a cross-month annotation if the operation is from another month."""
    if month_start <= operation_date <= month_end:
        return ""
    date_str = operation_date.strftime("%b %d")
    if operation_date < month_start:
        return _("paid early (operation dated {})").format(date_str)
    return _("paid late (operation dated {})").format(date_str)


def _build_link_index(
    operation_links: tuple[OperationLink, ...],
    operations: tuple[HistoricOperation, ...],
    budgets: tuple[Budget, ...],
) -> dict[OperationId, tuple[date, OperationLink]]:
    """Build a map from operation_unique_id to (linked month, link)."""
    dates = {op.unique_id: op.operation_date for op in operations}
    return {
        link.operation_unique_id: (
            linked_month(link, dates[link.operation_unique_id], budgets),
            link,
        )
        for link in operation_links
        if link.operation_unique_id in dates
    }


class _LinkInfo(NamedTuple):
    """What an operation's link contributes to its display, empty if unlinked."""

    type: str
    target_id: int
    target_name: str


def _resolve_link_info(
    link_entry: tuple[date, OperationLink] | None,
    target_names: dict[tuple[LinkType, TargetId], str],
) -> _LinkInfo:
    """Resolve link type, target id and target name from a link entry."""
    if link_entry is None:
        return _LinkInfo("", 0, "")
    link = link_entry[1]
    return _LinkInfo(
        link.target_type.value,
        link.target_id,
        target_names.get((link.target_type, link.target_id), ""),
    )


def _build_target_name_index(
    forecast: Forecast,
) -> dict[tuple[LinkType, TargetId], str]:
    """Build a map from (link_type, target_id) to target description."""
    index: dict[tuple[LinkType, TargetId], str] = {}
    for planned_op in forecast.operations:
        if planned_op.id is not None:
            index[(LinkType.PLANNED_OPERATION, planned_op.id)] = planned_op.description
    for budget in forecast.budgets:
        if budget.id is not None:
            index[(LinkType.BUDGET, budget.id)] = budget.description
    return index


def _collect_operation_sources(
    operations: tuple[PlannedOperation, ...],
    category: Category,
    month_start: date,
    month_end: date,
) -> tuple[PlannedSourceDetail, ...]:
    """Collect planned operation sources for a category/month."""
    sources: list[PlannedSourceDetail] = []
    for planned_op in operations:
        if planned_op.category != category:
            continue
        if not (amount := planned_op.amount_on_period(month_start, month_end)):
            continue
        sources.append(
            PlannedSourceDetail(
                source_id=planned_op.id,
                forecast_source_type=ForecastSourceType.PLANNED_OPERATION,
                description=planned_op.description,
                periodicity=_format_periodicity(planned_op),
                amount=amount,
                iteration_day=planned_op.date_range.start_date.day,
            )
        )
    return tuple(sources)


def _collect_budget_sources(
    budgets: tuple[Budget, ...],
    category: Category,
    month_start: date,
    month_end: date,
) -> tuple[PlannedSourceDetail, ...]:
    """Collect budget sources for a category/month."""
    sources: list[PlannedSourceDetail] = []
    for budget in budgets:
        if budget.category != category:
            continue
        if not (amount := budget.amount_on_period(month_start, month_end)):
            continue
        sources.append(
            PlannedSourceDetail(
                source_id=budget.id,
                forecast_source_type=ForecastSourceType.BUDGET,
                description=budget.description,
                periodicity=_format_budget_periodicity(budget, month_start, month_end),
                amount=amount,
                iteration_day=month_start.day,
            )
        )
    return tuple(sources)


class ForecastService:  # pylint: disable=too-many-public-methods
    """Service for generating and managing forecasts.

    This service handles forecast computation and CRUD operations for
    planned operations and budgets. Link management is orchestrated by
    ApplicationService.
    """

    def __init__(
        self,
        account_provider: AccountInterface,
        repository: RepositoryInterface,
    ) -> None:
        """Initialize the forecast service.

        Args:
            account_provider: Provider for the account to forecast.
            repository: Repository for data persistence.
        """
        self._account_provider = account_provider
        self._repository = repository
        self._forecast: Forecast | None = None
        self._report: AccountAnalysisReport | None = None

    def load_forecast(self) -> Forecast:
        """Load forecast data from the database.

        Returns:
            The loaded Forecast object.
        """
        logger.info("Loading forecast from database")

        planned_operations = tuple(self._repository.get_all_planned_operations())
        budgets = tuple(self._repository.get_all_budgets())

        self._forecast = Forecast(planned_operations, budgets)
        logger.info(
            "Loaded %d planned operations and %d budgets",
            len(planned_operations),
            len(budgets),
        )

        return self._forecast

    def reload_forecast(self) -> Forecast:
        """Force reload forecast data from the database.

        Returns:
            The reloaded Forecast object.
        """
        self._invalidate_cache()
        return self.load_forecast()

    def _invalidate_cache(self) -> None:
        """Invalidate cached forecast and report data."""
        self._forecast = None
        self._report = None

    # Budget CRUD methods

    def get_all_budgets(self) -> tuple[Budget, ...]:
        """Get all budgets from the database."""
        return self._repository.get_all_budgets()

    def get_budget_by_id(self, budget_id: BudgetId) -> Budget:
        """Get a budget by ID."""
        return self._repository.get_budget_by_id(budget_id)

    def add_budget(self, budget: Budget) -> Budget:
        """Add a new budget.

        Args:
            budget: Budget to add (id should be None).

        Returns:
            The newly created budget with its assigned ID.
        """
        budget_id = self._repository.upsert_budget(budget)
        self._invalidate_cache()
        return budget.replace(record_id=budget_id)

    def update_budget(self, budget: Budget) -> Budget:
        """Update an existing budget.

        Args:
            budget: Budget with updated values (id must not be None).

        Returns:
            The updated budget.
        """
        if budget.id is None:
            raise ValueError("Budget must have a valid ID for update")
        self._repository.upsert_budget(budget)
        self._invalidate_cache()
        return budget

    def delete_budget(self, budget_id: BudgetId) -> None:
        """Delete a budget.

        Args:
            budget_id: ID of the budget to delete.
        """
        self._repository.delete_budget(budget_id)
        self._invalidate_cache()

    # Planned Operation CRUD methods

    def get_all_planned_operations(self) -> tuple[PlannedOperation, ...]:
        """Get all planned operations from the database."""
        return self._repository.get_all_planned_operations()

    def get_planned_operation_by_id(
        self, op_id: PlannedOperationId
    ) -> PlannedOperation:
        """Get a planned operation by ID."""
        return self._repository.get_planned_operation_by_id(op_id)

    def add_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Add a new planned operation.

        Args:
            op: Planned operation to add (id should be None).

        Returns:
            The newly created planned operation with its assigned ID.
        """
        op_id = self._repository.upsert_planned_operation(op)
        self._invalidate_cache()
        return op.replace(record_id=op_id)

    def update_planned_operation(self, op: PlannedOperation) -> PlannedOperation:
        """Update an existing planned operation.

        Args:
            op: Planned operation with updated values (id must not be None).

        Returns:
            The updated planned operation.
        """
        if op.id is None:
            raise ValueError("Planned operation must have a valid ID for update")
        self._repository.upsert_planned_operation(op)
        self._invalidate_cache()
        return op

    def delete_planned_operation(self, op_id: PlannedOperationId) -> None:
        """Delete a planned operation.

        Args:
            op_id: ID of the planned operation to delete.
        """
        self._repository.delete_planned_operation(op_id)
        self._invalidate_cache()

    def set_iteration_amount(
        self,
        target_type: LinkType,
        target_id: TargetId,
        iteration_date: IterationDate,
        amount: float,
    ) -> None:
        """Store the amount of one iteration of a planned operation or budget."""
        self._repository.upsert_iteration_amount(
            target_type, target_id, iteration_date, amount
        )
        self._invalidate_cache()

    def delete_iteration_amount(
        self, target_type: LinkType, target_id: TargetId, iteration_date: IterationDate
    ) -> None:
        """Bring back the usual amount for one iteration."""
        self._repository.delete_iteration_amount(target_type, target_id, iteration_date)
        self._invalidate_cache()

    def compute_report(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        operation_links: tuple[OperationLink, ...] = (),
        iteration_resolutions: tuple[IterationResolution, ...] = (),
    ) -> AccountAnalysisReport:
        """Compute the forecast report.

        Args:
            start_date: Start date for the report (default: 4 months ago).
            end_date: End date for the report (default: 12 months from now).
            operation_links: Tuple of operation links to use for actualization.
            iteration_resolutions: The user's decisions on unmatched iterations.

        Returns:
            The computed AccountAnalysisReport.
        """
        forecast = self._forecast or self.load_forecast()

        if start_date is None:
            start_date = date.today() - relativedelta(months=4)
        if end_date is None:
            end_date = date.today() + relativedelta(months=12)

        logger.info("Computing forecast report from %s to %s", start_date, end_date)

        analyzer = AccountAnalyzer(
            self._account_provider.account,
            forecast,
            operation_links,
            iteration_resolutions,
        )
        current = min(date.today(), self._account_provider.account.balance_date)
        self._report = analyzer.compute_report(
            start_date,
            end_date,
            months_start=current.replace(day=1) - relativedelta(months=REVIEWED_MONTHS),
        )

        return self._report

    @property
    def report(self) -> AccountAnalysisReport | None:
        """Get the last computed report."""
        return self._report

    def get_month_window(self) -> tuple[date, date] | None:
        """The first and last month the monthly summaries cover, None before a report."""
        if self._report is None:
            return None
        return self._report.months_start, self._report.end_date.replace(day=1)

    @property
    def margin_threshold(self) -> float:
        """The margin threshold from settings (default 0)."""
        raw = self._repository.get_setting("margin_threshold")
        return float(raw) if raw is not None else 0.0

    @margin_threshold.setter
    def margin_threshold(self, threshold: float) -> None:
        self._repository.set_setting("margin_threshold", str(threshold))

    @property
    def expense_breakdown_threshold(self) -> float:
        """The expense breakdown threshold percentage (default 2%)."""
        raw = self._repository.get_setting("expense_breakdown_threshold")
        return float(raw) if raw is not None else 2.0

    @expense_breakdown_threshold.setter
    def expense_breakdown_threshold(self, threshold: float) -> None:
        self._repository.set_setting("expense_breakdown_threshold", str(threshold))

    def get_balance_evolution_summary(
        self, frequency: str | None = "W"
    ) -> list[tuple[date, float]]:
        """Get balance evolution for display.

        Args:
            frequency: pandas resample rule to downsample the daily series
                (e.g. "W" for weekly). None keeps full daily granularity.

        Returns:
            List of (date, balance) tuples.
        """
        if self._report is None:
            return []

        df = self._report.balance_evolution_per_day
        if frequency is not None:
            df = df.resample(frequency).last()

        return [
            (d.to_pydatetime().date(), float(row["Balance"]))  # type: ignore[attr-defined]
            for d, row in df.iterrows()
            if not pd.isna(row["Balance"])
        ]

    def get_available_margin(self, month: date, threshold: float) -> MarginInfo | None:
        """Compute available margin from a given month onward.

        The margin is the lowest projected balance from the month's start
        onward, minus the user-defined threshold.

        Args:
            month: First day of the selected month.
            threshold: Minimum balance floor (in account currency).

        Returns:
            MarginInfo with margin details, or None if no report is available.
        """
        if self._report is None:
            return None

        df = self._report.balance_evolution_per_day
        month_str = month.strftime("%Y-%m-%d")

        # Filter from month start onward
        future_df = df.loc[df.index >= month_str]
        if future_df.empty:
            return None

        balance_at_start = float(future_df["Balance"].iloc[0])

        # For lowest balance, only consider today onward (past dips are irrelevant)
        today_str = date.today().strftime("%Y-%m-%d")
        from_str = max(month_str, today_str)
        from_today_df = df.loc[df.index >= from_str]
        if from_today_df.empty:
            return None

        balances = from_today_df["Balance"]
        lowest_balance = float(balances.min())
        lowest_idx = cast(pd.Timestamp, balances.idxmin())
        lowest_date = lowest_idx.to_pydatetime().date()

        return MarginInfo(
            available_margin=lowest_balance - threshold,
            balance_at_month_start=balance_at_start,
            lowest_balance=lowest_balance,
            lowest_balance_date=lowest_date,
            threshold=threshold,
        )

    def get_monthly_summary(self) -> list[MonthlySummary]:
        """Get monthly budget summary with link-aware attribution.

        Returns:
            List of monthly summaries with category breakdowns.
        """
        if self._report is None:
            return []

        df = self._report.budget_forecast
        summaries: list[MonthlySummary] = []

        months = sorted({col[0] for col in df.columns})

        for month in months:
            categories: dict[str, CategoryBudget] = {}
            for category in df.index:
                if category == "Total":
                    continue

                planned = _df_value(df, month, category, BudgetColumn.TOTAL_PLANNED)
                actual = _df_value(df, month, category, BudgetColumn.ACTUAL)
                linked_actual = _df_value(
                    df, month, category, BudgetColumn.LINKED_ACTUAL
                )
                projected = _df_value(df, month, category, BudgetColumn.FORECAST)

                if any((planned != 0, actual != 0, projected != 0)):
                    # Determine income vs expense from the first non-zero value.
                    # Priority matters: planned is user-defined (most reliable),
                    # actual may include partial refunds, projected is derived.
                    ref = planned or actual or projected
                    categories[str(category)] = CategoryBudget(
                        planned=planned,
                        actual=actual,
                        linked_actual=linked_actual,
                        forecast=projected,
                        is_income=ref > 0,
                    )
            summaries.append(MonthlySummary(month=month, categories=categories))

        return summaries

    def get_category_statistics(self) -> list[tuple[str, float, float]]:
        """Get category statistics (total, monthly average).

        Returns:
            List of (category, total, monthly_average) tuples.
        """
        if self._report is None:
            return []

        df = self._report.budget_statistics
        return [
            (str(cat), float(row["Total"]), float(row["Monthly average"]))
            for cat, row in df.iterrows()
        ]

    def get_category_detail(
        self,
        category: str,
        month: date,
        operation_links: tuple[OperationLink, ...] = (),
    ) -> CategoryDetail:
        """Get detailed breakdown for a category in a given month.

        Returns planned sources (budgets + planned operations) and attributed
        operations (link-aware) for the category in the given month.

        Args:
            category: Category name.
            month: First day of the month.
            operation_links: Links for link-aware attribution.

        Returns:
            Full category detail for the modal drill-down.
        """
        forecast = self._forecast or self.load_forecast()
        month_start = month.replace(day=1)
        month_end = month_start + relativedelta(months=1) - timedelta(days=1)

        cat = Category(category)
        planned_sources = self._collect_planned_sources(
            forecast, cat, month_start, month_end
        )
        operations = self._collect_attributed_operations(
            forecast, cat, month_start, month_end, operation_links
        )

        total_planned = sum(s["amount"] for s in planned_sources)
        total_actual = sum(op["amount"] for op in operations)

        # Read forecast from the cached report if available
        forecast_value = total_actual
        if self._report is not None:
            forecast_value = _df_value(
                self._report.budget_forecast,
                pd.Timestamp(month_start),
                cat,
                BudgetColumn.FORECAST,
            )
            if forecast_value == 0.0 and total_actual != 0.0:
                forecast_value = total_actual

        ref = total_planned or total_actual or forecast_value
        return CategoryDetail(
            category=cat,
            month=month_start,
            planned_sources=planned_sources,
            operations=operations,
            total_planned=total_planned,
            total_actual=total_actual,
            forecast=forecast_value,
            remaining=forecast_value - total_actual,
            is_income=ref > 0,
        )

    def _collect_planned_sources(
        self,
        forecast: Forecast,
        category: Category,
        month_start: date,
        month_end: date,
    ) -> tuple[PlannedSourceDetail, ...]:
        """Collect planned operation and budget sources for a category/month."""
        op_sources = _collect_operation_sources(
            forecast.operations, category, month_start, month_end
        )
        budget_sources = _collect_budget_sources(
            forecast.budgets, category, month_start, month_end
        )
        sources = sorted(
            (*op_sources, *budget_sources),
            key=lambda s: (s["iteration_day"], s["description"]),
        )
        return tuple(sources)

    def _collect_attributed_operations(
        self,
        forecast: Forecast,
        category: Category,
        month_start: date,
        month_end: date,
        operation_links: tuple[OperationLink, ...],
    ) -> tuple[AttributedOperationDetail, ...]:
        """Collect operations attributed to a category/month (link-aware)."""
        operations_of_account = self._account_provider.account.operations
        op_to_link = _build_link_index(
            operation_links, operations_of_account, forecast.budgets
        )
        target_names = _build_target_name_index(forecast)

        operations: list[AttributedOperationDetail] = []
        for op in operations_of_account:
            if op.category != category:
                continue

            link_entry = op_to_link.get(op.unique_id)
            attributed_month = link_entry[0] if link_entry is not None else None

            if attributed_month is not None and attributed_month != month_start:
                continue
            if attributed_month is None and not (
                month_start <= op.operation_date <= month_end
            ):
                continue

            annotation = (
                _cross_month_annotation(op.operation_date, month_start, month_end)
                if attributed_month is not None
                else ""
            )
            link = _resolve_link_info(link_entry, target_names)

            operations.append(
                AttributedOperationDetail(
                    operation_id=op.unique_id,
                    operation_date=op.operation_date,
                    description=op.description,
                    amount=op.amount,
                    cross_month_annotation=annotation,
                    link_type=link.type,
                    link_target_id=link.target_id,
                    link_target_name=link.target_name,
                )
            )

        operations.sort(key=lambda o: (o["operation_date"], o["description"]))
        return tuple(operations)
