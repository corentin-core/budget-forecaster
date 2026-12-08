"""Guess the category of operations nobody has categorized by hand.

Sources are tried in order: the planned operation or budget the operation is
linked to, then a planned operation it fulfils, then the user's own recent
categorizations of the same payee, then built-in rules.
Only manual categories teach the history: a guess learning from guesses would
repeat its own mistakes.
"""

from collections import defaultdict
from collections.abc import Container
from typing import Final, Iterable, Mapping

from budget_forecaster.core.types import Category, CategorySource, OperationId
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.services.operation.bank_labels import label_signature
from budget_forecaster.services.operation.category_rules import rule_category
from budget_forecaster.services.operation.operation_matcher import OperationMatcher

HISTORY_DEPTH: Final = 5
"""How many of the latest manual categorizations of a payee are consulted."""

HISTORY_MIN_VOTES: Final = 3
"""Fewer manual categorizations than this teach nothing."""

_PayeeKey = tuple[str, bool]
"""A label signature, and whether the operation is an expense."""


def _payee_key(operation: HistoricOperation) -> _PayeeKey | None:
    if not (signature := label_signature(operation.description)):
        return None
    return signature, operation.amount < 0


def _latest_manual_categories(
    operations: Iterable[HistoricOperation],
) -> dict[_PayeeKey, list[Category]]:
    """Each payee's latest manual categorizations, newest first."""
    votes: dict[_PayeeKey, list[HistoricOperation]] = defaultdict(list)
    for operation in operations:
        if (
            operation.is_categorized_by_hand
            and operation.category != Category.UNCATEGORIZED
            and (key := _payee_key(operation)) is not None
        ):
            votes[key].append(operation)
    return {
        key: [
            op.category
            for op in sorted(voters, key=lambda op: op.operation_date, reverse=True)
        ][:HISTORY_DEPTH]
        for key, voters in votes.items()
    }


def _history_categories(
    operations: Iterable[HistoricOperation],
) -> dict[_PayeeKey, Category]:
    """The category each payee's latest manual categorizations agree on."""
    return {
        key: latest[0]
        for key, latest in _latest_manual_categories(operations).items()
        if len(latest) >= HISTORY_MIN_VOTES and len(set(latest)) == 1
    }


def suggest_categories(
    operations: Iterable[HistoricOperation],
    uncategorized: Iterable[HistoricOperation],
) -> dict[OperationId, Category]:
    """The category most frequent among the payee's latest manual categorizations.

    Looser than the history guess: one manual categorization is enough, and a
    tie goes to the most recent. Only uncategorized operations get a suggestion.
    """
    latest = _latest_manual_categories(operations)
    suggestions: dict[OperationId, Category] = {}
    for operation in uncategorized:
        if operation.category != Category.UNCATEGORIZED:
            continue
        if (key := _payee_key(operation)) is None or not (
            categories := latest.get(key)
        ):
            continue
        suggestions[operation.unique_id] = max(categories, key=categories.count)
    return suggestions


def _planned_category(
    operation: HistoricOperation, planned_matchers: Iterable[OperationMatcher]
) -> Category | None:
    """The category of the planned operations matching it, unless they disagree.

    A planned operation left uncategorized has no category to give.
    """
    categories = {
        matcher.operation_range.category
        for matcher in planned_matchers
        if matcher.operation_range.category != Category.UNCATEGORIZED
        and matcher.match_except_category(operation)
    }
    return categories.pop() if len(categories) == 1 else None


def auto_categorize(
    operations: tuple[HistoricOperation, ...],
    planned_matchers: tuple[OperationMatcher, ...],
    linked_categories: Mapping[OperationId, Category] | None = None,
    *,
    categories: Container[Category],
) -> tuple[HistoricOperation, ...]:
    """Guess a category for each uncategorized operation not left so by hand.

    `linked_categories` gives the category of the target each linked operation
    is linked to. `categories` are the ones the user can pick: an operation
    filed under another one, such as a bank file mapping to a deleted category,
    counts as uncategorized and goes back to Uncategorized if nothing guesses
    better. Returns only the operations whose category changed.
    """
    linked_categories = linked_categories or {}
    history = _history_categories(operations)
    categorized: list[HistoricOperation] = []
    for operation in operations:
        if unknown := operation.category not in categories:
            operation = operation.replace(
                category=Category.UNCATEGORIZED, category_source=None
            )
        elif (
            operation.category != Category.UNCATEGORIZED
            or operation.is_categorized_by_hand
        ):
            continue
        key = _payee_key(operation)
        category: Category | None
        linked = linked_categories.get(operation.unique_id, Category.UNCATEGORIZED)
        if linked != Category.UNCATEGORIZED:
            category, source = linked, CategorySource.PLANNED
        elif (category := _planned_category(operation, planned_matchers)) is not None:
            source = CategorySource.PLANNED
        elif key is not None and (category := history.get(key)) is not None:
            source = CategorySource.HISTORY
        elif (
            key is not None
            and (category := rule_category(key[0], categories)) is not None
        ):
            source = CategorySource.RULE
        else:
            if unknown:
                categorized.append(operation)
            continue
        categorized.append(operation.replace(category=category, category_source=source))
    return tuple(categorized)
