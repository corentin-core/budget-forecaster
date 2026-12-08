"""The web app on a database with no operations, budgets or planned operations."""

from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from budget_forecaster.domain.account.account import Account
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)
from budget_forecaster.web.viewmodels import month_to_date

_BNP_EXPORT = (
    Path(__file__).resolve().parents[2] / "examples" / "data" / "bnp-export-demo.xls"
)


@pytest.fixture(name="demo_db", params=["fresh", "account_only"])
def empty_db_fixture(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Stand in for the demo database with one that holds no data.

    A fresh database has no bank account yet; the other holds one with a
    balance and no operations.
    """
    path = tmp_path_factory.mktemp("empty") / "empty.db"
    with SqliteRepository(path) as repository:
        if request.param == "account_only":
            repository.set_aggregated_account_name("Foyer")
            repository.upsert_account(
                Account(
                    name="bnp",
                    balance=1000.0,
                    currency="EUR",
                    balance_date=date(2026, 7, 1),
                    operations=(),
                )
            )
    return path


@pytest.mark.parametrize(
    "url",
    [
        "/",
        "/month",
        "/operations",
        "/upcoming",
        "/targets",
        "/trends",
        "/trends/gaps",
        "/settings",
    ],
)
def test_page_renders(client: TestClient, url: str) -> None:
    """Every page renders instead of erroring."""
    response = client.get(url)
    assert response.status_code == 200


def test_first_import_fills_the_forecast(client: TestClient, app: FastAPI) -> None:
    """Importing the first statement fills the month view without a restart."""
    assert "Aucune donnée pour ce mois" in client.get("/month").text

    response = client.post(
        "/settings/import",
        files={"file": (_BNP_EXPORT.name, _BNP_EXPORT.read_bytes())},
    )
    assert response.status_code == 200
    assert "Importé" in response.text

    summaries = app.state.app_service.get_monthly_summary()
    assert summaries
    month = month_to_date(summaries[-1]["month"])
    assert "Dont prévu" in client.get(f"/month/{month:%Y-%m}").text
