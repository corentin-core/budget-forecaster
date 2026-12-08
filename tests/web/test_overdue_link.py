"""Linking an overdue iteration to the operation that actually paid it.

Everything goes through the routes: the app's SQLite connection belongs to the
serving thread, so the test thread must not read the database directly.
"""

import html as html_module
import re
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from budget_forecaster.services.application_service import ApplicationService

_DESCRIPTION = "Zzz unmatched insurance"


class Picker:
    """The picker for one unmatched iteration, and how to read it."""

    def __init__(
        self, client: TestClient, op_id: int, iteration: date, description: str
    ) -> None:
        self.client = client
        self.op_id = op_id
        self.iteration = iteration
        self.description = description
        self.path = f"/overdue/{op_id}/{iteration}/link"

    def page(self) -> str:
        """The picker page as the row opens it."""
        return self.client.get(self.path).text

    def list_fragment(self, **params: str) -> str:
        """The candidate list as search and show-all fetch it."""
        return self.client.get(f"{self.path}/candidates", params=params).text

    def candidate_ids(self, html: str) -> list[int]:
        """The operation ids the list offers, in the order it offers them."""
        return [int(m) for m in re.findall(r'name="operation_id" value="(\d+)"', html)]

    def scores(self, html: str) -> list[float]:
        """The match percentages shown, in list order."""
        return [float(m.replace(",", ".")) for m in re.findall(r"· ([\d,]+)\s*%", html)]

    def link(self, operation_id: int, return_to: str = "/") -> object:
        """Confirm one candidate, as its confirm form does."""
        return self.client.post(
            self.path,
            data={"operation_id": str(operation_id), "return_to": return_to},
            follow_redirects=False,
        )


def _create_unmatched(
    client: TestClient,
    app: FastAPI,
    *,
    amount: str,
    description: str = _DESCRIPTION,
    days_before_balance: int = 7,
) -> Picker:
    """Create a monthly payment whose iterations nothing will ever match."""
    iteration = app.state.app_service.balance_date - timedelta(days=days_before_balance)
    client.post(
        "/targets/planned",
        data={
            "description": description,
            "amount": amount,
            "category": "house_insurance",
            "start_date": iteration.isoformat(),
            "recurring": "yes",
            "period_value": "1",
            "period_unit": "months",
            "end_date": "",
            "keywords": "zzz-nothing-matches-this",
            "approx_days": "5",
            "approx_ratio": "0.05",
            "return_to": "/targets",
        },
        follow_redirects=False,
    )
    listing = client.get("/targets?view=planned").text
    row = listing[listing.find(description) - 400 : listing.find(description)]
    found = re.findall(r"/targets/planned/(\d+)", row)
    assert found, "the new planned operation should be listed"
    return Picker(client, int(found[-1]), iteration, description)


@pytest.fixture(name="picker")
def picker_fixture(client: TestClient, app: FastAPI) -> Picker:
    """A picker for an expense nothing matched a week before the balance date."""
    return _create_unmatched(client, app, amount="-42.50")


def _card(client: TestClient) -> str:
    """The overdue card's markup, or an empty string when it is hidden."""
    html = client.get("/").text
    start = html.find('class="card overdue-card"')
    return html[start : html.find("</section>", start)] if start > 0 else ""


def _margin(client: TestClient) -> float:
    """The available margin as the home page shows it."""
    hero = client.get("/").text
    hero = hero[hero.find('id="margin-hero"') :]
    found = re.search(r'metric-value">([^<]+)<', hero[: hero.find("</section>")])
    assert found, "the home page should show a margin"
    raw = found.group(1).replace(" ", "").replace("\xa0", "").replace(" ", "")
    return float(raw.replace("EUR", "").replace("€", "").replace(",", "."))


def _decided_section(client: TestClient, op_id: int) -> str:
    """The decided-occurrences markup on a planned operation's history page."""
    html = client.get(f"/targets/planned/{op_id}/history").text
    start = html.find('class="card decided-card"')
    return html[start : html.find("</section>", start)] if start > 0 else ""


def _link_target(client: TestClient, operation_id: int) -> str:
    """What the operation's detail page says counts it, or an empty string."""
    html = client.get(f"/operations/{operation_id}").text
    found = re.search(
        r'<dd>\s*<a href="/targets/[^"]*">([^<]*)</a>\s*</dd>', html, re.DOTALL
    )
    return found.group(1).strip() if found else ""


def _an_expense_label(client: TestClient, *, date_to: date | None = None) -> str:
    """An expense's label, so the candidate sign filter does not drop the match."""
    params = {"date_to": date_to.isoformat()} if date_to else {}
    listing = client.get("/operations", params=params).text
    for block in listing.split('<tr id="op-row-')[1:]:
        if 'class="num negative"' not in block:
            continue
        if found := re.search(r'<a href="/operations/\d+[^"]*">([^<]+)</a>', block):
            return found.group(1).strip()
    raise AssertionError("the ledger should list an expense")


def _candidate_block(page: str, operation_id: int) -> str:
    """The whole list item one candidate renders, entities decoded."""
    marker = f'name="operation_id" value="{operation_id}"'
    at = page.find(marker)
    assert at > 0, f"operation {operation_id} should be offered"
    start = page.rfind('<li class="candidate-item"', 0, at)
    return html_module.unescape(page[start : page.find("</li>", at)])


def _confirm_text(page: str, operation_id: int) -> str:
    """The question one candidate's confirm asks, whitespace collapsed."""
    question = re.search(
        r'confirm-question">(.*?)</span>', _candidate_block(page, operation_id), re.S
    )
    assert question, "every candidate carries a question"
    return " ".join(question.group(1).split())


def _badge_text(page: str, operation_id: int) -> str:
    """What the candidate says already counts it, or an empty string."""
    badge = re.search(
        r'cand-badge">(.*?)</span>', _candidate_block(page, operation_id), re.S
    )
    return " ".join(badge.group(1).split()) if badge else ""


def _link_via_operation(
    client: TestClient, operation_id: int, target_type: str, target_id: int, when: date
) -> None:
    """Link from the operation's own page, the flow that already existed."""
    response = client.post(
        f"/operations/{operation_id}/link",
        data={
            "target_type": target_type,
            "target_id": str(target_id),
            "iteration_date": when.isoformat(),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def _a_budget_id(client: TestClient) -> int:
    """Any budget, to hang a link off a target that has no occurrences to hand back."""
    listing = client.get("/targets?view=budgets").text
    found = re.findall(r"/targets/budget/(\d+)", listing)
    assert found, "the demo data should hold a budget"
    return int(found[0])


class TestRanking:
    """The list agrees with the matching the user already trusts."""

    def test_candidates_come_best_first(self, picker: Picker) -> None:
        """Ranked by the same score, so the top row is the likeliest payment."""
        scores = picker.scores(picker.page())
        assert scores, "the picker should offer candidates"
        assert scores == sorted(scores, reverse=True)

    def test_only_the_same_sign_is_offered(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """A credit is never proposed as the payment of an expense."""
        expense = _create_unmatched(client, app, amount="-42.50", description="Zzz out")
        income = _create_unmatched(client, app, amount="42.50", description="Zzz in")

        for_expense = set(expense.candidate_ids(expense.list_fragment(all="true")))
        for_income = set(income.candidate_ids(income.list_fragment(all="true")))

        assert for_expense and for_income
        assert not for_expense & for_income


class TestWeakCandidates:
    """A padded list reads as an answer, so it is not padded."""

    def test_nothing_close_shows_nothing(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """An amount no operation comes near leaves the list empty, and says so."""
        odd = _create_unmatched(client, app, amount="-3333.33", description="Zzz odd")

        html = odd.page()

        assert not odd.candidate_ids(html)
        assert "ne correspond nettement" in html

    def test_the_weak_ones_stay_reachable(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """Held back, not dropped: show-all reveals them."""
        odd = _create_unmatched(client, app, amount="-3333.33", description="Zzz odd")

        assert "?all=true" in odd.page()
        assert odd.candidate_ids(odd.list_fragment(all="true"))


class TestSearch:
    """The search reaches past the window the default list uses."""

    def test_it_finds_an_operation_the_default_list_leaves_out(
        self, client: TestClient, picker: Picker
    ) -> None:
        """Typing a remembered label must not answer "nothing"."""
        within = set(picker.candidate_ids(picker.list_fragment(all="true")))
        outside = picker.iteration - timedelta(days=61)
        needle = _an_expense_label(client, date_to=outside)[:8]

        found = picker.candidate_ids(picker.list_fragment(q=needle))

        assert found, f"searching {needle!r} should reach outside the window"
        assert set(found) - within, "the search should widen the candidate set"

    def test_it_finds_an_operation_by_its_note(
        self, client: TestClient, app: FastAPI, picker: Picker
    ) -> None:
        """A cheque named only by its note is found, and the note says why."""
        service: ApplicationService = app.state.app_service
        operation_id = max(op.unique_id for op in service.operations if op.amount < 0)
        client.post(f"/operations/{operation_id}/note", data={"note": "Plombier"})

        html = picker.list_fragment(q="plombier")

        assert picker.candidate_ids(html) == [operation_id]
        assert '<span class="op-note">Plombier</span>' in html

    def test_a_search_that_finds_nothing_says_so(self, picker: Picker) -> None:
        """Distinct from "nothing matches closely": the user asked for this."""
        html = picker.list_fragment(q="zzz-no-such-label")

        assert not picker.candidate_ids(html)
        assert "correspond à cette recherche" in html


class TestLinking:
    """Linking settles the iteration."""

    def test_the_row_leaves_the_card_and_the_forecast_stops_expecting_it(
        self, client: TestClient, picker: Picker
    ) -> None:
        """The payment happened, so the amount is no longer awaited."""
        before = _margin(client)
        candidate = picker.candidate_ids(picker.page())[0]

        response = picker.link(candidate)

        assert response.status_code == 303
        assert picker.description not in _card(client)
        assert _margin(client) == pytest.approx(before + 42.50, abs=0.01)

    def test_it_asks_before_writing(self, picker: Picker) -> None:
        """Every candidate carries a confirm, since the undo is a trip away."""
        html = picker.page()
        start = html.find('<ul class="candidate-list">')
        block = html[start : html.find("</ul>", start)]
        offered = len(picker.candidate_ids(html))
        assert offered
        assert block.count("data-confirm-trigger") == offered
        assert block.count("data-confirm-cancel") == offered

    def test_return_to_off_the_app_falls_back_home(self, picker: Picker) -> None:
        """A back target is user input, so it is validated like any other."""
        candidate = picker.candidate_ids(picker.page())[0]

        response = picker.link(candidate, return_to="https://elsewhere.example")

        assert response.headers["location"] == "/"

    def test_an_iteration_that_is_not_overdue_is_refused(self, picker: Picker) -> None:
        """A stale row must not link to an iteration nothing derives."""
        settled = picker.iteration + timedelta(days=3)
        response = picker.client.get(f"/overdue/{picker.op_id}/{settled}/link")
        assert response.status_code == 404


class TestRePointing:
    """Correcting a mis-attribution is the case that sends the user here."""

    def test_an_already_linked_operation_names_the_target_that_counts_it(
        self, client: TestClient, picker: Picker
    ) -> None:
        """Hiding it would hide the very operation being looked for."""
        page = picker.list_fragment(all="true")
        linked = next(
            (c for c in picker.candidate_ids(page) if _link_target(client, c)), None
        )
        assert linked, "the demo data should offer an already-linked candidate"

        assert _badge_text(page, linked).startswith(
            f"déjà comptée pour {_link_target(client, linked)}"
        )

    def test_an_unlinked_operation_carries_no_badge(
        self, client: TestClient, picker: Picker
    ) -> None:
        """The badge is what tells the two kinds of candidate apart."""
        page = picker.list_fragment(all="true")
        unlinked = next(
            (c for c in picker.candidate_ids(page) if not _link_target(client, c)), None
        )
        assert unlinked, "the demo data should offer an unlinked candidate"

        assert _badge_text(page, unlinked) == ""

    def test_it_moves_the_link_and_hands_the_amount_back(
        self, client: TestClient, picker: Picker
    ) -> None:
        """One link per operation, and the previous target expects it again."""
        html = picker.list_fragment(all="true")
        offered = picker.candidate_ids(html)
        linked = [
            operation_id
            for operation_id in offered
            if _link_target(client, operation_id)
        ]
        assert linked, "the demo data should offer an already-linked candidate"
        stolen = linked[0]
        previous = _link_target(client, stolen)

        picker.link(stolen)

        assert _link_target(client, stolen) == picker.description
        assert previous != picker.description


class TestDecisionBecomesMoot:
    """A link outranks whatever the user had decided."""

    def test_the_picker_is_gone_once_a_decision_is_recorded(
        self, client: TestClient, picker: Picker
    ) -> None:
        """A decided iteration leaves the card, so its picker leaves with it."""
        client.post(f"/overdue/{picker.op_id}/{picker.iteration}/skip")

        assert client.get(picker.path).status_code == 404

    def test_linking_drops_the_decision_it_supersedes(
        self, client: TestClient, picker: Picker
    ) -> None:
        """A decision left behind would show an undo that undoes nothing."""
        candidate = picker.candidate_ids(picker.page())[0]
        postponed = date.today() + timedelta(days=20)
        client.post(
            f"/overdue/{picker.op_id}/{picker.iteration}/postpone",
            data={"postponed_to": postponed.isoformat()},
        )
        assert postponed.strftime("%d/%m/%Y") in _decided_section(client, picker.op_id)

        _link_via_operation(
            client, candidate, "planned", picker.op_id, picker.iteration
        )

        assert _decided_section(client, picker.op_id) == ""

    def test_restoring_a_decision_cannot_resurrect_a_linked_iteration(
        self, client: TestClient, picker: Picker
    ) -> None:
        """Undoing the decision leaves the link in charge, not the iteration."""
        candidate = picker.candidate_ids(picker.page())[0]
        client.post(f"/overdue/{picker.op_id}/{picker.iteration}/skip")
        client.post(
            f"/operations/{candidate}/link",
            data={
                "target_type": "planned",
                "target_id": str(picker.op_id),
                "iteration_date": picker.iteration.isoformat(),
            },
            follow_redirects=False,
        )

        client.post(f"/overdue/{picker.op_id}/{picker.iteration}/restore")

        assert picker.description not in _card(client)
        assert _link_target(client, candidate) == picker.description


class TestConfirmWording:
    """What the confirmation promises has to be true."""

    def test_an_unlinked_candidate_only_asks(self, picker: Picker) -> None:
        """Nothing is taken from anyone, so there is nothing to warn about."""
        unlinked = next(
            c
            for c in picker.candidate_ids(picker.list_fragment(all="true"))
            if not _link_target(picker.client, c)
        )

        text = _confirm_text(picker.list_fragment(all="true"), unlinked)

        assert "Compter cette opération pour l'échéance" in text
        assert "de nouveau attendus" not in text

    def test_taking_it_from_a_budget_says_the_budget_stops_counting(
        self, client: TestClient, picker: Picker
    ) -> None:
        """A budget has no occurrence to hand back."""
        candidate = picker.candidate_ids(picker.page())[0]
        _link_via_operation(
            client, candidate, "budget", _a_budget_id(client), picker.iteration
        )

        text = _confirm_text(picker.list_fragment(all="true"), candidate)

        assert "ne comptera plus cette opération" in text

    def test_taking_it_from_a_future_occurrence_says_it_comes_back_upcoming(
        self, client: TestClient, app: FastAPI, picker: Picker
    ) -> None:
        """No overdue row appears for it, so promising one would be false."""
        ahead = app.state.app_service.balance_date + timedelta(days=40)
        other = _create_unmatched(client, app, amount="-42.50", description="Zzz other")
        candidate = picker.candidate_ids(picker.page())[0]
        _link_via_operation(client, candidate, "planned", other.op_id, ahead)

        text = _confirm_text(picker.list_fragment(all="true"), candidate)

        assert "revient dans les échéances à venir" in text

    def test_an_occurrence_out_of_the_forecast_promises_no_money_back(
        self, client: TestClient, app: FastAPI, picker: Picker
    ) -> None:
        """Past the late horizon it stopped being counted, so nothing is freed."""
        expired = app.state.app_service.balance_date - timedelta(days=120)
        other = _create_unmatched(client, app, amount="-42.50", description="Zzz old")
        candidate = picker.candidate_ids(picker.page())[0]
        _link_via_operation(client, candidate, "planned", other.op_id, expired)

        text = _confirm_text(picker.list_fragment(all="true"), candidate)

        assert "repasse en retard" in text
        assert "de nouveau attendus" not in text

    def test_the_same_planned_operation_badge_drops_its_own_name(
        self, client: TestClient, picker: Picker
    ) -> None:
        """Repeating the page's own title would read as a bug."""
        earlier = picker.iteration - timedelta(days=31)
        candidate = picker.candidate_ids(picker.page())[0]
        _link_via_operation(client, candidate, "planned", picker.op_id, earlier)

        badge = _badge_text(picker.list_fragment(all="true"), candidate)

        assert badge.startswith("déjà comptée pour l'échéance du")
        assert picker.description not in badge


class TestSettlingWithoutAnOperation:
    """The picker is not a dead end when no operation is the payment."""

    def test_both_decisions_are_offered_on_the_page(self, picker: Picker) -> None:
        """Otherwise an empty list says "go back and press what you cannot see"."""
        html = picker.page()
        assert f"/overdue/{picker.op_id}/{picker.iteration}/postpone" in html
        assert f"/overdue/{picker.op_id}/{picker.iteration}/skip" in html

    def test_a_decision_taken_there_redirects_instead_of_swapping(
        self, client: TestClient, picker: Picker
    ) -> None:
        """The picker carries neither the row nor the out-of-band figures."""
        response = client.post(
            f"/overdue/{picker.op_id}/{picker.iteration}/skip",
            data={"return_to": "/"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        assert response.headers["location"] == "/"
        assert picker.description not in _card(client)


def _break_the_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every alert derivation report a failed sync."""
    for module in ("home", "overdue"):
        monkeypatch.setattr(
            f"budget_forecaster.web.routes.{module}.sync_is_broken",
            lambda repository, consent_service: True,
        )


class TestFailedSync:
    """Linking an operation that is there is safe; deciding on absence is not."""

    def test_the_picker_opens_and_warns(
        self, picker: Picker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The list may be incomplete, which it says rather than refusing."""
        _break_the_sync(monkeypatch)

        html = picker.page()

        assert "peut-être absente" in html
        assert picker.candidate_ids(html)

    def test_it_withholds_the_two_decisions(
        self, picker: Picker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stopping to count a payment that did happen would be worse."""
        _break_the_sync(monkeypatch)

        html = picker.page()

        assert f"/overdue/{picker.op_id}/{picker.iteration}/skip" not in html

    def test_the_decision_routes_still_refuse(
        self, client: TestClient, picker: Picker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hiding the buttons is not the barrier."""
        _break_the_sync(monkeypatch)

        response = client.post(
            f"/overdue/{picker.op_id}/{picker.iteration}/skip", data={"return_to": "/"}
        )

        assert response.status_code == 409

    def test_linking_still_goes_through(
        self, client: TestClient, picker: Picker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The operation is in the database whatever the sync left out."""
        candidate = picker.candidate_ids(picker.page())[0]
        _break_the_sync(monkeypatch)

        response = picker.link(candidate)

        assert response.status_code == 303
        assert _link_target(client, candidate) == picker.description


class TestOlderOccurrence:
    """An unpaid occurrence the card no longer lists can still be linked."""

    def test_every_lier_button_of_the_target_page_opens(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """The planned operation's page offers Lier only where the picker opens."""
        picker = _create_unmatched(
            client, app, amount="-42.50", days_before_balance=150
        )
        page = client.get(f"/targets/planned/{picker.op_id}/history?months=12").text
        buttons = re.findall(rf"/overdue/{picker.op_id}/[\d-]+/link", page)

        assert f"/overdue/{picker.op_id}/{picker.iteration}/link" in buttons
        assert all(client.get(path).status_code == 200 for path in buttons)

    def test_it_offers_no_decision(self, client: TestClient, app: FastAPI) -> None:
        """Postpone and forget belong to the card; an old occurrence is only linked."""
        picker = _create_unmatched(
            client, app, amount="-42.50", days_before_balance=150
        )

        assert "/postpone" not in picker.page()

    def test_linking_settles_it(self, client: TestClient, app: FastAPI) -> None:
        """Once paid, the occurrence is no longer offered."""
        picker = _create_unmatched(
            client, app, amount="-42.50", days_before_balance=150
        )
        candidate = picker.candidate_ids(picker.list_fragment(all="true"))[0]

        assert picker.link(candidate).status_code == 303
        assert client.get(picker.path).status_code == 404


class TestWayBack:
    """The pickers keep the page that opened them through every reload."""

    def test_show_all_keeps_the_return(self, picker: Picker) -> None:
        """The reloaded list confirms back to the page that opened the picker."""
        html = picker.list_fragment(all="true", return_to="/targets/planned/1")

        assert 'name="return_to" value="/targets/planned/1"' in html

    def test_link_from_an_operation_returns_where_asked(
        self, client: TestClient
    ) -> None:
        """Linking from an operation lands on the page that opened the picker."""
        listing = client.get("/operations").text
        operation_id = re.findall(r'href="/operations/(\d+)\?', listing)[0]
        page = client.get(f"/operations/{operation_id}/link?return_to=/trends").text

        response = client.post(
            f"/operations/{operation_id}/link",
            data={
                "target_type": "budget",
                "target_id": str(_a_budget_id(client)),
                "iteration_date": date.today().replace(day=1).isoformat(),
                "return_to": "/trends",
            },
            follow_redirects=False,
        )

        assert "return_to=/trends" in page
        assert response.headers["location"] == "/trends"


def _late_payment_with_its_operation(
    client: TestClient, app: FastAPI, *, counted_by_a_budget: bool = False
) -> tuple[Picker, int]:
    """A late payment whose amount and day match one operation of the demo.

    The operation is the largest expense of the late weeks that no planned
    operation counts. The payment's category and keywords never match it, as
    when the bank changed the label. The operation is then left unlinked, or
    counted by a budget.
    """
    balance_date = app.state.app_service.balance_date
    listing = client.get(
        "/operations",
        params={
            "date_from": (balance_date - timedelta(days=29)).isoformat(),
            "date_to": (balance_date - timedelta(days=7)).isoformat(),
        },
    ).text
    expenses = []
    for block in listing.split('<tr id="op-row-')[1:]:
        amount = re.search(r'num negative"\s+data-label="Montant">([^<]+)<', block)
        day = re.search(r'class="date" data-label="Date">([\d/]+)<', block)
        operation_id = int(block[: block.find('"')])
        if (
            amount
            and day
            and not re.search(
                r'<dd>\s*<a href="/targets/planned/',
                client.get(f"/operations/{operation_id}").text,
            )
        ):
            dd, mm, yyyy = day.group(1).split("/")
            expenses.append(
                (
                    float(amount.group(1).split()[0].replace(",", ".")),
                    date(int(yyyy), int(mm), int(dd)),
                    operation_id,
                )
            )
    assert expenses, "the demo data should hold expenses in the late weeks"
    amount, day, operation_id = min(expenses)
    client.post(f"/operations/{operation_id}/unlink", follow_redirects=False)
    if counted_by_a_budget:
        _link_via_operation(
            client, operation_id, "budget", _a_budget_id(client), day.replace(day=1)
        )
    picker = _create_unmatched(
        client,
        app,
        amount=f"{amount:.2f}",
        description="Zzz renamed insurance",
        days_before_balance=(balance_date - day).days,
    )
    return picker, operation_id


def _suggestion(html: str, picker: Picker) -> str:
    """The suggestion under one late payment, entities decoded, or ''."""
    if (row := html.find(f'id="overdue-{picker.op_id}-{picker.iteration}"')) < 0:
        row = html.find(f'id="occ-{picker.iteration}"')
    assert row > 0, "the late payment should be listed"
    end = html.find("</li>", row)
    start = html.find('class="payment-suggestion"', row, end)
    return html_module.unescape(html[start:end]) if start > 0 else ""


class TestSuggestion:
    """The likely payment shows under the late one, linked in one tap."""

    @pytest.fixture(autouse=True)
    def _any_lead(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Waive the lead over the next candidate, which tests/web/test_linking.py
        covers: the demo's amounts are too close together to count on one."""
        monkeypatch.setattr("budget_forecaster.web.linking._SUGGESTION_LEAD", 0.0)

    def test_it_shows_on_the_card_with_date_label_and_amount(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """The operation is named the way the ledger names it."""
        picker, operation_id = _late_payment_with_its_operation(client, app)
        operation = html_module.unescape(client.get(f"/operations/{operation_id}").text)

        block = _suggestion(client.get("/").text, picker)

        assert f'name="operation_id" value="{operation_id}"' in block
        assert f"{picker.iteration:%d/%m}" in block
        label = re.search(r'class="desc">([^<]+)<', block)
        assert label and label.group(1) in operation

    def test_one_tap_links_it_and_the_row_leaves_the_card(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """No question for an operation nothing counts yet."""
        picker, operation_id = _late_payment_with_its_operation(client, app)
        block = _suggestion(client.get("/").text, picker)
        assert "data-confirm" not in block
        assert f'action="{picker.path}"' in block

        response = picker.link(operation_id)

        assert response.status_code == 303
        assert picker.description not in _card(client)
        assert _link_target(client, operation_id) == picker.description

    def test_an_operation_another_target_counts_asks_first(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """Taking it from a budget says the budget stops counting it."""
        picker, _ = _late_payment_with_its_operation(
            client, app, counted_by_a_budget=True
        )

        block = _suggestion(client.get("/").text, picker)

        assert "data-confirm-trigger" in block
        assert "ne comptera plus cette opération" in block

    def test_no_strong_candidate_no_suggestion(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """Nothing near the amount leaves "Lier…" as the way in."""
        odd = _create_unmatched(client, app, amount="-3333.33", description="Zzz odd")

        assert _suggestion(client.get("/").text, odd) == ""

    def test_the_planned_operation_page_shows_it_too(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """The late occurrence on the history page offers the same link."""
        picker, operation_id = _late_payment_with_its_operation(client, app)

        page = client.get(f"/targets/planned/{picker.op_id}/history").text
        block = _suggestion(page, picker)

        assert f'name="operation_id" value="{operation_id}"' in block
        assert f'action="{picker.path}"' in block
