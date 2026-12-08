"""Module for operation ranges."""
import abc
from collections.abc import Mapping
from datetime import date, datetime
from functools import total_ordering
from types import MappingProxyType
from typing import Any, Self, cast

from dateutil.relativedelta import relativedelta

from budget_forecaster.core.amount import Amount
from budget_forecaster.core.date_range import DateRangeInterface, RecurringDateRange
from budget_forecaster.core.types import Category, IterationDate

MONTHS: tuple[int, ...] = tuple(range(1, 13))
"""The calendar months a yearly profile gives an amount to."""


def period_takes_month_amounts(period: relativedelta) -> bool:
    """Whether a recurrence of this period can have a yearly profile.

    That is a period of one month or less: a longer one has few iterations, and
    each can take its own amount.
    """
    return period.years == 0 and (
        (period.months == 0 and 0 < period.days <= 31)
        or (period.months == 1 and period.days == 0)
    )


def takes_month_amounts(date_range: DateRangeInterface) -> bool:
    """Whether a target on date_range can have a yearly profile."""
    return isinstance(date_range, RecurringDateRange) and period_takes_month_amounts(
        date_range.period
    )


@total_ordering
class OperationRangeInterface(abc.ABC):
    """
    An operation range is an amount of money allocated to
    an operation category and over a given date range.
    """

    @property
    @abc.abstractmethod
    def description(self) -> str:
        """The description of the operation."""

    @property
    @abc.abstractmethod
    def amount(self) -> float:
        """The amount of the operation."""

    @property
    @abc.abstractmethod
    def currency(self) -> str:
        """The currency of the operation."""

    @property
    @abc.abstractmethod
    def category(self) -> Category:
        """The category of the operation."""

    @property
    @abc.abstractmethod
    def date_range(self) -> DateRangeInterface:
        """The date range of the operation."""

    @abc.abstractmethod
    def amount_on_period(self, start_date: date, end_date: date) -> float:
        """Return the amount of the operation on the period."""

    @abc.abstractmethod
    def replace(self, **kwargs: Any) -> "OperationRangeInterface":
        """Return a new instance of the operation range with the given parameters replaced."""

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OperationRangeInterface):
            return NotImplemented
        return (
            self.description == other.description
            and self.amount == other.amount
            and self.currency == other.currency
            and self.category == other.category
            and self.date_range == other.date_range
        )

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, OperationRangeInterface):
            return NotImplemented
        return self.date_range < other.date_range

    def __hash__(self) -> int:
        return hash(
            (
                self.description,
                self.amount,
                self.currency,
                self.category,
                self.date_range,
            )
        )


class OperationRange(OperationRangeInterface):
    """Base class for operation ranges."""

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        description: str,
        amount: Amount,
        category: Category,
        date_range: DateRangeInterface,
        iteration_amounts: Mapping[IterationDate, Amount] | None = None,
        month_amounts: Mapping[int, Amount] | None = None,
    ) -> None:
        """Raises ValueError if month_amounts does not fit the target."""
        self._description = description
        self._amount = amount
        self._category = category
        self._date_range = date_range
        self._iteration_amounts: Mapping[IterationDate, Amount] = MappingProxyType(
            dict(iteration_amounts or {})
        )
        self._month_amounts: Mapping[int, Amount] = MappingProxyType(
            dict(month_amounts or {})
        )
        self._check_month_amounts()

    @property
    def description(self) -> str:
        return self._description

    @property
    def amount(self) -> float:
        return self._amount.value

    @property
    def currency(self) -> str:
        return self._amount.currency

    @property
    def category(self) -> Category:
        return self._category

    @property
    def date_range(self) -> DateRangeInterface:
        return self._date_range

    @property
    def iteration_amounts(self) -> Mapping[IterationDate, Amount]:
        """The amounts that replace the usual one for some iterations, by start date."""
        return self._iteration_amounts

    @property
    def month_amounts(self) -> Mapping[int, Amount]:
        """The yearly profile: the amounts that replace the usual one by calendar
        month, 1 for January."""
        return self._month_amounts

    def usual_amount_of(self, iteration_date: IterationDate) -> float:
        """The amount of the iteration starting on iteration_date, before any
        amount of its own: the one of its month, else the usual one."""
        if (month := self._month_amounts.get(iteration_date.month)) is not None:
            return month.value
        return self.amount

    def amount_of(self, iteration_date: IterationDate) -> float:
        """The amount of the iteration starting on iteration_date."""
        if (stored := self._iteration_amounts.get(iteration_date)) is not None:
            return stored.value
        return self.usual_amount_of(iteration_date)

    def is_zero_iteration(self, iteration_date: IterationDate) -> bool:
        """Whether the iteration was set to zero, so it is not expected at all."""
        return self.amount_of(iteration_date) == 0

    def with_iteration_amount(
        self, iteration_date: IterationDate, amount: Amount
    ) -> Self:
        """Return a copy where the iteration starting on iteration_date has amount.

        An amount equal to the iteration's usual one removes its own amount.

        Raises:
            TypeError: If iteration_date is a datetime.
            ValueError: If the range is not periodic, the date is not an iteration
                start, or the currency differs.
        """
        self._check_iteration_amount(iteration_date, amount)
        amounts = dict(self._iteration_amounts)
        if amount.value == self.usual_amount_of(iteration_date):
            amounts.pop(iteration_date, None)
        else:
            amounts[iteration_date] = amount
        # Every subclass overrides replace to return its own type.
        return cast(Self, self.replace(iteration_amounts=amounts))

    def produces_iteration(self, iteration_date: IterationDate) -> bool:
        """Whether an iteration of the date range starts on iteration_date."""
        for date_range in self.date_range.iterate_over_date_ranges(
            from_date=iteration_date
        ):
            if date_range.start_date == iteration_date:
                return True
            if date_range.start_date > iteration_date:
                return False
        return False

    def _check_iteration_amount(
        self, iteration_date: IterationDate, amount: Amount
    ) -> None:
        # datetime subclasses date: it would type-check, then never match a key.
        if isinstance(iteration_date, datetime):
            raise TypeError("iteration_date must be a date, got a datetime")
        if not isinstance(self.date_range, RecurringDateRange):
            raise ValueError(
                f"Only a recurring target has iterations: {self.description}"
            )
        if not self.produces_iteration(iteration_date):
            raise ValueError(
                f"{self.description} has no iteration starting on {iteration_date}"
            )
        if amount.currency != self.currency:
            raise ValueError(
                f"Amount in {amount.currency} for a target in {self.currency}"
            )

    def _check_month_amounts(self) -> None:
        if not self._month_amounts:
            return
        if not takes_month_amounts(self._date_range):
            raise ValueError(
                f"Only a recurrence of one month or less has a yearly profile: "
                f"{self._description}"
            )
        if unknown := set(self._month_amounts) - set(MONTHS):
            raise ValueError(f"Not a calendar month: {sorted(unknown)}")
        for amount in self._month_amounts.values():
            if amount.currency != self.currency:
                raise ValueError(
                    f"Amount in {amount.currency} for a target in {self.currency}"
                )

    def amount_on_period(self, start_date: date, end_date: date) -> float:
        if start_date > end_date:
            raise ValueError(
                f"start_date must be <= end_date, got {start_date} > {end_date}"
            )

        if self.date_range.is_expired(start_date) or self.date_range.is_future(
            end_date
        ):
            return 0.0

        amount = 0.0
        for dr in self.date_range.iterate_over_date_ranges():
            if dr.is_expired(start_date):
                continue

            if dr.is_future(end_date):
                break

            iteration_amount = self.amount_of(dr.start_date)
            if dr.start_date >= start_date and dr.last_date <= end_date:
                # we have a complete period
                amount += iteration_amount
                continue

            amount_per_day = iteration_amount / dr.total_duration.days
            # incomplete period: count the days it shares with [start_date, end_date]
            days_in_period = (
                min(dr.last_date, end_date) - max(dr.start_date, start_date)
            ).days + 1
            amount += amount_per_day * days_in_period

        return amount

    def replace(self, **kwargs: Any) -> "OperationRange":
        new_description = kwargs.get("description", self._description)
        if not isinstance(new_description, str):
            raise TypeError(f"description must be str, got {type(new_description)}")
        new_amount = kwargs.get("amount", self._amount)
        if not isinstance(new_amount, Amount):
            raise TypeError(f"amount must be Amount, got {type(new_amount)}")
        new_category = kwargs.get("category", self._category)
        if not isinstance(new_category, Category):
            raise TypeError(f"category must be Category, got {type(new_category)}")
        new_date_range = kwargs.get("date_range", self._date_range)
        if not isinstance(new_date_range, DateRangeInterface):
            raise TypeError(
                f"date_range must be DateRangeInterface, got {type(new_date_range)}"
            )
        return OperationRange(
            description=new_description,
            amount=new_amount,
            category=new_category,
            date_range=new_date_range,
            iteration_amounts=kwargs.get("iteration_amounts", self._iteration_amounts),
            month_amounts=kwargs.get("month_amounts", self._month_amounts),
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OperationRange):
            return NotImplemented
        return (
            self._description == other._description
            and self._amount == other._amount
            and self._category == other._category
            and self._date_range == other._date_range
            and self._iteration_amounts == other._iteration_amounts
            and self._month_amounts == other._month_amounts
        )

    def __hash__(self) -> int:
        return hash(
            (
                self._description,
                self._amount,
                self._category,
                self._date_range,
                frozenset(self._iteration_amounts.items()),
                frozenset(self._month_amounts.items()),
            )
        )

    def __repr__(self) -> str:
        return (
            f"{self.date_range} - {self.category} - {self.description} "
            f"- {self.amount} {self.currency}"
        )
