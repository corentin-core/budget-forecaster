"""The yearly profile on the edit form and on the occurrences page."""

import re
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from fastapi import FastAPI
from fastapi.testclient import TestClient

# The demo rent: -950 EUR, monthly on the 5th.
_RENT = "/targets/planned/2"


def _start(app: FastAPI) -> date:
    """A start date the upcoming card lists."""
    balance_date: date = app.state.app_service.balance_date
    return balance_date + timedelta(days=10)


def _canteen_form(start: date, **fields: str) -> dict[str, str]:
    return {
        "description": "Canteen",
        "amount": "-60",
        "category": "CHILDCARE",
        "start_date": start.isoformat(),
        "recurring": "yes",
        "period_value": "1",
        "period_unit": "months",
        "end_date": "",
        "return_to": "/targets",
        **fields,
    }


def _create_canteen(client: TestClient, start: date, **fields: str) -> str:
    response = client.post(
        "/targets/planned", data=_canteen_form(start, **fields), follow_redirects=False
    )
    assert response.status_code == 303
    page = client.get("/targets?view=planned&submitted=1").text
    found = re.search(r"/targets/planned/(\d+)\?return_to[^>]*>\s*Canteen", page)
    assert found, "the canteen should be listed"
    return f"/targets/planned/{found.group(1)}"


def _profile_tag(html: str) -> str:
    start = html.index('<details class="advanced month-profile"')
    return html[start : html.index(">", start)]


def _month_values(html: str) -> dict[int, str]:
    return {
        int(month): value
        for month, value in re.findall(
            r'name="month_(\d+)" step="0.01"\s+value="([^"]*)"', html
        )
    }


def _row(html: str, day: date) -> str:
    start = html.index(f'<li id="occ-{day.isoformat()}"')
    return html[start : html.index("</li>", start)]


class TestEditForm:
    """The form offers one field per month for a recurrence of a month or less."""

    def test_monthly_target_shows_twelve_empty_months(self, client: TestClient) -> None:
        """The rent has no profile: twelve empty months, placeholders at -950."""
        html = client.get(_RENT).text

        assert "Montant selon le mois" in html
        assert "hidden" not in _profile_tag(html)
        assert _month_values(html) == {month: "" for month in range(1, 13)}
        assert html.count('placeholder="-950"') == 12

    def test_saved_profile_comes_back(self, client: TestClient, app: FastAPI) -> None:
        """The months that differ from -60 are kept, open on the form."""
        url = _create_canteen(
            client, _start(app), month_7="0", month_12="-40", month_5="-60"
        )

        html = client.get(url).text

        assert _month_values(html) == {
            month: {7: "0", 12: "-40"}.get(month, "") for month in range(1, 13)
        }
        assert " open" in _profile_tag(html)

    def test_quarterly_target_keeps_no_profile(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """Billed every three months, the canteen ignores the month fields."""
        url = _create_canteen(client, _start(app), period_value="3", month_7="0")

        html = client.get(url).text

        assert "hidden" in _profile_tag(html)
        assert _month_values(html)[7] == ""

    def test_budget_month_of_the_other_sign_is_refused(
        self, client: TestClient
    ) -> None:
        """A refund month on a spending budget re-renders the form with the reason."""
        response = client.post(
            "/targets/budget",
            data={
                **_canteen_form(date(2026, 1, 1), month_12="50"),
                "category": "GROCERIES",
                "duration_value": "1",
                "duration_unit": "months",
            },
            follow_redirects=False,
        )

        assert response.status_code == 422
        assert "Un mois garde le signe du budget" in response.text
        assert _month_values(response.text)[12] == "50"


class TestOccurrences:
    """Each occurrence reads its month's amount as its usual one."""

    def test_zero_month_reads_nothing(self, client: TestClient, app: FastAPI) -> None:
        """The month off says so, without an "instead of"."""
        start = _start(app)
        off = start + relativedelta(months=1)
        url = _create_canteen(client, start, **{f"month_{off.month}": "0"})

        row = _row(client.get(f"{url}/history").text, off)

        assert "Rien ce mois-ci" in row
        assert "au lieu de" not in row

    def test_own_amount_restores_to_the_month(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """-55 on a 40 EUR month reads "instead of -40", and -40 restores it."""
        start = _start(app)
        light = start + relativedelta(months=1)
        url = _create_canteen(client, start, **{f"month_{light.month}": "-40"})

        changed = client.post(
            f"{url}/occurrences/{light.isoformat()}/amount", data={"amount": "-55"}
        ).text
        restored = client.post(
            f"{url}/occurrences/{light.isoformat()}/amount", data={"amount": "-40"}
        ).text

        assert "au lieu de -40,00" in changed
        assert "au lieu de" not in restored
