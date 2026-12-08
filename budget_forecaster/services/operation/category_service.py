"""Create, rename and delete the categories the user can pick."""

import uuid
from typing import Final

from budget_forecaster.core.types import Category
from budget_forecaster.domain.category.category_catalog import (
    CategoryCatalog,
    CategoryEntry,
)
from budget_forecaster.exceptions import CategoryError
from budget_forecaster.i18n import _
from budget_forecaster.infrastructure.persistence.repository_interface import (
    RepositoryInterface,
)

NAME_MAX_LENGTH: Final = 60
"""Longer names would not fit the category selects on a phone."""


class CategoryService:
    """Keep the category list valid: names unique and non-blank, one fixed category.

    "Uncategorized" is never renamed or deleted: imports file their operations
    under it, and automatic categorization only looks at those.
    """

    def __init__(self, repository: RepositoryInterface) -> None:
        self._repository = repository

    def catalog(self) -> CategoryCatalog:
        """The categories as stored now."""
        return CategoryCatalog(self._repository.get_categories())

    def create_category(self, name: str) -> Category:
        """Create a category under this name and return its key."""
        label = self._valid_name(name, self.catalog())
        category = Category(f"user_{uuid.uuid4().hex[:12]}")
        self._repository.add_category(CategoryEntry(category, label))
        return category

    def rename_category(self, category: Category, name: str) -> None:
        """Give a category a new name."""
        catalog = self.catalog()
        self._check_editable(category, catalog)
        self._repository.rename_category(
            category, self._valid_name(name, catalog, renamed=category)
        )

    def delete_category(self, category: Category, replacement: Category) -> None:
        """Delete a category and move its operations and targets to another."""
        catalog = self.catalog()
        self._check_editable(category, catalog)
        if replacement == category or replacement not in catalog:
            raise CategoryError(_("Choose another category to move them to."))
        self._repository.delete_category(category, replacement)

    @staticmethod
    def _check_editable(category: Category, catalog: CategoryCatalog) -> None:
        if category not in catalog:
            raise CategoryError(_("This category no longer exists."))
        if category == Category.UNCATEGORIZED:
            raise CategoryError(_("This category cannot be changed."))

    @staticmethod
    def _valid_name(
        name: str, catalog: CategoryCatalog, renamed: Category | None = None
    ) -> str:
        if not (label := name.strip()):
            raise CategoryError(_("Give the category a name."))
        if len(label) > NAME_MAX_LENGTH:
            raise CategoryError(_("Give the category a shorter name."))
        if catalog.find_by_name(label) not in (None, renamed):
            raise CategoryError(_("A category already has this name."))
        return label
