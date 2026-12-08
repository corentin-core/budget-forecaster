"""The categories page: create, rename and delete categories from the settings."""

import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

from budget_forecaster.core.types import Category
from budget_forecaster.services.application_service import ApplicationService

_LIST = "/settings/categories"


def _service(app: FastAPI) -> ApplicationService:
    service: ApplicationService = app.state.app_service
    return service


def _options(html: str, select_name: str) -> list[str]:
    select = re.search(rf'<select name="{select_name}"[^>]*>(.*?)</select>', html, re.S)
    assert select is not None
    return [o.strip() for o in re.findall(r"<option[^>]*>([^<]*)</option>", select[1])]


class TestList:
    """The list of categories."""

    def test_settings_lead_to_it(self, client: TestClient) -> None:
        """The settings page links to the categories page."""
        assert f'href="{_LIST}"' in client.get("/settings").text

    def test_uncategorized_is_listed_without_a_link(self, client: TestClient) -> None:
        """Uncategorized cannot be changed, so its row opens nothing."""
        html = client.get(_LIST).text

        assert '<td data-label="Nom">Non catégorisé</td>' in html
        assert f'href="{_LIST}/groceries"' in html

    def test_uncategorized_has_no_page(self, client: TestClient) -> None:
        """A typed URL to Uncategorized finds nothing to edit."""
        assert client.get(f"{_LIST}/uncategorized").status_code == 404


class TestCreate:
    """Adding a category."""

    def test_new_category_can_be_picked_in_the_ledger(self, client: TestClient) -> None:
        """The new name joins the category selects."""
        response = client.post(_LIST, data={"name": "Chèques"}, follow_redirects=False)

        assert response.status_code == 303
        assert "Chèques" in _options(client.get("/operations").text, "category")

    def test_a_taken_name_is_refused(self, client: TestClient) -> None:
        """The page says why and keeps what was typed."""
        response = client.post(_LIST, data={"name": "alimentation"})

        assert response.status_code == 400
        assert "Une catégorie porte déjà ce nom." in response.text
        assert 'value="alimentation"' in response.text


class TestRename:
    """Renaming a category."""

    def test_new_name_shows_in_the_ledger(self, client: TestClient) -> None:
        """Operations keep their category, which shows under its new name."""
        response = client.post(
            f"{_LIST}/groceries/rename",
            data={"name": "Courses"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        options = _options(client.get("/operations").text, "category")
        assert "Courses" in options
        assert "Alimentation" not in options

    def test_a_taken_name_is_refused(self, client: TestClient) -> None:
        """The page says why and keeps what was typed."""
        response = client.post(f"{_LIST}/groceries/rename", data={"name": "Loisirs"})

        assert response.status_code == 400
        assert "Une catégorie porte déjà ce nom." in response.text
        assert 'value="Loisirs"' in response.text


class TestDelete:
    """Deleting a category."""

    def test_page_says_what_moves(self, client: TestClient, app: FastAPI) -> None:
        """The delete section counts what is filed under the category."""
        count = sum(
            1 for op in _service(app).operations if op.category == Category.GROCERIES
        )

        html = client.get(f"{_LIST}/groceries").text

        hint = re.search(r'<p class="hint">([^<]*)</p>', html)
        assert hint is not None
        assert hint[1].startswith(f"{count} opérations")
        assert hint[1].endswith("passeront dans la catégorie choisie.")

    def test_operations_move_to_the_replacement(
        self, client: TestClient, app: FastAPI
    ) -> None:
        """Every grocery operation is now filed under Other."""
        moved = {
            op.unique_id
            for op in _service(app).operations
            if op.category == Category.GROCERIES
        }

        response = client.post(
            f"{_LIST}/groceries/delete",
            data={"replacement": "other"},
            follow_redirects=False,
        )

        assert response.status_code == 303
        operations = {op.unique_id: op for op in _service(app).operations}
        assert moved
        assert all(operations[i].category == Category.OTHER for i in moved)
        assert "Alimentation" not in _options(
            client.get("/operations").text, "category"
        )
