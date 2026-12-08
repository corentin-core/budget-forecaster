"""Module containing custom types for the budget_forecaster package."""
import enum
from datetime import date, datetime
from typing import Callable, ClassVar, Final, NamedTuple

from budget_forecaster.i18n import _

OperationId = int
"""Unique identifier for a historic operation."""

PlannedOperationId = int
"""Unique identifier for a planned operation."""

BudgetId = int
"""Unique identifier for a budget."""

OperationLinkId = int
"""Unique identifier for an operation link."""

IterationDate = date
"""Date identifying a specific iteration of a planned operation or budget."""

TargetId = PlannedOperationId | BudgetId
"""Identifier for a link target (planned operation or budget)."""

TargetName = str
"""Display name/description of a link target."""


class LinkType(enum.StrEnum):
    """Type of link target."""

    PLANNED_OPERATION = enum.auto()
    BUDGET = enum.auto()


class MatcherKey(NamedTuple):
    """Key identifying a matcher (link type + target id)."""

    link_type: LinkType
    target_id: TargetId


class IterationAction(enum.StrEnum):
    """What the user decided about an iteration no operation ever matched."""

    SKIP = enum.auto()
    POSTPONE = enum.auto()


class IterationState(enum.StrEnum):
    """Derived state of a past iteration no operation matched.

    A future iteration and a matched one have no state: they produce no entry.
    """

    LATE = enum.auto()
    """Due and still expected: counted the day after the balance date."""

    EXPIRED = enum.auto()
    """Overdue beyond the late horizon with no decision: no longer counted."""

    POSTPONED = enum.auto()
    """Moved by the user to a later date, counted there."""

    SKIPPED = enum.auto()
    """Declared as never happening: not counted."""


# Import progress callback type aliases
ImportProgressCurrent = int
"""Current progress count (number of files processed)."""

ImportProgressTotal = int
"""Total number of files to process."""

ImportProgressFilename = str
"""Name of the file currently being processed."""

ImportProgressCallback = Callable[
    [ImportProgressCurrent, ImportProgressTotal, ImportProgressFilename], None
]
"""Callback for import progress updates: (current, total, filename) -> None."""


class ImportStats(NamedTuple):
    """Statistics about an import operation."""

    total_in_file: int
    """Total number of operations in the imported file."""

    new_operations: int
    """Number of new operations added to the database."""

    duplicates_skipped: int
    """Number of duplicate operations that were already in the database."""


class CategorySource(enum.StrEnum):
    """How an operation's category was set.

    Only a manual category is the user's word: the others are guesses the user
    may review, and a guess never overwrites a manual category.
    """

    MANUAL = "manual"
    PLANNED = "planned"
    """Linked to a planned operation or budget, or matched a planned operation's
    hints, amount and date."""

    HISTORY = "history"
    """The user's recent categorizations of the same label all agree."""

    RULE = "rule"
    """A built-in keyword rule, or the bank's own category mapping."""


class SyncRunStatus(enum.StrEnum):
    """Outcome of a bank-sync run."""

    OK = "OK"
    FAILED = "FAILED"


class SyncSource(enum.StrEnum):
    """Which integration produced a sync run."""

    ENABLE_BANKING = "enable_banking"
    SWILE = "swile"


class SyncRun(NamedTuple):
    """One recorded bank-sync run, for in-app alerting and history."""

    ran_at: datetime
    """When the run happened (aware UTC)."""

    status: SyncRunStatus

    new_count: int | None = None
    """New operations added; set on success."""

    duplicate_count: int | None = None
    """Duplicate operations skipped; set on success."""

    balance: float | None = None
    """Account balance after the run; set on success."""

    error: str | None = None
    """Failure description ("ClassName: message"); set on failure."""

    source: SyncSource = SyncSource.ENABLE_BANKING
    """Integration that ran the sync."""


class BudgetColumn(enum.StrEnum):
    """Column names for the per-category monthly budget forecast DataFrame.

    TOTAL_PLANNED aggregates PLANNED_FROM_OPS and PLANNED_FROM_BUDGETS.
    The two sub-columns track the source breakdown (visible in the detail modal).
    """

    TOTAL_PLANNED = "TotalPlanned"
    """Total expected amount (planned operations + budgets)."""

    PLANNED_FROM_OPS = "PlannedFromOps"
    """Planned amount coming from PlannedOperation entries only."""

    PLANNED_FROM_BUDGETS = "PlannedFromBudgets"
    """Planned amount coming from Budget entries only."""

    ACTUAL = "Actual"
    """Realized operations amount (link-aware attribution)."""

    LINKED_ACTUAL = "LinkedActual"
    """Part of Actual from operations linked to a planned operation or a budget."""

    FORECAST = "Forecast"
    """Expected end-of-month total: Actual + not-yet-realized planned."""

    UNREALIZED_INTERNAL = "_Unrealized"
    """Internal accumulator for not-yet-realized planned amounts.

    Used during computation only — removed before building the final DataFrame.
    """


class Category(str):
    """The key of a category, stored on operations, planned operations and budgets.

    Built-in categories are class attributes, such as `Category.GROCERIES`; the
    user creates others. The name shown to the user lives in the database: see
    `CategoryCatalog`.
    """

    __slots__ = ()

    # Uncategorized (default for imports)
    UNCATEGORIZED: ClassVar["Category"]

    # Income
    SALARY: ClassVar["Category"]
    TAX_CREDIT: ClassVar["Category"]
    BENEFITS: ClassVar["Category"]

    # Housing
    HOUSE_LOAN: ClassVar["Category"]
    WORKS_LOAN: ClassVar["Category"]
    RENT: ClassVar["Category"]
    LOAN_INSURANCE: ClassVar["Category"]
    HOUSE_WORKS: ClassVar["Category"]
    FURNITURE: ClassVar["Category"]

    # Investments
    SAVINGS: ClassVar["Category"]

    # Insurance
    CAR_INSURANCE: ClassVar["Category"]
    HOUSE_INSURANCE: ClassVar["Category"]
    OTHER_INSURANCE: ClassVar["Category"]

    # Children
    CHILDCARE: ClassVar["Category"]
    CHILD_SUPPORT: ClassVar["Category"]

    # Leisure
    ENTERTAINMENT: ClassVar["Category"]
    LEISURE: ClassVar["Category"]
    HOLIDAYS: ClassVar["Category"]

    # Utilities
    ELECTRICITY: ClassVar["Category"]
    WATER: ClassVar["Category"]
    INTERNET: ClassVar["Category"]
    PHONE: ClassVar["Category"]

    # Daily life
    GROCERIES: ClassVar["Category"]
    CLOTHING: ClassVar["Category"]
    HEALTH_CARE: ClassVar["Category"]
    CARE: ClassVar["Category"]
    PUBLIC_TRANSPORT: ClassVar["Category"]
    CAR_FUEL: ClassVar["Category"]
    PARKING: ClassVar["Category"]
    TOLL: ClassVar["Category"]
    CAR_MAINTENANCE: ClassVar["Category"]
    CAR_LOAN: ClassVar["Category"]
    GIFTS: ClassVar["Category"]

    # Professional
    PROFESSIONAL_EXPENSES: ClassVar["Category"]

    # Other
    OTHER: ClassVar["Category"]
    CHARITY: ClassVar["Category"]
    BANK_FEES: ClassVar["Category"]
    TAXES: ClassVar["Category"]

    @property
    def builtin_name(self) -> str:
        """The translated name of a built-in category, for one never renamed."""
        return _(self.replace("_", " ").title())


for _builtin in Category.__annotations__:
    setattr(Category, _builtin, Category(_builtin.lower()))

BUILTIN_CATEGORIES: Final[tuple[Category, ...]] = tuple(
    getattr(Category, name) for name in Category.__annotations__
)
"""The categories every database starts with, in declaration order."""
