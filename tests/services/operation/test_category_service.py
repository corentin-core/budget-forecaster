"""The rules every category change keeps."""

from pathlib import Path

import pytest

from budget_forecaster.core.types import Category
from budget_forecaster.exceptions import CategoryError
from budget_forecaster.infrastructure.persistence.sqlite_repository import (
    SqliteRepository,
)
from budget_forecaster.services.operation.category_service import (
    NAME_MAX_LENGTH,
    CategoryService,
)


@pytest.fixture(name="service")
def service_fixture(tmp_path: Path) -> CategoryService:
    """A service over a fresh database, with the built-in categories only."""
    repository = SqliteRepository(tmp_path / "test.db")
    repository.initialize()
    service = CategoryService(repository)
    service.rename_category(Category.LEISURE, "Sorties")
    return service


class TestCreate:
    """A new category."""

    def test_is_listed_under_its_name(self, service: CategoryService) -> None:
        """The created key shows the name typed, trimmed."""
        category = service.create_category("  Chèques ")

        assert service.catalog().name(category) == "Chèques"

    @pytest.mark.parametrize("name", ["", "   "])
    def test_needs_a_name(self, service: CategoryService, name: str) -> None:
        """A blank name is refused."""
        with pytest.raises(CategoryError):
            service.create_category(name)

    def test_refuses_a_name_too_long_for_a_select(
        self, service: CategoryService
    ) -> None:
        """A name over the limit is refused."""
        with pytest.raises(CategoryError):
            service.create_category("x" * (NAME_MAX_LENGTH + 1))

    def test_refuses_a_name_already_taken(self, service: CategoryService) -> None:
        """Two categories never show the same name, whatever the case."""
        with pytest.raises(CategoryError):
            service.create_category("SORTIES")


class TestRename:
    """A new name for a category."""

    def test_may_keep_its_own_name_in_another_case(
        self, service: CategoryService
    ) -> None:
        """Renaming Sorties to « sorties » is not a clash with itself."""
        service.rename_category(Category.LEISURE, "sorties")

        assert service.catalog().name(Category.LEISURE) == "sorties"

    def test_uncategorized_cannot_be_renamed(self, service: CategoryService) -> None:
        """Uncategorized keeps its name."""
        with pytest.raises(CategoryError):
            service.rename_category(Category.UNCATEGORIZED, "À trier")


class TestDelete:
    """Deleting a category."""

    def test_removes_it_from_the_catalog(self, service: CategoryService) -> None:
        """The category is gone, its replacement stays."""
        service.delete_category(Category.LEISURE, Category.HOLIDAYS)

        catalog = service.catalog()
        assert Category.LEISURE not in catalog
        assert Category.HOLIDAYS in catalog

    def test_uncategorized_cannot_be_deleted(self, service: CategoryService) -> None:
        """Uncategorized always exists, imports file under it."""
        with pytest.raises(CategoryError):
            service.delete_category(Category.UNCATEGORIZED, Category.OTHER)

    @pytest.mark.parametrize("replacement", [Category.LEISURE, Category("gone")])
    def test_needs_another_existing_category(
        self, service: CategoryService, replacement: Category
    ) -> None:
        """The replacement can be neither the category itself nor unknown."""
        with pytest.raises(CategoryError):
            service.delete_category(Category.LEISURE, replacement)
