"""Read-only view models derived from ApplicationService data.

Groups categories and computes consumption for the web month view and home
health from the same database.
"""

from datetime import date, datetime, timedelta
from itertools import islice
from typing import Final, NamedTuple

import pandas as pd
from dateutil.relativedelta import relativedelta

from budget_forecaster.core.date_range import (
    DateRangeInterface,
    RecurringDateRange,
    RecurringDay,
)
from budget_forecaster.core.duration import (
    DurationUnit,
    relativedelta_to_unit,
    unit_to_relativedelta,
)
from budget_forecaster.core.types import Category, LinkType, PlannedOperationId
from budget_forecaster.domain.category.category_catalog import CategoryCatalog
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.operation_range import (
    MONTHS,
    period_takes_month_amounts,
)
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.i18n import _
from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.services.forecast.forecast_service import (
    CategoryBudget,
    ForecastSourceType,
    MarginInfo,
    MonthlySummary,
)
from budget_forecaster.services.forecast.iteration_lifecycle import LATE_HORIZON
from budget_forecaster.services.operation.bank_labels import recognizable_name
from budget_forecaster.services.operation.link_candidates import (
    AmountMatch,
    amount_match,
)
from budget_forecaster.web.forms import month_field
from budget_forecaster.web.linking import (
    OperationCandidate,
    build_candidates,
    build_operation_candidates,
    suggest_operation,
)

Target = Budget | PlannedOperation

_CONSUMPTION_TOLERANCE = 1.01  # 1% over before it counts as over budget


def month_to_date(raw: object) -> date:
    """Normalize a monthly-summary month key to a first-of-month date.

    pandas Timestamp is a datetime subclass, so it takes the datetime branch.
    """
    if isinstance(raw, datetime):
        return raw.date().replace(day=1)
    if isinstance(raw, date):
        return raw.replace(day=1)
    if isinstance(raw, str):
        timestamp = pd.Timestamp(raw)
        return date(timestamp.year, timestamp.month, 1)
    raise TypeError(f"Unsupported month key: {raw!r}")


def add_months(month: date, delta: int) -> date:
    """Return the first of the month delta months away from month."""
    index = month.year * 12 + (month.month - 1) + delta
    return date(index // 12, index % 12 + 1, 1)


class Consumption(NamedTuple):
    """How much of the plan one category used, and what it spent beside it."""

    ratio: float
    """Of which planned / Planned."""

    over: bool
    bad: bool
    unplanned_ratio: float
    """Amount outside the plan, in the plan's direction, over Planned."""

    @property
    def _scale(self) -> float:
        # Past 100% the two segments shrink together, so both stay visible.
        return max(1.0, self.ratio + self.unplanned_ratio)

    @property
    def fill_width(self) -> float:
        """Share of the bar drawn for the planned part, from 0 to 1."""
        return self.ratio / self._scale

    @property
    def unplanned_width(self) -> float:
        """Share of the bar drawn for the part outside the plan, from 0 to 1."""
        return self.unplanned_ratio / self._scale


def consumption(
    actual: float, linked_actual: float, planned: float, *, is_income: bool
) -> Consumption | None:
    """Compute the consumption bar state, or None when nothing is planned."""
    if planned == 0:
        return None
    ratio = abs(linked_actual) / abs(planned)
    over = ratio > _CONSUMPTION_TOLERANCE
    if (planned > 0) != (linked_actual > 0) and linked_actual != 0:
        bad = planned > 0 > linked_actual
    elif is_income:
        # Under-realized income (salary not received yet) is normal, not "bad".
        bad = False
    else:
        bad = over
    # A refund outside the plan lowers spending: only extra spending counts.
    # Income beside the plan is no spending, it draws nothing.
    unplanned = 0.0 if is_income else max(0.0, linked_actual - actual)
    return Consumption(
        ratio=ratio, over=over, bad=bad, unplanned_ratio=unplanned / abs(planned)
    )


class CategoryRow(NamedTuple):
    """One category line in the month view."""

    key: str
    planned: float
    actual: float
    linked_actual: float
    forecast: float
    remaining: float
    is_income: bool
    is_forecasted: bool
    consumption: Consumption | None


class MonthView(NamedTuple):
    """The month review: category rows, totals, navigation and margin."""

    month: date
    prev_month: date | None  # None on the first month the report covers
    next_month: date | None  # None on the last one
    planned_expenses: tuple[CategoryRow, ...]
    planned_income: tuple[CategoryRow, ...]
    unforecasted: tuple[CategoryRow, ...]
    exp_planned: float
    exp_actual: float
    exp_linked_actual: float
    exp_forecast: float
    exp_remaining: float
    inc_planned: float
    inc_actual: float
    inc_linked_actual: float
    inc_forecast: float
    inc_remaining: float
    total_planned: float
    total_actual: float
    total_linked_actual: float
    total_forecast: float
    total_remaining: float
    margin: MarginInfo | None
    show_margin: bool


class MonthHealth(NamedTuple):
    """This-month expense health for the home glance."""

    month: date
    planned: float
    actual: float
    linked_actual: float
    ratio: float | None
    rows: tuple[CategoryRow, ...]


def _row(key: str, data: CategoryBudget) -> CategoryRow:
    return CategoryRow(
        key=key,
        planned=data["planned"],
        actual=data["actual"],
        linked_actual=data["linked_actual"],
        forecast=data["forecast"],
        remaining=data["forecast"] - data["actual"],
        is_income=data["is_income"],
        is_forecasted=data["planned"] != 0,
        consumption=consumption(
            data["actual"],
            data["linked_actual"],
            data["planned"],
            is_income=data["is_income"],
        ),
    )


def _sorted_rows(
    rows: list[CategoryRow], catalog: CategoryCatalog
) -> tuple[CategoryRow, ...]:
    # Expenses before incomes, then alphabetical by name.
    return tuple(sorted(rows, key=lambda r: (r.is_income, catalog.name(r.key))))


def _find_summary(
    summaries: list[MonthlySummary], month: date
) -> MonthlySummary | None:
    for summary in summaries:
        if month_to_date(summary["month"]) == month:
            return summary
    return None


class _SideTotals(NamedTuple):
    planned: float
    actual: float
    linked_actual: float
    forecast: float
    remaining: float


def _side_totals(rows: list[CategoryRow], *, is_income: bool) -> _SideTotals:
    side = [r for r in rows if r.is_income == is_income]
    return _SideTotals(
        planned=sum(r.planned for r in side),
        actual=sum(r.actual for r in side),
        linked_actual=sum(r.linked_actual for r in side),
        forecast=sum(r.forecast for r in side),
        remaining=sum(r.remaining for r in side),
    )


def _neighbour(app: ApplicationService, month: date, delta: int) -> date | None:
    """The month delta months away, None outside the months the report covers."""
    neighbour = add_months(month, delta)
    first, last = app.get_month_window() or (date.min, date.max)
    return neighbour if first <= neighbour <= last else None


def build_month_view(app: ApplicationService, month: date) -> MonthView:
    """Assemble the month review for the given first-of-month date."""
    summary = _find_summary(app.get_monthly_summary(), month)
    categories = summary["categories"] if summary else {}
    rows = [_row(key, data) for key, data in categories.items()]

    forecasted = [r for r in rows if r.is_forecasted]
    catalog = app.category_catalog()
    planned_expenses = _sorted_rows([r for r in forecasted if not r.is_income], catalog)
    planned_income = _sorted_rows([r for r in forecasted if r.is_income], catalog)
    unforecasted = _sorted_rows([r for r in rows if not r.is_forecasted], catalog)

    exp = _side_totals(rows, is_income=False)
    inc = _side_totals(rows, is_income=True)
    total_forecast = exp.forecast + inc.forecast

    show_margin = month >= date.today().replace(day=1)
    margin = app.get_available_margin(month) if show_margin else None

    return MonthView(
        month=month,
        prev_month=_neighbour(app, month, -1),
        next_month=_neighbour(app, month, 1),
        planned_expenses=planned_expenses,
        planned_income=planned_income,
        unforecasted=unforecasted,
        exp_planned=exp.planned,
        exp_actual=exp.actual,
        exp_linked_actual=exp.linked_actual,
        exp_forecast=exp.forecast,
        exp_remaining=exp.remaining,
        inc_planned=inc.planned,
        inc_actual=inc.actual,
        inc_linked_actual=inc.linked_actual,
        inc_forecast=inc.forecast,
        inc_remaining=inc.remaining,
        total_planned=exp.planned + inc.planned,
        total_actual=exp.actual + inc.actual,
        total_linked_actual=exp.linked_actual + inc.linked_actual,
        total_forecast=total_forecast,
        total_remaining=total_forecast - exp.actual - inc.actual,
        margin=margin,
        show_margin=show_margin and margin is not None,
    )


class MonthAmountField(NamedTuple):
    """The field of one calendar month in the yearly profile."""

    name: str
    label: str  # the short translated month name, such as "Janv."
    value: str  # empty when the month keeps the usual amount


def _month_amount_fields(values: dict[int, str]) -> tuple[MonthAmountField, ...]:
    return tuple(
        MonthAmountField(
            name=month_field(month),
            label=_(date(2000, month, 1).strftime("%b")),
            value=values.get(month, ""),
        )
        for month in MONTHS
    )


def _takes_months(recurring: bool, period_value: str, period_unit: str) -> bool:
    """Whether the form opens with the yearly profile shown."""
    try:
        period = unit_to_relativedelta(int(period_value), DurationUnit(period_unit))
    except ValueError:
        return False
    return recurring and period_takes_month_amounts(period)


class TargetFormView(NamedTuple):
    """Edit-form field values for a budget or planned operation."""

    kind: str  # "budget" | "planned"
    is_new: bool
    is_planned: bool
    has_duration: bool  # budgets carry an occurrence duration; planned ops don't
    target_id: int | None
    description: str
    amount: str
    category: str  # Category member name
    start_date: str
    duration_value: str
    duration_unit: str
    recurring: bool
    period_value: str
    period_unit: str
    end_date: str
    can_split: bool
    can_end: bool  # a running recurrence that the End button stops today
    has_occurrences: bool  # several occurrences, each of which can take an amount
    monthly: bool  # a recurrence of one month, whose occurrences read as months
    takes_months: bool  # a monthly recurrence, which takes a yearly profile
    month_amounts: tuple[MonthAmountField, ...]
    keywords: str
    approx_days: str
    approx_ratio: str


def _amount_field(value: float) -> str:
    # Cents kept, trailing zeros dropped: :g would round 12345.67 to 12345.7.
    return f"{float(value):.2f}".rstrip("0").rstrip(".")


def _duration_fields(rd: relativedelta | None) -> tuple[str, str]:
    value, unit = relativedelta_to_unit(rd or relativedelta(months=1))
    return str(value), unit.value


def _end_date_field(range_: DateRangeInterface) -> str:
    if isinstance(range_, (RecurringDateRange, RecurringDay)):
        if range_.last_date != date.max:
            return range_.last_date.strftime("%Y-%m-%d")
    return ""


def has_several_occurrences(target: Target) -> bool:
    """Whether the target has more than one occurrence.

    A one-off is stored as a recurrence ending on its start: it has one.
    """
    return len(list(islice(target.date_range.iterate_over_date_ranges(), 2))) > 1


def can_end_today(target: Target, today: date) -> bool:
    """Whether ending the target on ``today`` stops a running recurrence.

    Its first occurrence must be over by then, or nothing would be left to keep:
    deleting is the action for that. One already over would be extended by
    moving its end to today.
    """
    range_ = target.date_range
    return isinstance(range_, RecurringDateRange) and (
        range_.base_date_range.last_date <= today < range_.last_date
    )


def build_target_form(
    kind: str, target: Target | None, *, default_category: str
) -> TargetFormView:
    """Assemble the edit-form values for a new or existing target."""
    is_new = target is None or target.id is None
    is_planned = kind == "planned"
    recurring_type = RecurringDay if is_planned else RecurringDateRange
    recurring = target is not None and isinstance(target.date_range, recurring_type)

    if target is None:
        duration_value, duration_unit = _duration_fields(None)
        period_value, period_unit = _duration_fields(None)
        return TargetFormView(
            kind=kind,
            is_new=True,
            is_planned=is_planned,
            has_duration=not is_planned,
            target_id=None,
            description="",
            amount="100" if is_planned else "-100",
            category=default_category,
            start_date=date.today().strftime("%Y-%m-%d"),
            duration_value=duration_value,
            duration_unit=duration_unit,
            recurring=False,
            period_value=period_value,
            period_unit=period_unit,
            end_date="",
            can_split=False,
            can_end=False,
            has_occurrences=False,
            monthly=False,
            takes_months=False,
            month_amounts=_month_amount_fields({}),
            keywords="",
            approx_days="5",
            approx_ratio="0.05",
        )

    period = (
        target.date_range.period
        if isinstance(target.date_range, (RecurringDateRange, RecurringDay))
        else None
    )
    period_value, period_unit = _duration_fields(period)
    duration_value, duration_unit = _duration_fields(
        None if is_planned else target.date_range.duration
    )
    keywords, approx_days, approx_ratio = "", "5", "0.05"
    if isinstance(target, PlannedOperation):
        keywords = ", ".join(sorted(target.matcher.description_hints))
        approx_days = str(
            int(target.matcher.approximation_date_range.total_seconds() / 86400)
        )
        approx_ratio = str(target.matcher.approximation_amount_ratio)

    return TargetFormView(
        kind=kind,
        is_new=is_new,
        is_planned=is_planned,
        has_duration=not is_planned,
        target_id=target.id,
        description=target.description,
        amount=_amount_field(target.amount),
        category=target.category,
        start_date=target.date_range.start_date.strftime("%Y-%m-%d"),
        duration_value=duration_value,
        duration_unit=duration_unit,
        recurring=recurring,
        period_value=period_value,
        period_unit=period_unit,
        end_date=_end_date_field(target.date_range),
        can_split=not is_new and recurring,
        can_end=not is_new and can_end_today(target, date.today()),
        has_occurrences=has_several_occurrences(target),
        monthly=period == relativedelta(months=1),
        takes_months=_takes_months(recurring, period_value, period_unit),
        month_amounts=_month_amount_fields(
            {
                month: _amount_field(amount.value)
                for month, amount in target.month_amounts.items()
            }
        ),
        keywords=keywords,
        approx_days=approx_days,
        approx_ratio=approx_ratio,
    )


class SplitSeed(NamedTuple):
    """The values the split section opens with."""

    split_date: str
    amount: str


def monthly_budget_form(
    form: TargetFormView, amount: str, today: date, catalog: CategoryCatalog
) -> TargetFormView:
    """A new budget form turned into a monthly budget of amount from this month."""
    return form._replace(
        description=catalog.name(form.category) if form.category in catalog else "",
        amount=amount,
        start_date=today.replace(day=1).isoformat(),
        recurring=True,
        takes_months=True,
    )


class DuplicateHint(NamedTuple):
    """An existing planned operation that may already be this payment."""

    target_id: int
    description: str
    amount: float
    period_label: str
    already_counts: bool
    """The operation is linked to it, so a second entry would double-count it."""


class OperationSeed(NamedTuple):
    """What the create form knows about the operation it was seeded from."""

    operation_id: int
    label: str
    """The raw bank label, kept visible under the name derived from it."""

    duplicate: DuplicateHint | None
    late_occurrences: bool
    """The start date is far enough back to make occurrences show up overdue."""

    uncategorized: bool


_DUPLICATE_MIN_SCORE: Final = 60.0
"""The "good match, review recommended" band of the documented score scale."""


def build_planned_form_from_operation(operation: HistoricOperation) -> TargetFormView:
    """Seed the planned-operation create form from an operation.

    Monthly from the operation's own date, and named after the one word of its
    label that identifies who was paid.
    """
    name = recognizable_name(operation.description)
    duration_value, duration_unit = _duration_fields(None)
    period_value, period_unit = _duration_fields(None)
    return TargetFormView(
        kind="planned",
        is_new=True,
        is_planned=True,
        has_duration=False,
        target_id=None,
        description=name or operation.description,
        amount=_amount_field(float(operation.amount)),
        category=operation.category,
        start_date=operation.operation_date.strftime("%Y-%m-%d"),
        duration_value=duration_value,
        duration_unit=duration_unit,
        recurring=True,
        period_value=period_value,
        period_unit=period_unit,
        end_date="",
        can_split=False,
        can_end=False,
        has_occurrences=False,
        monthly=False,
        takes_months=True,
        month_amounts=_month_amount_fields({}),
        keywords=name,
        approx_days="5",
        approx_ratio="0.05",
    )


def build_operation_seed(
    app: ApplicationService, operation: HistoricOperation
) -> OperationSeed:
    """Assemble the hints shown around a form seeded from this operation."""
    return OperationSeed(
        operation_id=operation.unique_id,
        label=operation.description,
        duplicate=_duplicate_hint(app, operation),
        late_occurrences=operation.operation_date < date.today() - LATE_HORIZON,
        uncategorized=operation.category == Category.UNCATEGORIZED,
    )


def _duplicate_hint(
    app: ApplicationService, operation: HistoricOperation
) -> DuplicateHint | None:
    """Name the planned operation that may already cover this payment.

    A high score is not enough on its own: 70 of it goes to an amount and a date
    that any purchase near a monthly occurrence collects by coincidence. So the
    category has to agree too, and the amount to be within the tolerance of the
    occurrence the payment falls on.
    """
    link = app.get_link_for_operation(operation.unique_id)
    for candidate in build_candidates(app, operation, "planned"):
        if candidate.score < _DUPLICATE_MIN_SCORE:
            return None
        if candidate.category_key != operation.category:
            continue
        target = app.get_planned_operation_by_id(candidate.target_id)
        paid = target.date_range.current_date_range(
            operation.operation_date,
            approx_before=target.matcher.approximation_date_range,
            approx_after=target.matcher.approximation_date_range,
        )
        if (
            amount_match(
                operation,
                target,
                iteration_date=paid.start_date if paid is not None else None,
            )
            is AmountMatch.OFF
        ):
            continue
        return DuplicateHint(
            target_id=candidate.target_id,
            description=candidate.description,
            amount=candidate.amount,
            period_label=_period_label(target.date_range),
            already_counts=link is not None
            and link.target_type is LinkType.PLANNED_OPERATION
            and link.target_id == candidate.target_id,
        )
    return None


def target_form_from_submitted(
    kind: str, submitted: dict[str, str], target_id: int | None
) -> TargetFormView:
    """Rebuild the form view from raw submitted values, so a validation error
    re-renders with what the user typed rather than the stored target."""
    get = submitted.get
    return TargetFormView(
        kind=kind,
        is_new=target_id is None,
        is_planned=kind == "planned",
        has_duration=kind != "planned",
        target_id=target_id,
        description=get("description", ""),
        amount=get("amount", ""),
        category=get("category", ""),
        start_date=get("start_date", ""),
        duration_value=get("duration_value", "1"),
        duration_unit=get("duration_unit", "months"),
        recurring=get("recurring") == "yes",
        period_value=get("period_value", "1"),
        period_unit=get("period_unit", "months"),
        end_date=get("end_date", ""),
        can_split=False,
        can_end=False,
        has_occurrences=False,
        monthly=False,
        takes_months=_takes_months(
            get("recurring") == "yes",
            get("period_value", "1"),
            get("period_unit", "months"),
        ),
        month_amounts=_month_amount_fields(
            {month: get(month_field(month), "") for month in MONTHS}
        ),
        keywords=get("keywords", ""),
        approx_days=get("approx_days", "5"),
        approx_ratio=get("approx_ratio", "0.05"),
    )


class TargetRow(NamedTuple):
    """One line in the /targets management list."""

    kind: str  # "budget" | "planned"
    id: int
    description: str
    amount: float
    category: str
    period_label: str
    range_label: str
    active: bool  # still running (not fully in the past)


def _period_label(range_: DateRangeInterface) -> str:
    if not isinstance(range_, (RecurringDateRange, RecurringDay)):
        return _("one-off")
    value, unit = relativedelta_to_unit(range_.period)
    unit_word = {
        DurationUnit.DAYS: _("days"),
        DurationUnit.WEEKS: _("weeks"),
        DurationUnit.MONTHS: _("months"),
        DurationUnit.YEARS: _("years"),
    }[unit]
    return f"{value} {unit_word}"


def _range_label(range_: DateRangeInterface) -> str:
    if not isinstance(range_, (RecurringDateRange, RecurringDay)):
        return range_.start_date.strftime("%d/%m/%Y")
    start = range_.start_date.strftime("%m/%Y")
    if range_.last_date == date.max:
        return _("since {}").format(start)
    return f"{start} → {range_.last_date.strftime('%m/%Y')}"


def _is_active(range_: DateRangeInterface, today: date) -> bool:
    """Whether the target still has something ahead of it.

    A target ending today after starting earlier is over, as the End button
    leaves it; one starting today is not.
    """
    return range_.last_date > today or range_.start_date >= today


def _target_row(kind: str, target: Target) -> TargetRow:
    return TargetRow(
        kind=kind,
        id=target.id or 0,
        description=target.description,
        amount=float(target.amount),
        category=target.category,
        period_label=_period_label(target.date_range),
        range_label=_range_label(target.date_range),
        active=_is_active(target.date_range, date.today()),
    )


def build_target_list(
    app: ApplicationService,
) -> tuple[tuple[TargetRow, ...], tuple[TargetRow, ...]]:
    """Return (budgets, planned operations) as management-list rows."""
    budgets = tuple(_target_row("budget", b) for b in app.get_all_budgets())
    planned = tuple(_target_row("planned", p) for p in app.get_all_planned_operations())
    return budgets, planned


class SourceRow(NamedTuple):
    """A planned source (budget or planned op) inside a category drill-down."""

    kind: str  # "budget" | "planned"
    source_id: int | None
    description: str
    amount: float
    periodicity: str


class AttributedOpRow(NamedTuple):
    """An operation attributed to a category inside the drill-down."""

    operation_id: int
    operation_date: date
    description: str
    amount: float
    link_target_kind: str  # "budget" | "planned", empty when unlinked
    link_target_id: int
    link_target_name: str
    cross_month_annotation: str


class CategoryDetailView(NamedTuple):
    """The Mois drill-down: a category's planned sources + attributed operations."""

    category: str  # Category value, as used in the URL
    category_key: str  # Category key, for prefilling the add form
    month: date
    sources: tuple[SourceRow, ...]
    operations: tuple[AttributedOpRow, ...]
    total_planned: float
    total_actual: float


def _target_url_kind(link_type: str) -> str:
    """Translate a link type into the segment the target pages use."""
    if not link_type:
        return ""
    return "budget" if link_type == LinkType.BUDGET.value else "planned"


def build_category_detail(
    app: ApplicationService, category: str, month: date
) -> CategoryDetailView:
    """Assemble the drill-down for one category in one month."""
    detail = app.get_category_detail(category, month)
    category_key = detail["category"]
    sources = tuple(
        SourceRow(
            kind=(
                "planned"
                if s["forecast_source_type"] is ForecastSourceType.PLANNED_OPERATION
                else "budget"
            ),
            source_id=s["source_id"],
            description=s["description"],
            amount=s["amount"],
            periodicity=s["periodicity"],
        )
        for s in detail["planned_sources"]
    )
    operations = tuple(
        AttributedOpRow(
            operation_id=op["operation_id"],
            operation_date=op["operation_date"],
            description=op["description"],
            amount=op["amount"],
            link_target_kind=_target_url_kind(op["link_type"]),
            link_target_id=op["link_target_id"],
            link_target_name=op["link_target_name"],
            cross_month_annotation=op["cross_month_annotation"],
        )
        for op in detail["operations"]
    )
    return CategoryDetailView(
        category=category,
        category_key=category_key,
        month=month,
        sources=sources,
        operations=operations,
        total_planned=detail["total_planned"],
        total_actual=detail["total_actual"],
    )


def build_month_health(app: ApplicationService, month: date) -> MonthHealth | None:
    """Summarize this month's expense consumption for the home glance."""
    if (summary := _find_summary(app.get_monthly_summary(), month)) is None:
        return None
    rows = [_row(key, data) for key, data in summary["categories"].items()]
    expenses = [r for r in rows if not r.is_income and r.is_forecasted]
    planned = sum(r.planned for r in expenses)
    actual = sum(r.actual for r in expenses)
    linked_actual = sum(r.linked_actual for r in expenses)
    ratio = abs(linked_actual) / abs(planned) if planned else None
    # Heaviest budgets first, so the home glance surfaces what matters.
    by_weight = tuple(sorted(expenses, key=lambda r: abs(r.planned), reverse=True))
    return MonthHealth(
        month=month,
        planned=planned,
        actual=actual,
        linked_actual=linked_actual,
        ratio=ratio,
        rows=by_weight,
    )


def margin_status(margin: MarginInfo | None) -> str | None:
    """Colour bucket for the available margin: bad below the threshold, warn when
    the buffer is thin, good otherwise."""
    if margin is None:
        return None
    if margin["available_margin"] < 0:
        return "bad"
    if margin["available_margin"] < margin["threshold"]:
        return "warn"
    return "good"


class OverdueRow(NamedTuple):
    """One row of the Accueil overdue card."""

    planned_operation_id: PlannedOperationId
    iteration_date: date
    description: str
    amount: float
    currency: str
    days_overdue: int
    counted_on: date | None
    """When the forecast still counts the amount; None when it no longer does."""

    postponed_to: date | None
    """The date the user had chosen, when it passed with nothing matching it."""

    next_iteration: date | None
    """The operation's next own iteration, offered as the postponement default."""

    earliest_postpone: date
    """The floor of the date field: forward of the iteration, and of today."""

    suggestion: OperationCandidate | None = None
    """The operation that most likely paid it, offered for a one-tap link."""


class OverdueCard(NamedTuple):
    """The overdue card's state, including why it may refuse to act."""

    rows: tuple[OverdueRow, ...]
    sync_broken: bool
    """A sync failed, so operations are probably missing: no decision offered."""

    tomorrow: date


def _next_own_iteration(op: PlannedOperation, after: date) -> date | None:
    """The operation's first iteration strictly after the given date.

    Offered as the postponement default, so it has to be ahead of today: an
    occurrence that has already passed would be late again at once.
    """
    next_range = op.date_range.next_date_range(after)
    while next_range is not None and op.is_zero_iteration(next_range.start_date):
        next_range = op.date_range.next_date_range(next_range.start_date)
    return next_range.start_date if next_range is not None else None


def build_overdue_card(
    app: ApplicationService, *, sync_broken: bool = False
) -> OverdueCard:
    """Build the overdue card: what awaits a decision, and whether to offer any.

    A failed sync means operations are probably missing, so the card states that
    and offers no decision rather than inviting the user to forget a payment that
    did happen. Linking and editing the series survive it. An old balance date is
    not enough to refuse: someone who imports their statements by hand always has
    one.

    Args:
        app: The application service.
        sync_broken: True when a sync alert is showing.
    """
    balance_date = app.balance_date
    today = date.today()
    operations = {
        op.id: op for op in app.get_all_planned_operations() if op.id is not None
    }
    rows: list[OverdueRow] = []
    for overdue in app.get_overdue_iterations():
        op = operations[overdue.planned_operation_id]
        rows.append(
            OverdueRow(
                planned_operation_id=overdue.planned_operation_id,
                iteration_date=overdue.iteration_date,
                description=overdue.description,
                amount=overdue.amount,
                currency=overdue.currency,
                days_overdue=overdue.days_overdue,
                counted_on=overdue.counted_on,
                postponed_to=overdue.postponed_to,
                next_iteration=_next_own_iteration(op, max(balance_date, today)),
                earliest_postpone=max(overdue.iteration_date, today)
                + timedelta(days=1),
                suggestion=suggest_operation(
                    build_operation_candidates(app, op, overdue.iteration_date),
                    overdue.iteration_date,
                ),
            )
        )
    return OverdueCard(
        rows=tuple(rows),
        sync_broken=sync_broken,
        tomorrow=today + timedelta(days=1),
    )
