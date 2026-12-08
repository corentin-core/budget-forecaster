"""The note of an operation: set on its page, shown and searched in the ledger."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)
from budget_forecaster.services.application_service import ApplicationService

_HX = {"HX-Request": "true"}
_NOTE = "Cours de piano"


def _service(app: FastAPI) -> ApplicationService:
    service: ApplicationService = app.state.app_service
    return service


@pytest.fixture(name="operation_id")
def operation_id_fixture(app: FastAPI) -> int:
    """An operation of the first ledger page."""
    return max(op.unique_id for op in _service(app).operations)


def _row(html: str, operation_id: int) -> str:
    row = html[html.index(f'id="op-row-{operation_id}"') :]
    return row[: row.index("</tr>")]


def _stored_note(config_path: Path, operation_id: int) -> str | None:
    with SqliteRepository(config_path.parent / "demo.db") as repository:
        accounts = repository.get_all_accounts()
    return next(
        op.note
        for account in accounts
        for op in account.operations
        if op.unique_id == operation_id
    )


class TestNoteField:
    """The Note line of the operation page."""

    def test_page_offers_an_empty_field(
        self, client: TestClient, operation_id: int
    ) -> None:
        """An operation without a note shows the field with its placeholder."""
        html = client.get(f"/operations/{operation_id}").text

        field = re.search(r'<input type="text" class="detail-note"[^>]*>', html)
        assert field is not None
        assert 'value=""' in field.group(0)
        assert 'placeholder="Ajouter une note"' in field.group(0)

    def test_saving_stores_the_note(
        self,
        client: TestClient,
        config_path: Path,
        operation_id: int,
    ) -> None:
        """The note is trimmed, stored, and swapped back with a saved mark."""
        response = client.post(
            f"/operations/{operation_id}/note",
            data={"note": f"  {_NOTE} "},
            headers=_HX,
        )

        assert response.status_code == 200
        assert f'value="{_NOTE}"' in response.text
        assert "Note enregistrée" in response.text
        assert _stored_note(config_path, operation_id) == _NOTE
        assert f'value="{_NOTE}"' in client.get(f"/operations/{operation_id}").text

    def test_blank_note_clears_it(
        self,
        client: TestClient,
        config_path: Path,
        operation_id: int,
    ) -> None:
        """Emptying the field removes the note."""
        client.post(f"/operations/{operation_id}/note", data={"note": _NOTE})

        client.post(f"/operations/{operation_id}/note", data={"note": "  "})

        assert _stored_note(config_path, operation_id) is None

    def test_too_long_note_is_refused(
        self,
        client: TestClient,
        config_path: Path,
        operation_id: int,
    ) -> None:
        """A note over the field's limit is not stored."""
        response = client.post(
            f"/operations/{operation_id}/note", data={"note": "x" * 201}
        )

        assert response.status_code == 400
        assert _stored_note(config_path, operation_id) is None


class TestLedgerNote:
    """The note in the ledger."""

    def test_row_shows_the_note(self, client: TestClient, operation_id: int) -> None:
        """The note sits under the description of its row."""
        client.post(f"/operations/{operation_id}/note", data={"note": _NOTE})

        row = _row(client.get("/operations").text, operation_id)

        assert f'<span class="op-note">{_NOTE}</span>' in row

    def test_search_finds_the_note(self, client: TestClient, operation_id: int) -> None:
        """Searching a word of the note lists its operation alone."""
        client.post(f"/operations/{operation_id}/note", data={"note": _NOTE})

        html = client.get("/operations?search=piano").text

        assert set(re.findall(r'id="op-row-(\d+)"', html)) == {str(operation_id)}
