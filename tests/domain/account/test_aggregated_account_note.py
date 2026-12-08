"""The note of an operation through a file/API reconciliation."""

from datetime import date

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.types import Category
from budget_forecaster.domain.account.account import Account, AccountParameters
from budget_forecaster.domain.account.aggregated_account import AggregatedAccount
from budget_forecaster.domain.operation.historic_operation import HistoricOperation

_FILE_DAY = date(2025, 1, 10)
_API_DAY = date(2025, 1, 12)


def _file_op(unique_id: int, note: str | None) -> HistoricOperation:
    return HistoricOperation(
        unique_id=unique_id,
        description="CHQ 4521873",
        amount=Amount(-60.0),
        category=Category.UNCATEGORIZED,
        operation_date=_FILE_DAY,
        note=note,
    )


def _api_op(unique_id: int, note: str | None = None) -> HistoricOperation:
    return HistoricOperation(
        unique_id=unique_id,
        description="CHEQUE 4521873",
        amount=Amount(-60.0),
        category=Category.UNCATEGORIZED,
        operation_date=_API_DAY,
        source_ref="ref-1",
        note=note,
    )


def _merge(
    existing: HistoricOperation, incoming: HistoricOperation
) -> HistoricOperation:
    """The one operation left once the incoming copy is merged into the stored one."""
    current = Account(
        name="BNP",
        balance=0.0,
        currency="EUR",
        balance_date=_API_DAY,
        operations=(existing,),
    )
    params = AccountParameters(
        name="BNP",
        balance=None,
        currency="EUR",
        balance_date=_API_DAY,
        operations=(incoming,),
    )
    (survivor,) = AggregatedAccount.update_account(current, params).account.operations
    return survivor


def test_incoming_api_op_inherits_file_note() -> None:
    """The note written on the file op survives on the API op that replaces it."""
    survivor = _merge(existing=_file_op(1, "Piano"), incoming=_api_op(2))

    assert (survivor.unique_id, survivor.note) == (2, "Piano")


def test_stored_api_op_adopts_incoming_file_note() -> None:
    """A stored API op without a note takes the one of the file copy."""
    survivor = _merge(existing=_api_op(1), incoming=_file_op(2, "Piano"))

    assert (survivor.unique_id, survivor.note) == (1, "Piano")


def test_note_of_stored_api_op_wins_over_file_note() -> None:
    """The note already on the API op is the one kept."""
    survivor = _merge(
        existing=_api_op(1, "Cours de piano"), incoming=_file_op(2, "Piano")
    )

    assert survivor.note == "Cours de piano"
