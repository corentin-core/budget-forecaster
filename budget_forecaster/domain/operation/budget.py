"""Module for the budget class."""

import math
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import DateRangeInterface, RecurringDateRange
from budget_forecaster.core.types import BudgetId, Category, IterationDate
from budget_forecaster.domain.operation.operation_range import (
    OperationRange,
    takes_month_amounts,
)
from budget_forecaster.services.operation.operation_matcher import OperationMatcher


class Budget(OperationRange):
    """
    A budget is an amount of money allocated to a category over a period of time.
    It can be periodic or not.
    """

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        record_id: BudgetId | None,
        description: str,
        amount: Amount,
        category: Category,
        date_range: DateRangeInterface,
        iteration_amounts: Mapping[IterationDate, Amount] | None = None,
        month_amounts: Mapping[int, Amount] | None = None,
    ):
        super().__init__(
            description, amount, category, date_range, iteration_amounts, month_amounts
        )
        self._id = record_id
        self._operation_matcher = OperationMatcher(operation_range=self)
        # Only operations strictly in the budget date range will be considered
        # However they can have any amount
        self.set_matcher_params(
            approximation_date_range=timedelta(), approximation_amount_ratio=math.inf
        )

    @property
    def id(self) -> BudgetId | None:
        """The database ID of the budget. None if not persisted yet."""
        return self._id

    @property
    def matcher(self) -> OperationMatcher:
        """The operation matcher of the budget."""
        return self._operation_matcher

    def set_matcher_params(
        self,
        description_hints: set[str] | None = None,
        approximation_date_range: timedelta = timedelta(),
        approximation_amount_ratio: float = math.inf,
    ) -> "Budget":
        """Set the parameters used to match operations to the budget."""
        self.matcher.update_params(
            description_hints, approximation_date_range, approximation_amount_ratio
        )
        return self

    def _check_iteration_amount(
        self, iteration_date: IterationDate, amount: Amount
    ) -> None:
        super()._check_iteration_amount(iteration_date, amount)
        # A linked operation only ever reduces what is left of a budget, so a
        # period of the opposite sign could never be consumed.
        if amount.value != 0 and (amount.value < 0) != (self.amount < 0):
            raise ValueError(
                f"A period of {self.description} must keep the budget's sign"
            )

    def _check_month_amounts(self) -> None:
        super()._check_month_amounts()
        # Same reason as for the amount of a period.
        for month, amount in self.month_amounts.items():
            if amount.value != 0 and (amount.value < 0) != (self.amount < 0):
                raise ValueError(
                    f"Month {month} of {self.description} must keep the budget's sign"
                )

    def split_at(
        self,
        split_date: date,
        new_amount: Amount | None = None,
        new_period: relativedelta | None = None,
        new_duration: relativedelta | None = None,
    ) -> tuple["Budget", "Budget"]:
        """Split this budget at the given date.

        Args:
            split_date: Date from which the new values apply.
            new_amount: New amount for continuation (if None, keeps original).
            new_period: New period for continuation (if None, keeps original).
            new_duration: New duration for continuation (if None, keeps original).

        Returns:
            Tuple of (terminated, continuation) Budgets.

        Raises:
            ValueError: If this budget is not periodic.
        """
        if not isinstance(self.date_range, RecurringDateRange):
            raise ValueError("Cannot split a non-periodic budget")

        terminated_range, continuation_range = self.date_range.split_at(split_date)

        terminated = self.replace(
            date_range=terminated_range,
            iteration_amounts={
                day: value
                for day, value in self.iteration_amounts.items()
                if day < split_date
            },
        )

        amount = new_amount or Amount(self.amount, self.currency)
        dr = continuation_range
        if new_period:
            dr = dr.replace(period=new_period)
        if new_duration:
            base_dr = dr.base_date_range.replace(duration=new_duration)
            dr = dr.replace(start_date=base_dr.start_date)
            # Rebuild with new base date range
            dr = RecurringDateRange(
                base_dr,
                dr.period,
                dr.last_date if dr.last_date < date.max else None,
            )

        continuation = Budget(
            record_id=None,
            description=self.description,
            amount=amount,
            category=self.category,
            date_range=dr,
            iteration_amounts={
                day: value
                for day, value in self.iteration_amounts.items()
                if day >= split_date
            },
            month_amounts=(
                {
                    month: value
                    for month, value in self.month_amounts.items()
                    if value.value == 0 or (value.value < 0) == (amount.value < 0)
                }
                if takes_month_amounts(dr)
                else None
            ),
        ).set_matcher_params(
            description_hints=self.matcher.description_hints,
            approximation_date_range=self.matcher.approximation_date_range,
            approximation_amount_ratio=self.matcher.approximation_amount_ratio,
        )

        return terminated, continuation

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Budget):
            return NotImplemented
        return self._id == other._id and super().__eq__(other)

    def __hash__(self) -> int:
        return hash((self._id, super().__hash__()))

    def replace(self, **kwargs: Any) -> "Budget":
        """Return a new instance of the budget with the given parameters replaced."""
        new_id = kwargs.get("record_id", self.id)
        if new_id is not None and not isinstance(new_id, int):
            raise TypeError(f"record_id must be int or None, got {type(new_id)}")
        new_description = kwargs.get("description", self.description)
        if not isinstance(new_description, str):
            raise TypeError(f"description must be str, got {type(new_description)}")
        new_amount = kwargs.get("amount", Amount(self.amount, self.currency))
        if not isinstance(new_amount, Amount):
            raise TypeError(f"amount must be Amount, got {type(new_amount)}")
        new_category = kwargs.get("category", self.category)
        if not isinstance(new_category, Category):
            raise TypeError(f"category must be Category, got {type(new_category)}")
        new_date_range = kwargs.get("date_range", self.date_range)
        if not isinstance(new_date_range, DateRangeInterface):
            raise TypeError(
                f"date_range must be DateRangeInterface, got {type(new_date_range)}"
            )
        return Budget(
            record_id=new_id,
            description=new_description,
            amount=new_amount,
            category=new_category,
            date_range=new_date_range,
            iteration_amounts=kwargs.get("iteration_amounts", self.iteration_amounts),
            month_amounts=kwargs.get("month_amounts", self.month_amounts),
        ).set_matcher_params(
            description_hints=self.matcher.description_hints,
            approximation_date_range=self.matcher.approximation_date_range,
            approximation_amount_ratio=self.matcher.approximation_amount_ratio,
        )
