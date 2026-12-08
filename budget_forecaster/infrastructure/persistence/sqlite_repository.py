"""SQLite repository for account data persistence."""

# pylint: disable=too-many-arguments,too-many-positional-arguments
# pylint: disable=too-many-public-methods,too-many-lines

import functools
import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Concatenate, Iterable, Iterator, ParamSpec, Self, TypeVar

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import (
    DateRange,
    DateRangeInterface,
    RecurringDateRange,
    RecurringDay,
    SingleDay,
)
from budget_forecaster.core.types import (
    Category,
    CategorySource,
    IterationAction,
    IterationDate,
    LinkType,
    OperationId,
    SyncRun,
    SyncRunStatus,
    SyncSource,
    TargetId,
)
from budget_forecaster.domain.account.account import Account
from budget_forecaster.domain.category.category_catalog import CategoryEntry
from budget_forecaster.domain.operation.budget import Budget
from budget_forecaster.domain.operation.historic_operation import HistoricOperation
from budget_forecaster.domain.operation.iteration_resolution import IterationResolution
from budget_forecaster.domain.operation.operation_link import OperationLink
from budget_forecaster.domain.operation.planned_operation import PlannedOperation
from budget_forecaster.exceptions import (
    AccountNotFoundError,
    BudgetNotFoundError,
    PersistenceError,
    PlannedOperationNotFoundError,
)
from budget_forecaster.infrastructure.persistence.migrations import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
)
from budget_forecaster.infrastructure.persistence.repository_interface import (
    RepositoryInterface,
)

logger = logging.getLogger(__name__)

P = ParamSpec("P")
R = TypeVar("R")


def _atomic(
    method: Callable[Concatenate["SqliteRepository", P], R]
) -> Callable[Concatenate["SqliteRepository", P], R]:
    """Run the repository method inside a transaction."""

    @functools.wraps(method)
    def wrapper(self: "SqliteRepository", *args: P.args, **kwargs: P.kwargs) -> R:
        with self.transaction():
            return method(self, *args, **kwargs)

    return wrapper


class SqliteRepository(RepositoryInterface):
    """Repository for persisting account data in SQLite."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._connection: sqlite3.Connection | None = None
        self._transaction_depth = 0

    def _get_connection(self) -> sqlite3.Connection:
        """Get or create a database connection."""
        if self._connection is None:
            self._connection = sqlite3.connect(self._db_path)
            self._connection.row_factory = sqlite3.Row
        return self._connection

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the block's writes as one transaction, rolled back on any error.

        Every writing method runs in one, so a write that fails midway never
        leaves half of it stored. Nested blocks join the outermost one: an error
        caught inside the outer block does not undo the inner block's writes.
        """
        conn = self._get_connection()
        if outermost := self._transaction_depth == 0:
            conn.execute("BEGIN IMMEDIATE")
        self._transaction_depth += 1
        try:
            yield
            if outermost:
                conn.commit()
        except BaseException:
            if outermost:
                conn.rollback()
            raise
        finally:
            self._transaction_depth -= 1

    def _get_schema_version(self) -> int:
        """Get the current schema version from the database."""
        conn = self._get_connection()
        try:
            cursor = conn.execute("SELECT version FROM schema_version LIMIT 1")
            row = cursor.fetchone()
            return row["version"] if row else 0
        except sqlite3.OperationalError:
            # Table doesn't exist yet
            return 0

    def _set_schema_version(self, version: int) -> None:
        """Set the schema version in the database."""
        conn = self._get_connection()
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
        conn.commit()

    def initialize(self) -> None:
        """Initialize the database and run migrations if needed."""
        if (current_version := self._get_schema_version()) >= CURRENT_SCHEMA_VERSION:
            return

        conn = self._get_connection()

        # Apply migrations in order. The registry is validated as a contiguous
        # chain at import time, so every version in this range is present.
        for target_version in range(current_version + 1, CURRENT_SCHEMA_VERSION + 1):
            migration = MIGRATIONS[target_version]
            logger.info("Applying migration to schema version %d", target_version)

            if isinstance(migration, str):
                conn.executescript(migration)
            else:
                migration(conn)

            self._set_schema_version(target_version)

        logger.info("Database schema is at version %d", CURRENT_SCHEMA_VERSION)

    def close(self) -> None:
        """Close the database connection."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Self:
        """Enter the context manager."""
        self.initialize()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Exit the context manager."""
        self.close()

    # Aggregated Account methods

    def get_aggregated_account_name(self) -> str | None:
        """Get the aggregated account name."""
        conn = self._get_connection()
        cursor = conn.execute("SELECT name FROM aggregated_accounts LIMIT 1")
        row = cursor.fetchone()
        return row["name"] if row else None

    @_atomic
    def set_aggregated_account_name(self, name: str) -> None:
        """Set or update the aggregated account name."""
        conn = self._get_connection()
        if self.get_aggregated_account_name() is None:
            conn.execute("INSERT INTO aggregated_accounts (name) VALUES (?)", (name,))
        else:
            conn.execute("UPDATE aggregated_accounts SET name = ?", (name,))

    # Account methods

    def get_all_accounts(self) -> tuple[Account, ...]:
        """Get all accounts with their operations."""
        conn = self._get_connection()
        cursor = conn.execute(
            "SELECT id, name, balance, currency, balance_date, external_id "
            "FROM accounts"
        )
        accounts = []
        for row in cursor.fetchall():
            operations = self._get_operations_for_account(row["id"])
            accounts.append(
                Account(
                    name=row["name"],
                    balance=row["balance"],
                    currency=row["currency"],
                    balance_date=date.fromisoformat(row["balance_date"]),
                    operations=tuple(operations),
                    external_id=row["external_id"],
                )
            )
        return tuple(accounts)

    def get_account_by_name(self, name: str) -> Account:
        """Get an account by name."""
        conn = self._get_connection()
        cursor = conn.execute(
            "SELECT id, name, balance, currency, balance_date, external_id "
            "FROM accounts WHERE name = ?",
            (name,),
        )
        if (row := cursor.fetchone()) is None:
            raise AccountNotFoundError(name)
        operations = self._get_operations_for_account(row["id"])
        return Account(
            name=row["name"],
            balance=row["balance"],
            currency=row["currency"],
            balance_date=date.fromisoformat(row["balance_date"]),
            operations=tuple(operations),
            external_id=row["external_id"],
        )

    def _get_account_id(self, name: str) -> int | None:
        """Get the account id by name."""
        conn = self._get_connection()
        cursor = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,))
        row = cursor.fetchone()
        return row["id"] if row else None

    @_atomic
    def upsert_account(self, account: Account) -> None:
        """Insert or update an account."""
        conn = self._get_connection()

        if (existing_id := self._get_account_id(account.name)) is None:
            # Get aggregated account id
            cursor = conn.execute("SELECT id FROM aggregated_accounts LIMIT 1")
            agg_row = cursor.fetchone()
            agg_id = agg_row["id"] if agg_row else 1

            cursor = conn.execute(
                """INSERT INTO accounts
                   (aggregated_account_id, name, balance, currency, balance_date,
                    external_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    agg_id,
                    account.name,
                    account.balance,
                    account.currency,
                    account.balance_date.isoformat(),
                    account.external_id,
                ),
            )
            if cursor.lastrowid is None:
                raise PersistenceError("Failed to insert account")
            account_id = cursor.lastrowid
        else:
            conn.execute(
                """UPDATE accounts
                   SET balance = ?, currency = ?, balance_date = ?, external_id = ?
                   WHERE id = ?""",
                (
                    account.balance,
                    account.currency,
                    account.balance_date.isoformat(),
                    account.external_id,
                    existing_id,
                ),
            )
            account_id = existing_id
            # Delete existing operations to replace them
            conn.execute("DELETE FROM operations WHERE account_id = ?", (account_id,))

        # Insert operations
        self._insert_operations(account_id, account.operations)

    def _insert_operations(
        self, account_id: int, operations: Iterable[HistoricOperation]
    ) -> None:
        """Insert operations for an account."""
        conn = self._get_connection()
        conn.executemany(
            """INSERT INTO operations
               (unique_id, account_id, description, category, date, amount, currency,
                source_ref, category_source, note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    op.unique_id,
                    account_id,
                    op.description,
                    op.category,
                    op.operation_date.isoformat(),
                    op.amount,
                    op.currency,
                    op.source_ref,
                    op.category_source,
                    op.note,
                )
                for op in operations
            ],
        )

    def _get_operations_for_account(self, account_id: int) -> list[HistoricOperation]:
        """Get all operations for an account."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT unique_id, description, category, date, amount, currency,
                      source_ref, category_source, note
               FROM operations WHERE account_id = ?
               ORDER BY date DESC""",
            (account_id,),
        )
        return [
            HistoricOperation(
                unique_id=row["unique_id"],
                description=row["description"],
                category=Category(row["category"]),
                operation_date=date.fromisoformat(row["date"]),
                amount=Amount(row["amount"], row["currency"]),
                source_ref=row["source_ref"],
                category_source=(
                    CategorySource(row["category_source"])
                    if row["category_source"] is not None
                    else None
                ),
                note=row["note"],
            )
            for row in cursor.fetchall()
        ]

    # Operation methods

    @_atomic
    def update_operation(self, operation: HistoricOperation) -> None:
        """Update a single operation."""
        conn = self._get_connection()
        conn.execute(
            """UPDATE operations
               SET description = ?, category = ?, category_source = ?, date = ?,
                   amount = ?, currency = ?, note = ?
               WHERE unique_id = ?""",
            (
                operation.description,
                operation.category,
                operation.category_source,
                operation.operation_date.isoformat(),
                operation.amount,
                operation.currency,
                operation.note,
                operation.unique_id,
            ),
        )

    def operation_exists(self, unique_id: int) -> bool:
        """Check if an operation exists."""
        conn = self._get_connection()
        cursor = conn.execute(
            "SELECT 1 FROM operations WHERE unique_id = ?", (unique_id,)
        )
        return cursor.fetchone() is not None

    # Budget methods

    def get_all_budgets(self) -> tuple[Budget, ...]:
        """Get all budgets."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, description, amount, currency, category, start_date,
               duration_value, duration_unit, period_value, period_unit, end_date
               FROM budgets ORDER BY start_date"""
        )
        amounts = self._iteration_amounts_by_target(LinkType.BUDGET)
        profiles = self._month_amounts_by_target(LinkType.BUDGET)
        return tuple(
            self._row_to_budget(
                row, amounts.get(row["id"], {}), profiles.get(row["id"], {})
            )
            for row in cursor.fetchall()
        )

    def get_budget_by_id(self, budget_id: int) -> Budget:
        """Get a budget by id."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, description, amount, currency, category, start_date,
               duration_value, duration_unit, period_value, period_unit, end_date
               FROM budgets WHERE id = ?""",
            (budget_id,),
        )
        if (row := cursor.fetchone()) is None:
            raise BudgetNotFoundError(budget_id)
        amounts = self._iteration_amounts_by_target(LinkType.BUDGET, budget_id)
        profiles = self._month_amounts_by_target(LinkType.BUDGET, budget_id)
        return self._row_to_budget(
            row, amounts.get(budget_id, {}), profiles.get(budget_id, {})
        )

    @_atomic
    def upsert_budget(self, budget: Budget) -> int:
        """Insert or update a budget. Returns the budget id."""
        conn = self._get_connection()
        date_range_data = self._serialize_budget_date_range(budget.date_range)

        if budget.id is not None:
            # Update existing
            conn.execute(
                """UPDATE budgets SET description = ?, amount = ?, currency = ?,
                   category = ?, start_date = ?, duration_value = ?, duration_unit = ?,
                   period_value = ?, period_unit = ?, end_date = ?
                   WHERE id = ?""",
                (
                    budget.description,
                    budget.amount,
                    budget.currency,
                    budget.category,
                    date_range_data["start_date"],
                    date_range_data["duration_value"],
                    date_range_data["duration_unit"],
                    date_range_data["period_value"],
                    date_range_data["period_unit"],
                    date_range_data["end_date"],
                    budget.id,
                ),
            )
            self._write_month_amounts(LinkType.BUDGET, budget.id, budget)
            return budget.id
        # Insert new
        cursor = conn.execute(
            """INSERT INTO budgets (description, amount, currency, category,
               start_date, duration_value, duration_unit, period_value,
               period_unit, end_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                budget.description,
                budget.amount,
                budget.currency,
                budget.category,
                date_range_data["start_date"],
                date_range_data["duration_value"],
                date_range_data["duration_unit"],
                date_range_data["period_value"],
                date_range_data["period_unit"],
                date_range_data["end_date"],
            ),
        )
        if cursor.lastrowid is None:
            raise PersistenceError("Failed to insert budget")
        self._write_month_amounts(LinkType.BUDGET, cursor.lastrowid, budget)
        return cursor.lastrowid

    @_atomic
    def delete_budget(self, budget_id: int) -> None:
        """Delete a budget, the amounts of its iterations and its profile."""
        conn = self._get_connection()
        conn.execute(
            "DELETE FROM iteration_amounts WHERE target_type = ? AND target_id = ?",
            (LinkType.BUDGET.value, budget_id),
        )
        conn.execute(
            "DELETE FROM month_amounts WHERE target_type = ? AND target_id = ?",
            (LinkType.BUDGET.value, budget_id),
        )
        conn.execute("DELETE FROM budgets WHERE id = ?", (budget_id,))

    def _row_to_budget(
        self,
        row: sqlite3.Row,
        iteration_amounts: dict[IterationDate, float],
        month_amounts: dict[int, float],
    ) -> Budget:
        """Convert a database row to a Budget object."""
        dr = self._deserialize_budget_date_range(
            start_date=date.fromisoformat(row["start_date"]),
            duration_value=row["duration_value"],
            duration_unit=row["duration_unit"],
            period_value=row["period_value"],
            period_unit=row["period_unit"],
            end_date=(date.fromisoformat(row["end_date"]) if row["end_date"] else None),
        )
        return Budget(
            record_id=row["id"],
            description=row["description"],
            amount=Amount(row["amount"], row["currency"]),
            category=Category(row["category"]),
            date_range=dr,
            iteration_amounts={
                day: Amount(value, row["currency"])
                for day, value in iteration_amounts.items()
            },
            month_amounts={
                month: Amount(value, row["currency"])
                for month, value in month_amounts.items()
            },
        )

    # Planned Operation methods

    def get_all_planned_operations(self) -> tuple[PlannedOperation, ...]:
        """Get all planned operations."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, description, amount, currency, category, start_date,
               period_value, period_unit, end_date, description_hints,
               approximation_date_days, approximation_amount_ratio
               FROM planned_operations ORDER BY start_date"""
        )
        amounts = self._iteration_amounts_by_target(LinkType.PLANNED_OPERATION)
        profiles = self._month_amounts_by_target(LinkType.PLANNED_OPERATION)
        return tuple(
            self._row_to_planned_operation(
                row, amounts.get(row["id"], {}), profiles.get(row["id"], {})
            )
            for row in cursor.fetchall()
        )

    def get_planned_operation_by_id(self, op_id: int) -> PlannedOperation:
        """Get a planned operation by id."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, description, amount, currency, category, start_date,
               period_value, period_unit, end_date, description_hints,
               approximation_date_days, approximation_amount_ratio
               FROM planned_operations WHERE id = ?""",
            (op_id,),
        )
        if (row := cursor.fetchone()) is None:
            raise PlannedOperationNotFoundError(op_id)
        amounts = self._iteration_amounts_by_target(LinkType.PLANNED_OPERATION, op_id)
        profiles = self._month_amounts_by_target(LinkType.PLANNED_OPERATION, op_id)
        return self._row_to_planned_operation(
            row, amounts.get(op_id, {}), profiles.get(op_id, {})
        )

    @_atomic
    def upsert_planned_operation(self, op: PlannedOperation) -> int:
        """Insert or update a planned operation. Returns the operation id."""
        conn = self._get_connection()
        date_range_data = self._serialize_planned_op_date_range(op.date_range)
        hints = (
            json.dumps(list(op.matcher.description_hints))
            if op.matcher.description_hints
            else None
        )
        approx_days = int(op.matcher.approximation_date_range.total_seconds() / 86400)

        if op.id is not None:
            # Update existing
            conn.execute(
                """UPDATE planned_operations SET description = ?, amount = ?,
                   currency = ?, category = ?, start_date = ?, period_value = ?,
                   period_unit = ?, end_date = ?, description_hints = ?,
                   approximation_date_days = ?, approximation_amount_ratio = ?
                   WHERE id = ?""",
                (
                    op.description,
                    op.amount,
                    op.currency,
                    op.category,
                    date_range_data["start_date"],
                    date_range_data["period_value"],
                    date_range_data["period_unit"],
                    date_range_data["end_date"],
                    hints,
                    approx_days,
                    op.matcher.approximation_amount_ratio,
                    op.id,
                ),
            )
            self._write_month_amounts(LinkType.PLANNED_OPERATION, op.id, op)
            return op.id
        # Insert new
        cursor = conn.execute(
            """INSERT INTO planned_operations (description, amount, currency,
               category, start_date, period_value, period_unit, end_date,
               description_hints, approximation_date_days, approximation_amount_ratio)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                op.description,
                op.amount,
                op.currency,
                op.category,
                date_range_data["start_date"],
                date_range_data["period_value"],
                date_range_data["period_unit"],
                date_range_data["end_date"],
                hints,
                approx_days,
                op.matcher.approximation_amount_ratio,
            ),
        )
        if cursor.lastrowid is None:
            raise PersistenceError("Failed to insert planned operation")
        self._write_month_amounts(LinkType.PLANNED_OPERATION, cursor.lastrowid, op)
        return cursor.lastrowid

    @_atomic
    def delete_planned_operation(self, op_id: int) -> None:
        """Delete a planned operation, its iteration decisions, amounts and profile."""
        conn = self._get_connection()
        # The schema declares ON DELETE CASCADE, but SQLite only honours it with
        # PRAGMA foreign_keys ON, which this connection does not set.
        conn.execute(
            "DELETE FROM iteration_resolutions WHERE planned_operation_id = ?", (op_id,)
        )
        conn.execute(
            "DELETE FROM iteration_amounts WHERE target_type = ? AND target_id = ?",
            (LinkType.PLANNED_OPERATION.value, op_id),
        )
        conn.execute(
            "DELETE FROM month_amounts WHERE target_type = ? AND target_id = ?",
            (LinkType.PLANNED_OPERATION.value, op_id),
        )
        conn.execute("DELETE FROM planned_operations WHERE id = ?", (op_id,))

    def _row_to_planned_operation(
        self,
        row: sqlite3.Row,
        iteration_amounts: dict[IterationDate, float],
        month_amounts: dict[int, float],
    ) -> PlannedOperation:
        """Convert a database row to a PlannedOperation object."""
        dr = self._deserialize_planned_op_date_range(
            start_date=date.fromisoformat(row["start_date"]),
            period_value=row["period_value"],
            period_unit=row["period_unit"],
            end_date=(date.fromisoformat(row["end_date"]) if row["end_date"] else None),
        )
        if hints_str := row["description_hints"]:
            # Support both JSON (new) and semicolon-delimited (legacy) formats
            if hints_str.startswith("["):
                hints = set(json.loads(hints_str))
            else:
                hints = set(hints_str.split(";"))
        else:
            hints = set()

        op = PlannedOperation(
            record_id=row["id"],
            description=row["description"],
            amount=Amount(row["amount"], row["currency"]),
            category=Category(row["category"]),
            date_range=dr,
            iteration_amounts={
                day: Amount(value, row["currency"])
                for day, value in iteration_amounts.items()
            },
            month_amounts={
                month: Amount(value, row["currency"])
                for month, value in month_amounts.items()
            },
        )
        op.set_matcher_params(
            description_hints=hints,
            approximation_date_range=timedelta(days=row["approximation_date_days"]),
            approximation_amount_ratio=row["approximation_amount_ratio"],
        )
        return op

    # DateRange serialization helpers

    def _relativedelta_to_db(self, rd: relativedelta) -> tuple[int, str]:
        """Convert relativedelta to (value, unit) for database storage.

        Note: relativedelta.weeks is a computed property (days // 7), so we must
        check rd.days BEFORE rd.weeks to avoid losing precision.
        """
        if rd.years:
            return (rd.years, "years")
        if rd.months:
            return (rd.months, "months")
        if rd.days:
            # Check days before weeks because rd.weeks is computed as days // 7
            return (rd.days, "days")
        if rd.weeks:
            # Only reached if explicitly set as weeks with no days
            return (rd.weeks * 7, "days")
        # Default to days=0
        return (0, "days")

    def _db_to_relativedelta(
        self, value: int | None, unit: str | None
    ) -> relativedelta:
        """Convert (value, unit) from database to relativedelta."""
        if value is None or unit is None:
            return relativedelta()
        if unit == "years":
            return relativedelta(years=value)
        if unit == "months":
            return relativedelta(months=value)
        if unit == "weeks":
            return relativedelta(weeks=value)
        return relativedelta(days=value)

    def _serialize_budget_date_range(self, date_range: DateRangeInterface) -> dict:
        """Serialize a budget date range to database fields."""
        result: dict = {
            "start_date": date_range.start_date.isoformat(),
            "duration_value": None,
            "duration_unit": None,
            "period_value": None,
            "period_unit": None,
            "end_date": None,
        }

        if isinstance(date_range, RecurringDateRange):
            # Get duration from base date range
            dur_val, dur_unit = self._relativedelta_to_db(date_range.duration)
            result["duration_value"] = dur_val
            result["duration_unit"] = dur_unit
            # Get period
            per_val, per_unit = self._relativedelta_to_db(date_range.period)
            result["period_value"] = per_val
            result["period_unit"] = per_unit
            # Get end date
            if date_range.last_date != date.max:
                result["end_date"] = date_range.last_date.isoformat()
        elif isinstance(date_range, DateRange):
            # Get the relativedelta duration
            dur_val, dur_unit = self._relativedelta_to_db(date_range.duration)
            result["duration_value"] = dur_val
            result["duration_unit"] = dur_unit

        return result

    def _deserialize_budget_date_range(
        self,
        start_date: date,
        duration_value: int | None,
        duration_unit: str | None,
        period_value: int | None,
        period_unit: str | None,
        end_date: date | None,
    ) -> DateRangeInterface:
        """Deserialize budget date range from database fields."""
        duration = self._db_to_relativedelta(duration_value, duration_unit)
        inner_range = DateRange(start_date, duration)

        if period_value is not None and period_unit is not None:
            period = self._db_to_relativedelta(period_value, period_unit)
            expiration = end_date if end_date else date.max
            return RecurringDateRange(inner_range, period, expiration)

        return inner_range

    def _serialize_planned_op_date_range(self, date_range: DateRangeInterface) -> dict:
        """Serialize a planned operation date range to database fields."""
        result: dict = {
            "start_date": date_range.start_date.isoformat(),
            "period_value": None,
            "period_unit": None,
            "end_date": None,
        }

        if isinstance(date_range, RecurringDay):
            # period is inherited from RecurringDateRange
            per_val, per_unit = self._relativedelta_to_db(date_range.period)
            result["period_value"] = per_val
            result["period_unit"] = per_unit
            if date_range.last_date != date.max:
                result["end_date"] = date_range.last_date.isoformat()

        return result

    def _deserialize_planned_op_date_range(
        self,
        start_date: date,
        period_value: int | None,
        period_unit: str | None,
        end_date: date | None,
    ) -> SingleDay | RecurringDay:
        """Deserialize planned operation date range from database fields."""
        if period_value is not None and period_unit is not None:
            period = self._db_to_relativedelta(period_value, period_unit)
            expiration = end_date if end_date else date.max
            return RecurringDay(start_date, period, expiration)

        return SingleDay(start_date)

    # Operation Link methods

    def get_link_for_operation(
        self, operation_unique_id: OperationId
    ) -> OperationLink | None:
        """Get the link for a historic operation, if any."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, operation_unique_id, target_type, target_id, iteration_date,
               is_manual, notes
               FROM operation_links WHERE operation_unique_id = ?""",
            (operation_unique_id,),
        )
        if (row := cursor.fetchone()) is None:
            return None
        return self._row_to_operation_link(row)

    def get_all_links(self) -> tuple[OperationLink, ...]:
        """Get all operation links."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, operation_unique_id, target_type, target_id, iteration_date,
               is_manual, notes
               FROM operation_links
               ORDER BY target_type, target_id, iteration_date"""
        )
        return tuple(self._row_to_operation_link(row) for row in cursor.fetchall())

    def get_links_for_planned_operation(
        self, planned_op_id: int
    ) -> tuple[OperationLink, ...]:
        """Get all links targeting a planned operation."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, operation_unique_id, target_type, target_id, iteration_date,
               is_manual, notes
               FROM operation_links
               WHERE target_type = ? AND target_id = ?
               ORDER BY iteration_date""",
            (LinkType.PLANNED_OPERATION, planned_op_id),
        )
        return tuple(self._row_to_operation_link(row) for row in cursor.fetchall())

    def get_links_for_budget(self, budget_id: int) -> tuple[OperationLink, ...]:
        """Get all links targeting a budget."""
        conn = self._get_connection()
        cursor = conn.execute(
            """SELECT id, operation_unique_id, target_type, target_id, iteration_date,
               is_manual, notes
               FROM operation_links
               WHERE target_type = ? AND target_id = ?
               ORDER BY iteration_date""",
            (LinkType.BUDGET, budget_id),
        )
        return tuple(self._row_to_operation_link(row) for row in cursor.fetchall())

    @_atomic
    def upsert_link(self, link: OperationLink) -> None:
        """Insert or update a link, preserving the id on update."""
        conn = self._get_connection()
        conn.execute(
            """INSERT INTO operation_links
               (operation_unique_id, target_type, target_id, iteration_date, is_manual, notes)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(operation_unique_id) DO UPDATE SET
                   target_type = excluded.target_type,
                   target_id = excluded.target_id,
                   iteration_date = excluded.iteration_date,
                   is_manual = excluded.is_manual,
                   notes = excluded.notes""",
            (
                link.operation_unique_id,
                link.target_type,
                link.target_id,
                link.iteration_date.isoformat(),
                link.is_manual,
                link.notes,
            ),
        )

    @_atomic
    def delete_link(self, operation_unique_id: OperationId) -> None:
        """Delete the link for an operation."""
        conn = self._get_connection()
        conn.execute(
            "DELETE FROM operation_links WHERE operation_unique_id = ?",
            (operation_unique_id,),
        )

    @_atomic
    def delete_automatic_links_for_target(
        self, target_type: LinkType, target_id: TargetId
    ) -> None:
        """Delete all automatic links for a given target."""
        conn = self._get_connection()
        conn.execute(
            """DELETE FROM operation_links
               WHERE target_type = ? AND target_id = ? AND is_manual = FALSE""",
            (target_type, target_id),
        )

    @_atomic
    def delete_links_for_target(
        self, target_type: LinkType, target_id: TargetId
    ) -> None:
        """Delete all links for a given target (both manual and automatic)."""
        conn = self._get_connection()
        conn.execute(
            """DELETE FROM operation_links
               WHERE target_type = ? AND target_id = ?""",
            (target_type, target_id),
        )

    # Category methods

    def get_categories(self) -> tuple[CategoryEntry, ...]:
        """Get every category with the name the user gave it."""
        conn = self._get_connection()
        rows = conn.execute("SELECT key, label FROM categories ORDER BY rowid")
        return tuple(CategoryEntry(Category(row["key"]), row["label"]) for row in rows)

    @_atomic
    def add_category(self, entry: CategoryEntry) -> None:
        """Store a new category."""
        conn = self._get_connection()
        conn.execute(
            "INSERT INTO categories (key, label) VALUES (?, ?)",
            (entry.category, entry.label),
        )

    @_atomic
    def rename_category(self, category: Category, label: str) -> None:
        """Give a category a new name."""
        conn = self._get_connection()
        conn.execute("UPDATE categories SET label = ? WHERE key = ?", (label, category))

    @_atomic
    def delete_category(self, category: Category, replacement: Category) -> None:
        """Delete a category, moving everything filed under it to another."""
        conn = self._get_connection()
        for statement in (
            "UPDATE operations SET category = ? WHERE category = ?",
            "UPDATE planned_operations SET category = ? WHERE category = ?",
            "UPDATE budgets SET category = ? WHERE category = ?",
        ):
            conn.execute(statement, (replacement, category))
        conn.execute("DELETE FROM categories WHERE key = ?", (category,))

    # Settings methods

    def get_setting(self, key: str) -> str | None:
        """Get a setting value by key.

        Args:
            key: The setting key.

        Returns:
            The setting value, or None if the key does not exist.
        """
        conn = self._get_connection()
        cursor = conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row["value"] if row else None

    @_atomic
    def set_setting(self, key: str, value: str) -> None:
        """Set a setting value (insert or update).

        Args:
            key: The setting key.
            value: The setting value.
        """
        conn = self._get_connection()
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )

    # Sync-run methods

    @_atomic
    def add_sync_run(self, run: SyncRun) -> None:
        """Record one bank-sync run (success or failure)."""
        conn = self._get_connection()
        conn.execute(
            """INSERT INTO sync_runs
                   (ran_at, status, new_count, duplicate_count, balance, error, source)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                run.ran_at.isoformat(),
                run.status.value,
                run.new_count,
                run.duplicate_count,
                run.balance,
                run.error,
                run.source.value,
            ),
        )

    def get_recent_sync_runs(
        self, limit: int, source: SyncSource | None = None
    ) -> tuple[SyncRun, ...]:
        """Get the most recent sync runs, newest first, optionally by source."""
        conn = self._get_connection()
        base = (
            "SELECT ran_at, status, new_count, duplicate_count, balance, error, source "
            "FROM sync_runs"
        )
        if source is None:
            cursor = conn.execute(f"{base} ORDER BY id DESC LIMIT ?", (limit,))
        else:
            cursor = conn.execute(
                f"{base} WHERE source = ? ORDER BY id DESC LIMIT ?",
                (source.value, limit),
            )
        return tuple(
            SyncRun(
                ran_at=datetime.fromisoformat(row["ran_at"]),
                status=SyncRunStatus(row["status"]),
                new_count=row["new_count"],
                duplicate_count=row["duplicate_count"],
                balance=row["balance"],
                error=row["error"],
                source=SyncSource(row["source"]),
            )
            for row in cursor.fetchall()
        )

    # Iteration resolution methods

    @_atomic
    def upsert_iteration_resolution(self, resolution: IterationResolution) -> None:
        """Store the decision about an iteration, replacing any previous one."""
        conn = self._get_connection()
        conn.execute(
            """INSERT INTO iteration_resolutions
                   (planned_operation_id, iteration_date, action, postponed_to,
                    note, decided_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(planned_operation_id, iteration_date) DO UPDATE SET
                   action = excluded.action,
                   postponed_to = excluded.postponed_to,
                   note = excluded.note,
                   decided_at = excluded.decided_at""",
            (
                resolution.planned_operation_id,
                resolution.iteration_date.isoformat(),
                resolution.action.value,
                resolution.postponed_to.isoformat()
                if resolution.postponed_to
                else None,
                resolution.note,
                (resolution.decided_at or datetime.now(timezone.utc)).isoformat(),
            ),
        )

    def get_iteration_resolutions(
        self, planned_operation_id: int | None = None
    ) -> tuple[IterationResolution, ...]:
        """Get stored decisions, oldest iteration first."""
        conn = self._get_connection()
        base = (
            "SELECT planned_operation_id, iteration_date, action, postponed_to, "
            "note, decided_at FROM iteration_resolutions"
        )
        if planned_operation_id is None:
            cursor = conn.execute(f"{base} ORDER BY iteration_date")
        else:
            cursor = conn.execute(
                f"{base} WHERE planned_operation_id = ? ORDER BY iteration_date",
                (planned_operation_id,),
            )
        return tuple(
            IterationResolution(
                planned_operation_id=row["planned_operation_id"],
                iteration_date=date.fromisoformat(row["iteration_date"]),
                action=IterationAction(row["action"]),
                postponed_to=(
                    date.fromisoformat(row["postponed_to"])
                    if row["postponed_to"]
                    else None
                ),
                note=row["note"],
                decided_at=datetime.fromisoformat(row["decided_at"]),
            )
            for row in cursor.fetchall()
        )

    @_atomic
    def delete_iteration_resolution(
        self, planned_operation_id: int, iteration_date: date
    ) -> None:
        """Delete the decision about an iteration."""
        conn = self._get_connection()
        conn.execute(
            "DELETE FROM iteration_resolutions "
            "WHERE planned_operation_id = ? AND iteration_date = ?",
            (planned_operation_id, iteration_date.isoformat()),
        )

    # Iteration amount methods

    @_atomic
    def upsert_iteration_amount(
        self,
        target_type: LinkType,
        target_id: TargetId,
        iteration_date: IterationDate,
        amount: float,
    ) -> None:
        """Store the amount of one iteration, replacing any previous one."""
        conn = self._get_connection()
        conn.execute(
            """INSERT INTO iteration_amounts
                   (target_type, target_id, iteration_date, amount)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(target_type, target_id, iteration_date) DO UPDATE SET
                   amount = excluded.amount""",
            (target_type.value, target_id, iteration_date.isoformat(), amount),
        )

    @_atomic
    def delete_iteration_amount(
        self, target_type: LinkType, target_id: TargetId, iteration_date: IterationDate
    ) -> None:
        """Delete the amount of one iteration."""
        conn = self._get_connection()
        conn.execute(
            "DELETE FROM iteration_amounts "
            "WHERE target_type = ? AND target_id = ? AND iteration_date = ?",
            (target_type.value, target_id, iteration_date.isoformat()),
        )

    def _iteration_amounts_by_target(
        self, target_type: LinkType, target_id: TargetId | None = None
    ) -> dict[TargetId, dict[IterationDate, float]]:
        """The stored iteration amounts of one kind of target, by target id."""
        conn = self._get_connection()
        query = (
            "SELECT target_id, iteration_date, amount FROM iteration_amounts "
            "WHERE target_type = ?"
        )
        params: tuple[str | int, ...] = (target_type.value,)
        if target_id is not None:
            query += " AND target_id = ?"
            params += (target_id,)
        amounts: dict[TargetId, dict[IterationDate, float]] = {}
        for row in conn.execute(query, params).fetchall():
            amounts.setdefault(row["target_id"], {})[
                date.fromisoformat(row["iteration_date"])
            ] = row["amount"]
        return amounts

    def _write_month_amounts(
        self,
        target_type: LinkType,
        target_id: TargetId,
        target: Budget | PlannedOperation,
    ) -> None:
        """Replace the stored yearly profile of a target with its own."""
        conn = self._get_connection()
        conn.execute(
            "DELETE FROM month_amounts WHERE target_type = ? AND target_id = ?",
            (target_type.value, target_id),
        )
        conn.executemany(
            """INSERT INTO month_amounts (target_type, target_id, month, amount)
               VALUES (?, ?, ?, ?)""",
            [
                (target_type.value, target_id, month, amount.value)
                for month, amount in target.month_amounts.items()
            ],
        )

    def _month_amounts_by_target(
        self, target_type: LinkType, target_id: TargetId | None = None
    ) -> dict[TargetId, dict[int, float]]:
        """The stored yearly profiles of one kind of target, by target id."""
        conn = self._get_connection()
        query = (
            "SELECT target_id, month, amount FROM month_amounts WHERE target_type = ?"
        )
        params: tuple[str | int, ...] = (target_type.value,)
        if target_id is not None:
            query += " AND target_id = ?"
            params += (target_id,)
        profiles: dict[TargetId, dict[int, float]] = {}
        for row in conn.execute(query, params).fetchall():
            profiles.setdefault(row["target_id"], {})[row["month"]] = row["amount"]
        return profiles

    # Private helpers

    def _row_to_operation_link(self, row: sqlite3.Row) -> OperationLink:
        """Convert a database row to an OperationLink object."""
        return OperationLink(
            operation_unique_id=row["operation_unique_id"],
            target_type=LinkType(row["target_type"]),
            target_id=row["target_id"],
            iteration_date=date.fromisoformat(row["iteration_date"]),
            is_manual=bool(row["is_manual"]),
            notes=row["notes"],
            link_id=row["id"],
        )
