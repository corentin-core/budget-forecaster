"""Budget and planned-operation management: the /targets list, per-target edit
pages, and the create / update / delete / end / split writes, down to the amount
of one occurrence.

A ``kind`` path segment ("budget" | "planned") selects the target type; both map
to symmetric ApplicationService methods. Every write refreshes the forecast.
"""

import logging
import math
from datetime import date
from typing import NamedTuple
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from budget_forecaster.core.types import LinkType
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.exceptions import BudgetForecasterError
from budget_forecaster.i18n import _
from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.web import forms, linking
from budget_forecaster.web.dependencies import get_app_service, refresh_forecast
from budget_forecaster.web.formatting import sorted_categories
from budget_forecaster.web.linked_history import (
    HISTORY_STEP_MONTHS,
    build_linked_history,
    build_upcoming_occurrences,
    find_occurrence,
)
from budget_forecaster.web.redirects import safe_local_path
from budget_forecaster.web.rendering import render_template
from budget_forecaster.web.viewmodels import (
    OperationSeed,
    SplitSeed,
    Target,
    TargetFormView,
    build_operation_seed,
    build_planned_form_from_operation,
    build_target_form,
    build_target_list,
    can_end_today,
    has_several_occurrences,
    monthly_budget_form,
    target_form_from_submitted,
)

logger = logging.getLogger(__name__)

router = APIRouter()

_PLANNED = "planned"


def _safe_return_to(value: str | None) -> str:
    """Keep redirects inside the app: only same-origin relative paths."""
    return safe_local_path(value, "/targets")


def _require_kind(kind: str) -> None:
    if kind not in ("budget", _PLANNED):
        raise HTTPException(status_code=404)


def _get_target(app: ApplicationService, kind: str, target_id: int) -> Target:
    if kind == _PLANNED:
        return app.get_planned_operation_by_id(target_id)
    return app.get_budget_by_id(target_id)


class TargetFilters(NamedTuple):
    """Parsed /targets query state: which list, and how it's filtered."""

    view: str
    query: str
    category: str
    active_only: bool


def get_target_filters(
    view: str = "budget",
    q: str = "",
    category: str = "",
    active: str = "",
    submitted: str = "",
) -> TargetFilters:
    """Parse the management filters; default to active-only until the form is
    submitted, then honour the checkbox."""
    active_only = (active == "true") if submitted else True
    return TargetFilters(view, q, category, active_only)


def _filter_rows(rows: tuple, filters: TargetFilters) -> tuple:
    """Narrow management rows by search text, category value and active state."""
    needle = filters.query.casefold()
    return tuple(
        r
        for r in rows
        if (not filters.active_only or r.active)
        and (not filters.category or r.category == filters.category)
        and (not needle or needle in r.description.casefold())
    )


@router.get("/targets")
async def targets_list(
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    filters: TargetFilters = Depends(get_target_filters),
) -> Response:
    """Render the management page: budgets or planned operations (one at a time)."""
    budgets, planned = build_target_list(app)
    rows = planned if filters.view == "planned" else budgets
    return render_template(
        request,
        "targets.html",
        active="targets",
        rows=_filter_rows(rows, filters),
        view=filters.view,
        query=filters.query,
        category=filters.category,
        active_only=filters.active_only,
        categories=sorted_categories(),
        currency=app.currency,
    )


def _source_operation(
    app: ApplicationService, operation_id: int
) -> HistoricOperation | None:
    """The operation a form is seeded from, or None when it is not seeded.

    A stale or tampered id is treated as no seed rather than an error: the form
    still works, it just starts empty.
    """
    if operation_id <= 0:
        return None
    try:
        return app.get_operation_by_id(operation_id)
    except BudgetForecasterError:
        logger.warning("No operation %d to seed the form from", operation_id)
        return None


def _submitted_source(
    app: ApplicationService, submitted: dict[str, str]
) -> HistoricOperation | None:
    """The seed operation carried through the form, if any."""
    raw = submitted.get("source_operation_id", "")
    return _source_operation(app, int(raw)) if raw.lstrip("-").isdigit() else None


@router.get("/targets/{kind}/new")
async def new_target(
    kind: str,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    category: str = "OTHER",
    return_to: str = "/targets",
    from_operation: int = 0,
) -> Response:
    """Render the create form, seeded from an operation when one is given.

    A budget given an amount starts as a monthly budget from the current month.
    """
    _require_kind(kind)
    operation = None
    if kind == _PLANNED:
        operation = _source_operation(app, from_operation)
    if operation is None:
        form = build_target_form(kind, None, default_category=category)
        if kind != _PLANNED and _is_amount(
            amount := request.query_params.get("amount", "")
        ):
            form = monthly_budget_form(form, amount, date.today())
        seed = None
    else:
        form = build_planned_form_from_operation(operation)
        seed = build_operation_seed(app, operation)
    return _render_edit(request, app, form, _safe_return_to(return_to), seed=seed)


@router.get("/targets/{kind}/{target_id}")
async def edit_target(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    return_to: str = "/targets",
) -> Response:
    """Render the edit form for an existing budget or planned operation.

    A split date opens the split section with that date and amount filled in.
    """
    _require_kind(kind)
    target = _get_target(app, kind, target_id)
    form = build_target_form(kind, target, default_category="OTHER")
    return _render_edit(request, app, form, _safe_return_to(return_to))


@router.get("/targets/{kind}/{target_id}/history")
async def target_history(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    return_to: str = "/targets",
) -> Response:
    """List what a budget or planned operation counted, month by month, and the
    decisions taken on its occurrences."""
    _require_kind(kind)
    target = _get_target(app, kind, target_id)
    form = build_target_form(kind, target, default_category="OTHER")
    try:
        months = int(request.query_params.get("months", HISTORY_STEP_MONTHS))
    except ValueError:
        months = HISTORY_STEP_MONTHS
    back = _safe_return_to(return_to)
    edit = f"/targets/{kind}/{target_id}"
    here = f"{request.url.path}?{request.url.query}"
    return render_template(
        request,
        "target_history.html",
        active="targets",
        form=form,
        return_to=back,
        # Opened from the edit page, Edit goes back to it rather than stacking
        # a second edit page on top of the first. Otherwise the form comes
        # back here.
        edit_url=(
            back
            if back.split("?")[0] == edit
            else f"{edit}?{urlencode({'return_to': here})}"
        ),
        currency=app.currency,
        upcoming=build_upcoming_occurrences(app, target),
        history=build_linked_history(app, target, months),
        decided=(app.get_iteration_resolutions(target_id) if form.is_planned else ()),
    )


class OccurrenceRef(NamedTuple):
    """One occurrence row of the occurrences page, and the page it sits on."""

    kind: str
    target_id: int
    start: date
    months: int
    return_to: str


def get_occurrence_ref(
    kind: str,
    target_id: int,
    start: date,
    months: int = HISTORY_STEP_MONTHS,
    return_to: str = "/targets",
) -> OccurrenceRef:
    """Read the occurrence a row route acts on from its path and query."""
    _require_kind(kind)
    return OccurrenceRef(kind, target_id, start, months, _safe_return_to(return_to))


def _render_occurrence(
    request: Request,
    app: ApplicationService,
    ref: OccurrenceRef,
    *,
    value: str | None = None,
    error: str | None = None,
) -> Response:
    """Render one occurrence row, or its amount form when value is given."""
    target = _get_target(app, ref.kind, ref.target_id)
    if (occ := find_occurrence(app, target, ref.start)) is None:
        raise HTTPException(status_code=404)
    return render_template(
        request,
        "fragments/occurrence_row.html",
        active="targets",
        form=build_target_form(ref.kind, target, default_category="OTHER"),
        occ=occ,
        currency=app.currency,
        months=ref.months,
        return_to=ref.return_to,
        amount_value=value,
        error=error,
        # The swap must not fold away the budget period the user was in.
        period_open=True,
    )


@router.get("/targets/{kind}/{target_id}/occurrences/{start}")
async def occurrence_row(
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    ref: OccurrenceRef = Depends(get_occurrence_ref),
) -> Response:
    """Return an occurrence row as it stands, used to cancel out of its form."""
    return _render_occurrence(request, app, ref)


@router.get("/targets/{kind}/{target_id}/occurrences/{start}/amount")
async def occurrence_amount_form(
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    ref: OccurrenceRef = Depends(get_occurrence_ref),
) -> Response:
    """Return the in-place form that sets the amount of one occurrence."""
    target = _get_target(app, ref.kind, ref.target_id)
    if not has_several_occurrences(target):
        raise HTTPException(status_code=404)
    value = f"{target.amount_of(ref.start):.2f}".replace(".", ",")
    return _render_occurrence(request, app, ref, value=value)


@router.post("/targets/{kind}/{target_id}/occurrences/{start}/amount")
async def set_occurrence_amount(
    request: Request,
    app: ApplicationService = Depends(get_app_service),
    ref: OccurrenceRef = Depends(get_occurrence_ref),
) -> Response:
    """Give one occurrence its own amount; the usual amount restores it.

    A refused amount answers the form again, with the reason, so the swap keeps
    what the user typed.
    """
    target = _get_target(app, ref.kind, ref.target_id)
    raw = forms.form_to_dict(await request.form()).get("amount", "")
    if not has_several_occurrences(target):
        # A target edited down to one occurrence can only drop its stored amount.
        if ref.start not in target.iteration_amounts:
            raise HTTPException(status_code=404)
        raw = str(target.usual_amount_of(ref.start))
    target_type = (
        LinkType.PLANNED_OPERATION if ref.kind == _PLANNED else LinkType.BUDGET
    )
    try:
        amount = forms.parse_amount(raw, target.currency)
        app.set_iteration_amount(target_type, ref.target_id, ref.start, amount)
    except forms.FormError as exc:
        return _render_occurrence(request, app, ref, value=raw, error=str(exc))
    except ValueError:
        # The one refusal the form can reach: a budget period of the other sign.
        error = (
            _("This occurrence cannot take this amount")
            if ref.kind == _PLANNED
            else _("A period keeps the sign of the budget")
        )
        return _render_occurrence(request, app, ref, value=raw, error=error)
    refresh_forecast(app)
    return _render_occurrence(request, app, ref)


def _is_amount(raw: str) -> bool:
    try:
        return math.isfinite(float(raw))
    except ValueError:
        return False


def _is_date(raw: str) -> bool:
    try:
        date.fromisoformat(raw)
    except ValueError:
        return False
    return True


@router.post("/targets/{kind}")
async def create_target(
    kind: str,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Create a budget or planned operation from the submitted form."""
    _require_kind(kind)
    return await _write(request, app, kind, target_id=None, action="create")


@router.post("/targets/{kind}/{target_id}")
async def update_target(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Update an existing budget or planned operation."""
    _require_kind(kind)
    return await _write(request, app, kind, target_id=target_id, action="update")


@router.post("/targets/{kind}/{target_id}/delete")
async def delete_target(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Delete a budget or planned operation."""
    _require_kind(kind)
    if kind == _PLANNED:
        app.delete_planned_operation(target_id)
    else:
        app.delete_budget(target_id)
    refresh_forecast(app)
    submitted = forms.form_to_dict(await request.form())
    return RedirectResponse(
        url=_safe_return_to(submitted.get("return_to")), status_code=303
    )


@router.post("/targets/{kind}/{target_id}/end")
async def end_target(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Stop a recurring budget or planned operation today, keeping its past.

    A target that cannot end today, such as one already over, is left as it is:
    the request comes from a stale page.
    """
    _require_kind(kind)
    today = date.today()
    if can_end_today(_get_target(app, kind, target_id), today):
        if kind == _PLANNED:
            app.end_planned_operation(target_id, today)
        else:
            app.end_budget(target_id, today)
        refresh_forecast(app)
    submitted = forms.form_to_dict(await request.form())
    return RedirectResponse(
        url=_safe_return_to(submitted.get("return_to")), status_code=303
    )


@router.post("/targets/{kind}/{target_id}/split")
async def split_target(
    kind: str,
    target_id: int,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Split a recurring budget or planned operation at a date."""
    _require_kind(kind)
    submitted = forms.form_to_dict(await request.form())
    try:
        if kind == _PLANNED:
            planned_split = forms.parse_planned_split(submitted, app.currency)
            app.split_planned_operation_at_date(
                target_id,
                planned_split.split_date,
                planned_split.new_amount,
                planned_split.new_period,
            )
        else:
            budget_split = forms.parse_budget_split(submitted, app.currency)
            app.split_budget_at_date(
                target_id,
                budget_split.split_date,
                budget_split.new_amount,
                budget_split.new_period,
                budget_split.new_duration,
            )
    except (forms.FormError, ValueError) as exc:
        form = build_target_form(
            kind, _get_target(app, kind, target_id), default_category="OTHER"
        )
        return _render_edit(
            request,
            app,
            form,
            _safe_return_to(submitted.get("return_to")),
            error=str(exc),
        )
    refresh_forecast(app)
    return RedirectResponse(
        url=_safe_return_to(submitted.get("return_to")), status_code=303
    )


async def _write(
    request: Request,
    app: ApplicationService,
    kind: str,
    *,
    target_id: int | None,
    action: str,
) -> Response:
    """Parse and persist a create/update, or re-render the form on error."""
    submitted = forms.form_to_dict(await request.form())
    is_planned = kind == _PLANNED
    try:
        if is_planned:
            op = forms.parse_planned(submitted, app.currency, target_id)
            if action == "create":
                _link_source(app, submitted, app.add_planned_operation(op))
            else:
                app.update_planned_operation(op)
        else:
            budget = forms.parse_budget(submitted, app.currency, target_id)
            if action == "create":
                app.add_budget(budget)
            else:
                app.update_budget(budget)
    except forms.FormError as exc:
        form = target_form_from_submitted(kind, submitted, target_id)
        operation = _submitted_source(app, submitted) if is_planned else None
        return _render_edit(
            request,
            app,
            form,
            _safe_return_to(submitted.get("return_to")),
            error=str(exc),
            seed=build_operation_seed(app, operation) if operation else None,
        )
    refresh_forecast(app)
    return RedirectResponse(
        url=_safe_return_to(submitted.get("return_to")), status_code=303
    )


def _link_source(
    app: ApplicationService, submitted: dict[str, str], created: PlannedOperation
) -> None:
    """Link the operation the form was seeded from to what it just created.

    The planned operation exists either way: a link that cannot be made is
    logged, not raised back at the user.
    """
    if (operation := _submitted_source(app, submitted)) is None:
        return
    try:
        linking.link_source_operation(app, operation.unique_id, created)
    except BudgetForecasterError:
        logger.warning(
            "Could not link operation %d to new planned operation %s",
            operation.unique_id,
            created.id,
        )


def _split_seed(request: Request, form: TargetFormView) -> SplitSeed | None:
    """The values a split opens with, when the page was asked to open it."""
    split_date = request.query_params.get("split_date", "")
    if not form.can_split or not _is_date(split_date):
        return None
    amount = request.query_params.get("split_amount", "")
    return SplitSeed(split_date, amount if _is_amount(amount) else "")


def _render_edit(
    request: Request,
    app: ApplicationService,
    form: TargetFormView,
    return_to: str,
    *,
    error: str = "",
    seed: OperationSeed | None = None,
) -> Response:
    categories = tuple((cat.name, cat.display_name) for cat in sorted_categories())
    return render_template(
        request,
        "target_edit.html",
        # Seeded from an operation, the user is mid-flow out of Opérations.
        active="operations" if seed else "targets",
        form=form,
        categories=categories,
        return_to=return_to,
        error=error,
        currency=app.currency,
        seed=seed,
        split=_split_seed(request, form),
        status_code=422 if error else 200,
    )
