"""The names a catalog shows for its categories."""

from collections.abc import Iterator

import pytest

from budget_forecaster.core.types import Category
from budget_forecaster.domain.category.category_catalog import (
    CategoryCatalog,
    CategoryEntry,
)
from budget_forecaster.i18n import setup_i18n


@pytest.fixture(autouse=True)
def _french() -> Iterator[None]:
    setup_i18n("fr")
    yield
    setup_i18n("en")


_CATALOG = CategoryCatalog(
    (
        CategoryEntry(Category.GROCERIES),
        CategoryEntry(Category.LEISURE, "Sorties"),
        CategoryEntry(Category("user_1"), "Chèques"),
    )
)


class TestName:
    """The name shown for a key."""

    def test_built_in_never_renamed_shows_its_translation(self) -> None:
        """A built-in category without a label follows the language."""
        assert _CATALOG.name(Category.GROCERIES) == "Alimentation"

    def test_renamed_built_in_shows_its_label(self) -> None:
        """The user's name replaces the translation."""
        assert _CATALOG.name(Category.LEISURE) == "Sorties"

    def test_created_category_shows_its_label(self) -> None:
        """A category the user created shows the name typed."""
        assert _CATALOG.name("user_1") == "Chèques"

    def test_unknown_key_is_echoed(self) -> None:
        """A key outside the catalog shows as itself rather than failing."""
        assert _CATALOG.name("gone") == "gone"


class TestFindByName:
    """The category shown under a name."""

    def test_ignores_case_and_outer_spaces(self) -> None:
        """« sorties » finds the category named Sorties."""
        assert _CATALOG.find_by_name("  sorties ") == Category.LEISURE

    def test_finds_a_translated_name(self) -> None:
        """A built-in category is found under its translated name."""
        assert _CATALOG.find_by_name("alimentation") == Category.GROCERIES

    def test_unknown_name_finds_nothing(self) -> None:
        """No category has this name."""
        assert _CATALOG.find_by_name("Voyages") is None
