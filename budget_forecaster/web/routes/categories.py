"""Categories page of the settings: create, rename and delete categories."""

from collections import Counter
from typing import NamedTuple

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response

from budget_forecaster.core.types import Category
from budget_forecaster.exceptions import CategoryError
from budget_forecaster.i18n import _
from budget_forecaster.services.application_service import ApplicationService
from budget_forecaster.web.dependencies import get_app_service, refresh_forecast
from budget_forecaster.web.formatting import sorted_categories
from budget_forecaster.web.rendering import render_template

router = APIRouter()

_LIST_URL = "/settings/categories"


class CategoryUsage(NamedTuple):
    """What is filed under one category, all of which moves when it is deleted."""

    operations: int
    planned: int
    budgets: int


class CategoryRow(NamedTuple):
    """One line of the categories page."""

    key: Category
    operations: int
    editable: bool


def _usages(app: ApplicationService) -> dict[Category, CategoryUsage]:
    operations = Counter(op.category for op in app.operations)
    planned = Counter(op.category for op in app.get_all_planned_operations())
    budgets = Counter(budget.category for budget in app.get_all_budgets())
    return {
        category: CategoryUsage(
            operations[category], planned[category], budgets[category]
        )
        for category in operations.keys() | planned.keys() | budgets.keys()
    }


def _usage_sentence(usage: CategoryUsage) -> str:
    """What a deletion moves, in words, or that it moves nothing."""
    parts = [
        (one if count == 1 else many).format(count=count)
        for count, one, many in (
            (usage.operations, _("{count} operation"), _("{count} operations")),
            (
                usage.planned,
                _("{count} planned operation"),
                _("{count} planned operations"),
            ),
            (usage.budgets, _("{count} budget"), _("{count} budgets")),
        )
        if count
    ]
    if not parts:
        return _("Nothing is filed under this category.")
    items = (
        parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + _(" and ") + parts[-1]
    )
    return _("{items} move to the category you pick.").format(items=items)


def _render_list(
    request: Request,
    app: ApplicationService,
    *,
    error: str = "",
    name: str = "",
    status_code: int = 200,
) -> Response:
    catalog = app.category_catalog()
    usages = _usages(app)
    rows = tuple(
        CategoryRow(
            key=category,
            operations=usages.get(category, CategoryUsage(0, 0, 0)).operations,
            editable=category != Category.UNCATEGORIZED,
        )
        for category in sorted_categories(catalog)
    )
    return render_template(
        request,
        "categories.html",
        active="settings",
        rows=rows,
        error=error,
        label=name,
        status_code=status_code,
    )


def _render_edit(
    request: Request,
    app: ApplicationService,
    category: Category,
    *,
    error: str = "",
    name: str | None = None,
    status_code: int = 200,
) -> Response:
    catalog = app.category_catalog()
    usage = _usages(app).get(category, CategoryUsage(0, 0, 0))
    return render_template(
        request,
        "category_edit.html",
        active="settings",
        category=category,
        label=catalog.name(category) if name is None else name,
        usage=_usage_sentence(usage),
        replacements=tuple(c for c in sorted_categories(catalog) if c != category),
        error=error,
        status_code=status_code,
    )


def _not_found(request: Request) -> Response:
    return render_template(request, "not_found.html", active="", status_code=404)


@router.get(_LIST_URL)
async def categories(
    request: Request, app: ApplicationService = Depends(get_app_service)
) -> Response:
    """List the categories, with the form that creates one."""
    return _render_list(request, app)


@router.post(_LIST_URL)
async def create_category(
    request: Request, app: ApplicationService = Depends(get_app_service)
) -> Response:
    """Create a category from the name typed on the list page."""
    name = str((await request.form()).get("name", ""))
    try:
        app.create_category(name)
    except CategoryError as exc:
        return _render_list(request, app, error=str(exc), name=name, status_code=400)
    return RedirectResponse(url=_LIST_URL, status_code=303)


@router.get(_LIST_URL + "/{key}")
async def edit_category(
    key: str, request: Request, app: ApplicationService = Depends(get_app_service)
) -> Response:
    """The page that renames or deletes one category."""
    category = Category(key)
    if category not in app.category_catalog() or category == Category.UNCATEGORIZED:
        return _not_found(request)
    return _render_edit(request, app, category)


@router.post(_LIST_URL + "/{key}/rename")
async def rename_category(
    key: str, request: Request, app: ApplicationService = Depends(get_app_service)
) -> Response:
    """Give a category the name typed on its page."""
    name = str((await request.form()).get("name", ""))
    category = Category(key)
    try:
        app.rename_category(category, name)
    except CategoryError as exc:
        if category not in app.category_catalog():
            return _not_found(request)
        return _render_edit(
            request, app, category, error=str(exc), name=name, status_code=400
        )
    return RedirectResponse(url=_LIST_URL, status_code=303)


@router.post(_LIST_URL + "/{key}/delete")
async def delete_category(
    key: str, request: Request, app: ApplicationService = Depends(get_app_service)
) -> Response:
    """Delete a category, moving what is filed under it to the one picked."""
    replacement = Category(str((await request.form()).get("replacement", "")))
    category = Category(key)
    try:
        app.delete_category(category, replacement)
    except CategoryError as exc:
        if category not in app.category_catalog():
            return _not_found(request)
        return _render_edit(request, app, category, error=str(exc), status_code=400)
    refresh_forecast(app)
    return RedirectResponse(url=_LIST_URL, status_code=303)
