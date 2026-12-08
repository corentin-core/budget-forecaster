"""Tests for the occurrences page: upcoming rows and the amount of one occurrence."""

import re
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from fastapi import FastAPI
from fastapi.testclient import TestClient

from budget_forecaster.web.formatting import format_signed_eur

# The demo rent: -950 EUR, monthly on the 5th.
_RENT = "/targets/planned/2"
_GROCERIES = "/targets/budget/1"


def _card(html: str, card_id: str) -> str:
    start = html.index(f'id="{card_id}"')
    return html[start : html.index("</section>", start)]


def _row(html: str, day: str) -> str:
    start = html.index(f'<li id="occ-{day}"')
    return html[start : html.index("</li>", start)]


def _days(card: str) -> list[str]:
    return re.findall(r'<li id="occ-([\d-]+)"', card)


def _planned_url(client: TestClient, description: str) -> str:
    page = client.get("/targets?view=planned&submitted=1").text
    found = re.search(rf"/targets/planned/(\d+)\?return_to[^>]*>\s*{description}", page)
    assert found, f"planned operation {description!r} should be listed"
    return f"/targets/planned/{found.group(1)}"


def _gym_form(start: date, period_unit: str, end: date | None) -> dict[str, str]:
    return {
        "description": "Gym",
        "amount": "-30",
        "category": "other",
        "start_date": start.isoformat(),
        "recurring": "yes",
        "period_value": "1",
        "period_unit": period_unit,
        "end_date": end.isoformat() if end else "",
        "return_to": "/targets",
    }


def _start(app: FastAPI) -> date:
    """A start date the upcoming card lists."""
    balance_date: date = app.state.app_service.balance_date
    return balance_date + timedelta(days=10)


def _set_amount(client: TestClient, target: str, day: str, amount: str) -> str:
    response = client.post(
        f"{target}/occurrences/{day}/amount", data={"amount": amount}
    )
    assert response.status_code == 200
    return response.text


class TestPage:
    """The upcoming occurrences come first, then the past ones."""

    def test_page_lists_twelve_upcoming_rows(self, client: TestClient) -> None:
        """The upcoming card lists the next twelve, each with its amount."""
        html = client.get(f"{_RENT}/history").text
        upcoming = _card(html, "upcoming")

        assert "<title>Rent — Occurrences" in html
        assert "<h2>À venir</h2>" in upcoming
        assert "<h2>Passées</h2>" in _card(html, "linked")
        assert len(_days(upcoming)) == 12
        assert upcoming.count("Montant…") == 12
        assert upcoming.count(format_signed_eur(-950.0)) == 12
        assert not set(_days(upcoming)) & set(_days(_card(html, "linked")))

    def test_budget_period_offers_the_amount_inside_it(
        self, client: TestClient
    ) -> None:
        """A past budget period keeps its action inside its details."""
        past = _card(client.get(f"{_GROCERIES}/history").text, "linked")
        period = past[past.index("<details") : past.index("</details>")]

        assert "Montant…" in period

    def test_one_off_target_has_no_amount_action(self, client: TestClient) -> None:
        """A target with a single occurrence has no occurrence to set apart."""
        client.post(
            "/targets/budget",
            data={
                "description": "One-off",
                "amount": "-300",
                "category": "groceries",
                "start_date": "2026-01-01",
                "duration_value": "1",
                "duration_unit": "months",
                "recurring": "",
                "return_to": "/targets",
            },
            follow_redirects=False,
        )
        page = client.get("/targets?submitted=1").text
        found = re.search(r"/targets/budget/(\d+)\?return_to[^>]*>\s*One-off", page)
        assert found, "the one-off budget should be listed"

        html = client.get(f"/targets/budget/{found.group(1)}/history").text
        assert "Montant…" not in html

    def test_recurrence_of_one_occurrence_has_no_amount_action(
        self, client: TestClient
    ) -> None:
        """A one-off stored as a recurrence ending on its start has one occurrence."""
        target = _planned_url(client, "Apartment security deposit")
        html = client.get(f"{target}/history").text
        assert 'id="occ-' in html
        assert "Montant…" not in html

    def test_accueil_links_to_the_occurrence(self, client: TestClient) -> None:
        """An upcoming payment on Accueil opens its row on the occurrences page."""
        home = client.get("/").text
        found = re.search(
            r'href="(/targets/planned/\d+/history)\?return_to=/#occ-([\d-]+)"', home
        )
        assert found, "Accueil should link to an occurrence"
        page, day = found.groups()

        assert f'<li id="occ-{day}"' in client.get(f"{page}?return_to=/").text


class TestAmount:
    """Montant… sets the amount of one occurrence; Rétablir brings it back."""

    def test_form_prefills_the_current_amount(self, client: TestClient) -> None:
        """The form opens on the occurrence's amount, written the French way."""
        day = _days(_card(client.get(f"{_RENT}/history").text, "upcoming"))[0]
        form = client.get(f"{_RENT}/occurrences/{day}/amount").text

        assert 'inputmode="decimal"' in form
        assert 'value="-950,00"' in form
        assert "Montant du" in form
        assert f'hx-get="{_RENT}/occurrences/{day}?' in form

    def test_sets_and_restores_an_amount(self, client: TestClient) -> None:
        """A French amount is kept, and Rétablir posts the usual one back."""
        day = _days(_card(client.get(f"{_RENT}/history").text, "upcoming"))[1]

        row = _set_amount(client, _RENT, day, "-1 000,50")
        assert f'<li id="occ-{day}"' in row
        assert format_signed_eur(-1000.5) in row
        assert f"au lieu de {format_signed_eur(-950.0)}" in row
        restore = re.search(r'hx-vals=\'\{"amount": "([^"]+)"\}\'', row)
        assert restore, "a changed occurrence should offer Rétablir"
        assert "Rétablir" in row

        row = _set_amount(client, _RENT, day, restore.group(1))
        assert "au lieu de" not in row
        assert "Rétablir" not in row
        page = client.get(f"{_RENT}/history").text
        assert "au lieu de" not in _row(page, day)

    def test_zero_reads_nothing_this_month(self, client: TestClient) -> None:
        """A zero occurrence stays listed, so it can be restored."""
        day = _days(_card(client.get(f"{_RENT}/history").text, "upcoming"))[2]
        _set_amount(client, _RENT, day, "0")

        row = _row(client.get(f"{_RENT}/history").text, day)
        assert "Rien ce mois-ci" in row
        assert "Rétablir" in row

    def test_zero_past_occurrence_is_no_longer_unlinked(
        self, client: TestClient
    ) -> None:
        """A late occurrence set to zero no longer asks for a payment."""
        late = re.findall(r"/overdue/(\d+)/([\d-]+)/link", client.get("/").text)
        recurring = [
            (op_id, day)
            for op_id, day in late
            if "Montant…" in client.get(f"/targets/planned/{op_id}/history").text
        ]
        assert recurring, "the demo should have a late recurring payment"
        op_id, day = recurring[0]
        target = f"/targets/planned/{op_id}"

        row = _set_amount(client, target, day, "0")
        assert "Rien ce mois-ci" in row
        assert "/link?" not in row
        assert f'<li id="occ-{day}"' in client.get(f"{target}/history").text

    def test_invalid_amount_answers_the_form(self, client: TestClient) -> None:
        """Text that is not a number keeps the form open, with the reason."""
        day = _days(_card(client.get(f"{_RENT}/history").text, "upcoming"))[0]

        row = _set_amount(client, _RENT, day, "abc")
        assert "occ-amount-form" in row
        assert 'value="abc"' in row
        assert "Le montant doit être un nombre" in row

    def test_budget_period_keeps_its_sign(self, client: TestClient) -> None:
        """A budget period refuses an amount of the other sign, in French."""
        day = _days(_card(client.get(f"{_GROCERIES}/history").text, "upcoming"))[0]

        row = _set_amount(client, _GROCERIES, day, "50")
        assert "occ-amount-form" in row
        assert "Une période garde le signe du budget" in row

    def test_zero_on_a_weekly_item_reads_nothing_planned(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """A zero on a weekly item does not speak of the month."""
        client.post("/targets/planned", data=_gym_form(_start(app), "weeks", None))
        target = _planned_url(client, "Gym")
        day = _days(_card(client.get(f"{target}/history").text, "upcoming"))[0]

        row = _set_amount(client, target, day, "0")
        assert "Rien de prévu" in row
        assert "Rien ce mois-ci" not in row


class TestSingleOccurrence:
    """A target with one occurrence has no usual amount to depart from."""

    def test_one_off_refuses_an_amount(self, client: TestClient) -> None:
        """Neither the form nor a hand-typed submit reaches the one-off."""
        target = _planned_url(client, "Apartment security deposit")
        day = _days(client.get(f"{target}/history").text)[0]

        assert client.get(f"{target}/occurrences/{day}/amount").status_code == 404
        response = client.post(
            f"{target}/occurrences/{day}/amount", data={"amount": "-1"}
        )
        assert response.status_code == 404

    def test_stored_amount_can_still_be_restored(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """An amount left on a target edited down to one occurrence can go."""
        start = _start(app)
        two = _gym_form(start, "months", start + relativedelta(months=1))
        client.post("/targets/planned", data=two)
        target = _planned_url(client, "Gym")
        day = start.isoformat()
        _set_amount(client, target, day, "-5")
        client.post(target, data={**two, "end_date": day})

        row = _row(client.get(f"{target}/history").text, day)
        assert "Rétablir" in row
        assert "Montant…" not in row
        row = _set_amount(client, target, day, "-30")
        assert "au lieu de" not in row
        response = client.post(
            f"{target}/occurrences/{day}/amount", data={"amount": "-30"}
        )
        assert response.status_code == 404
