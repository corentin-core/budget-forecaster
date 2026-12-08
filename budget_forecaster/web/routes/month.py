"""Mois: per-category planned vs actual for one month, switchable via the URL."""

from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response

from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.web.dependencies import get_app_service
from budget_forecaster.web.rendering import render_template
from budget_forecaster.web.viewmodels import build_category_detail, build_month_view

router = APIRouter()


def _parse_month(value: str) -> date | None:
    try:
        year, month = value.split("-")
        return date(int(year), int(month), 1)
    except (ValueError, TypeError):
        return None


@router.get("/month")
def current_month() -> Response:
    """Redirect to the current month."""
    today = date.today()
    return RedirectResponse(url=f"/month/{today:%Y-%m}", status_code=307)


@router.get("/month/{month}")
async def month_view(
    month: str,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Render the month review for a yyyy-mm path segment."""
    if (parsed := _parse_month(month)) is None:
        return RedirectResponse(url="/month", status_code=307)
    if (window := app.get_month_window()) is not None:
        first, last = window
        if (nearest := min(max(parsed, first), last)) != parsed:
            # The query keeps the drill-down a return_to link asked to reopen.
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(
                url=f"/month/{nearest:%Y-%m}{query}", status_code=307
            )
    return render_template(
        request,
        "month.html",
        active="month",
        view=build_month_view(app, parsed),
        currency=app.currency,
    )


@router.get("/month/{month}/{category}")
async def category_detail(
    month: str,
    category: str,
    request: Request,
    app: ApplicationService = Depends(get_app_service),
) -> Response:
    """Render the category drill-down (an HTMX fragment expanded under a row)."""
    if (parsed := _parse_month(month)) is None:
        return RedirectResponse(url="/month", status_code=307)
    return render_template(
        request,
        "fragments/category_detail.html",
        active="month",
        detail=build_category_detail(app, category, parsed),
        currency=app.currency,
    )
