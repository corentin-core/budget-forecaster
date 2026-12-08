"""The categories of a database and the names shown for them."""

from collections.abc import Iterable, Iterator
from typing import NamedTuple

from budget_forecaster.core.types import Category


class CategoryEntry(NamedTuple):
    """One category and the name the user gave it."""

    category: Category

    label: str | None = None
    """None for a built-in category never renamed: it shows its translated name."""

    @property
    def name(self) -> str:
        """The name shown to the user."""
        return self.label if self.label is not None else self.category.builtin_name


class CategoryCatalog:
    """The categories a user can pick, and the name of each."""

    def __init__(self, entries: Iterable[CategoryEntry]) -> None:
        self._entries = {entry.category: entry for entry in entries}

    def __contains__(self, category: object) -> bool:
        return category in self._entries

    def __iter__(self) -> Iterator[Category]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def name(self, category: str) -> str:
        """The name shown for a category, or the key itself if it is unknown."""
        entry = self._entries.get(Category(category))
        return entry.name if entry is not None else category

    def find_by_name(self, name: str) -> Category | None:
        """The category shown under this name, ignoring case and outer spaces."""
        wanted = name.strip().casefold()
        return next(
            (cat for cat, e in self._entries.items() if e.name.casefold() == wanted),
            None,
        )
